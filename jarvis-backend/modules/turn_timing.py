"""turn_timing - the per-turn stage stamps the voice door cannot get any other way.

WP-4.8 / Blueprint section 2.5 defines five stages, all in ms from the endpoint
decision except wake (wake phrase end -> voice.wake):

  wake_ms         wake_kws reports its detection latency for every WAKE hit
  stt_ms          endpoint decision -> transcript returned (recorder)
  first_token_ms  endpoint decision -> first non-empty model token (brain stream)
  first_sentence_ms / first_audio_ms  stamped by main._stream_voice_turn

Desk run 2026-12-22 (221437) had data for the last two stages only. Nothing
stamped the other three, and `endpoint_t` was taken AFTER listen_to_mic
returned, so transcription time was missing from every number.

The three producers live in different threads and modules, and their public
return values (listen_to_mic -> str, process_command_stream -> events) are
pinned by many callers. So they hand their stamps over here instead:

  * recorder notes the endpoint and the transcript time of each capture;
    main takes them ONCE, right after listen_to_mic returns.
  * wake_kws notes each WAKE hit's ms; main takes it once, so only the first
    turn after a wake carries wake_ms.
  * main's stream producer registers a first-token hook for ITS thread; brain's
    stream loop fires it at the first non-empty chunk. A thread-local keeps the
    speculative stream (its own thread, no hook) from stamping a voice turn.

Per-step timings and the turn's path (WP-4.8 run 214046). first_token p50 was
4.05 s and nothing said where it went. A voice turn opens a record with
`begin_turn()`, a ContextVar so it reaches both the brain stream thread
(`asyncio.to_thread` copies the context) and the speaker's synth tasks, but
not the speculative stream, which runs in its own thread, or anything spoken
before the turn began. Inside the turn:

  classify_intent_ms   time in brain.classify_intent (summed if it runs twice)
  ollama_probe_ms      time in the router's GET /api/ps probe (summed; 0 = the turn
                       was routed without one, absent = a cached answer was reused)
  main_llm_ttft_ms     main streamed model call -> its first non-empty chunk
                       (includes any probe that call made)
  process_command_ms   a delegated turn: process_command run whole
  context_ms           a streamed turn's memory reads, run alongside classify_intent
  tts_synth_ms         the first clip's synthesis
  tts_net_ms           ...of which: the voice's reply (edge-tts, or the offline voice)
  tts_connect_ms       ......of which: DNS, TCP, TLS and the WebSocket handshake
  tts_first_byte_ms    ......of which: the open socket -> the first audio byte
  tts_decode_ms        ...of which: the decode to 16 kHz PCM for the AEC reference
  path                 "fast_path" / "delegated" when the brain took that lane

`end_turn()` closes it. A write with no open turn is dropped.

Stdlib only; never raises into a caller.
"""
from __future__ import annotations

import contextlib
import contextvars
import threading
import time
from typing import Callable, Optional

_lock = threading.Lock()
_capture: dict = {}            # {"endpoint_t": float, "transcript_t": float}
_wake: dict = {}               # {"ms": float, "t": float}
_hook = threading.local()
_turn: contextvars.ContextVar = contextvars.ContextVar("jarvis_voice_turn", default=None)

#: The per-step durations a voice turn's latency record carries.
STEPS = ("classify_intent_ms", "ollama_probe_ms", "context_ms", "main_llm_ttft_ms",
         "process_command_ms", "tts_synth_ms", "tts_net_ms",
         "tts_connect_ms", "tts_first_byte_ms", "tts_decode_ms")


# ── capture (recorder -> main) ──────────────────────────────────────────────
def begin_capture() -> None:
    """A new listen started: whatever an earlier capture left is stale."""
    with _lock:
        _capture.clear()


def note_endpoint(t: Optional[float] = None) -> None:
    """The endpoint decision: his utterance is over, transcription starts now."""
    with _lock:
        _capture.clear()
        _capture["endpoint_t"] = time.monotonic() if t is None else t


def note_transcript(t: Optional[float] = None) -> None:
    """The transcript came back (any result, including 'not understood')."""
    with _lock:
        if "endpoint_t" in _capture:
            _capture["transcript_t"] = time.monotonic() if t is None else t


def take_capture(now: Optional[float] = None) -> tuple[float, Optional[float]]:
    """(endpoint_t, stt_ms) for the capture just returned, once.

    With no stamped capture (the over-talk path, a legacy door) the endpoint is
    `now` and stt_ms is None -- the old behaviour, stated as unknown.
    """
    now = time.monotonic() if now is None else now
    with _lock:
        ep = _capture.get("endpoint_t")
        tr = _capture.get("transcript_t")
        _capture.clear()
    if ep is None:
        return now, None
    stt = round((tr - ep) * 1000.0, 1) if tr is not None and tr >= ep else None
    return ep, stt


# ── wake (wake_kws -> main) ─────────────────────────────────────────────────
def note_wake(ms: float) -> None:
    with _lock:
        _wake["ms"] = round(float(ms), 1)
        _wake["t"] = time.monotonic()


def take_wake_ms() -> Optional[float]:
    """The last WAKE hit's detection latency, once; None if none since."""
    with _lock:
        ms = _wake.get("ms")
        _wake.clear()
    return ms


# ── first token (brain stream thread -> main) ───────────────────────────────
def set_first_token_hook(fn: Optional[Callable[[], None]]) -> None:
    """Register `fn` for the CURRENT thread's next stream; None clears it."""
    _hook.fn = fn


def mark_first_token() -> None:
    """Called by brain at the first non-empty chunk. Fires the hook once."""
    fn = getattr(_hook, "fn", None)
    if fn is None:
        return
    _hook.fn = None
    try:
        fn()
    except Exception:  # noqa: BLE001 - telemetry never breaks a turn
        pass


# ── per-step timings + path (one voice turn, every thread/task it reaches) ──
def begin_turn() -> dict:
    """Open this turn's record in the current context and return it."""
    rec: dict = {"steps": {}, "path": None}
    _turn.set(rec)
    return rec


def end_turn() -> None:
    """Close the record: later writes in this context are dropped."""
    _turn.set(None)


def note_step(name: str, ms: float, *, first_only: bool = False) -> None:
    rec = _turn.get()
    if rec is None:
        return
    try:
        steps = rec["steps"]
        ms = round(float(ms), 1)
        if name in steps:
            if not first_only:
                steps[name] = round(steps[name] + ms, 1)
        else:
            steps[name] = ms
    except Exception:  # noqa: BLE001 - telemetry never breaks a turn
        pass


@contextlib.contextmanager
def step(name: str, *, first_only: bool = False):
    """Time the block into this turn's `name` step (only when it completes)."""
    t0 = time.perf_counter()
    yield
    note_step(name, (time.perf_counter() - t0) * 1000.0, first_only=first_only)


async def timed(aw, name: str, *, first_only: bool = True):
    """Await `aw` and record how long it took (only when it succeeds)."""
    t0 = time.perf_counter()
    out = await aw
    note_step(name, (time.perf_counter() - t0) * 1000.0, first_only=first_only)
    return out


def stopwatch() -> Callable[[], float]:
    """Start a clock; the returned callable gives the ms since."""
    t0 = time.perf_counter()
    return lambda: (time.perf_counter() - t0) * 1000.0


def note_path(path: str) -> None:
    """The lane the brain took; the first note wins."""
    rec = _turn.get()
    if rec is not None and rec.get("path") is None:
        rec["path"] = str(path)


def turn_open() -> bool:
    return _turn.get() is not None
