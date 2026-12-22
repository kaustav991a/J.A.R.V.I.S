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

Stdlib only; never raises into a caller.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

_lock = threading.Lock()
_capture: dict = {}            # {"endpoint_t": float, "transcript_t": float}
_wake: dict = {}               # {"ms": float, "t": float}
_hook = threading.local()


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
