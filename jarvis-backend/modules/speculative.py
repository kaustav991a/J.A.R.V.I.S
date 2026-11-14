"""speculative.py -- speculative pre-think (blueprint WP-2.8).

On a `provisional` VOICE_PARTIAL (he paused for `jarvis_stt_provisional_s`, well before
the accessibility pause ends the capture) ONE `stream_fn(text, user, cancel=evt,
persist=False)` starts in a worker thread. Its events are BUFFERED and nothing is
executed: the brain generator is run with persist=False, so it writes no working memory,
and an `action` event is only ever held -- this class has no dispatch collaborator at all.

  * speech resumes (a non-provisional partial that differs)  -> cancel, discard
  * `take(final_text)` and the normalised transcripts match   -> hand the in-flight
    `Speculation` to the caller, which replays the buffer through its normal speech and
    governed-dispatch path and keeps consuming the live stream
  * `take()` with a different transcript                       -> cancel, discard, None
  * at most one speculation per utterance (`reset()`/`take()` end the utterance)
  * no speculation while the key pool is under rate-limit pressure
  * nothing at all unless enabled (the `jarvis_speculative` flag)

Threading: bus handlers and `take`/`reset` run on the loop thread; the worker only touches
its own `Speculation` under that object's lock. `stop()` blocks (joins) -- call it through
`asyncio.to_thread` from async code.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable, Optional

from modules.contracts import Ev
from modules.jlog import get_logger

_log = get_logger("SPECULATE")

_NORM_STRIP = re.compile(r"[^\w\s]", re.UNICODE)
_WS = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Case, punctuation and spacing never make two transcripts 'different'."""
    return _WS.sub(" ", _NORM_STRIP.sub(" ", (text or "").lower())).strip()


def llm_pressure() -> bool:
    """Default `pressure_fn`: is any cloud breaker (rate-limit / quota / timeout) open?

    There is no dedicated "pressure" API in modules.llm_router, so this only READS its
    existing state (`_cloud_down_until`, `_gemini_cooldown_until`); nothing was added there.
    Unreadable state counts as no pressure (the flag is the real gate).
    """
    try:
        from modules import llm_router
        now = time.monotonic()
        if any(now < t for t in dict(llm_router._cloud_down_until).values()):
            return True
        return now < float(getattr(llm_router, "_gemini_cooldown_until", 0.0))
    except Exception:  # noqa: BLE001
        return False


class Speculation:
    """One in-flight (or finished) speculative stream and its buffered events."""

    def __init__(self, text: str, norm: str, started: float) -> None:
        self.text = text
        self.norm = norm
        self.started = started
        self.cancel = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._events: list = []
        self._done = False
        self._discarded = False
        self._sink: Optional[Callable[[Any], None]] = None

    # -- worker side ------------------------------------------------------------------
    def _push(self, ev: Any) -> None:
        with self._lock:
            if self._discarded:
                return
            self._events.append(ev)
            sink = self._sink
            if sink is not None:
                sink(ev)

    def _finish(self) -> None:
        with self._lock:
            self._done = True
            sink = self._sink
            if sink is not None:
                sink(None)

    # -- consumer side ----------------------------------------------------------------
    def attach(self, sink: Callable[[Any], None]) -> tuple[list, bool]:
        """Atomically take the events buffered so far and register `sink` for the rest.

        Returns (buffered_events, finished). `sink(ev)` is called from the worker thread
        for each later event and `sink(None)` once at the end -- it must not block.
        When `finished` is True the sink is never called.
        """
        with self._lock:
            buffered = list(self._events)
            if self._done:
                return buffered, True
            self._sink = sink
            return buffered, False

    @property
    def finished(self) -> bool:
        with self._lock:
            return self._done

    def events(self) -> list:
        with self._lock:
            return list(self._events)

    def not_speculable(self) -> bool:
        """A finished stream that produced only the empty final (delegated / fast_path)."""
        with self._lock:
            return self._done and all(e == ("final", "") for e in self._events)

    def discard(self) -> None:
        """Cancel the worker and drop everything it buffered. Idempotent."""
        self.cancel.set()
        with self._lock:
            self._discarded = True
            self._events.clear()
            self._sink = None


class Speculator:
    def __init__(self, *, bus: Any, stream_fn: Callable[..., Any],
                 pressure_fn: Callable[[], bool] = llm_pressure,
                 normaliser: Callable[[str], str] = normalise,
                 clock: Callable[[], float] = time.monotonic,
                 user_fn: Callable[[], str] = lambda: "KAUSTAV",
                 enabled: bool = True, max_age_s: float = 30.0) -> None:
        self._bus = bus
        self._stream_fn = stream_fn
        self._pressure_fn = pressure_fn
        self._norm = normaliser
        self._clock = clock
        self._user_fn = user_fn
        self.enabled = bool(enabled)
        self._max_age_s = max_age_s
        self._unsub: Optional[Callable[[], None]] = None
        self._current: Optional[Speculation] = None
        self._spent = False                      # one speculation per utterance
        self._threads: list[threading.Thread] = []
        self.started = 0                         # telemetry for harnesses / logs
        self.hits = 0

    # -- lifecycle --------------------------------------------------------------------
    def start(self) -> bool:
        """Subscribe to VOICE_PARTIAL (loop thread). False, and no subscription, when off."""
        if not self.enabled or self._bus is None or self._unsub is not None:
            return self._unsub is not None
        self._unsub = self._bus.subscribe(Ev.VOICE_PARTIAL, self._on_partial,
                                          name="speculator", maxsize=64)
        return True

    def stop(self, timeout_s: float = 3.0) -> None:
        """Unsubscribe, cancel any speculation and join every worker. Blocking."""
        unsub, self._unsub = self._unsub, None
        if unsub is not None:
            try:
                unsub()
            except Exception as exc:  # noqa: BLE001
                _log.warn("unsubscribe failed", error=repr(exc))
        self._drop_current()
        for th in list(self._threads):
            th.join(timeout_s)
        self._threads = [t for t in self._threads if t.is_alive()]

    # -- the bus handler --------------------------------------------------------------
    def _on_partial(self, evt: Any) -> None:
        payload = getattr(evt, "payload", None) or {}
        text = str(payload.get("text") or "")
        if not text.strip():
            return
        if payload.get("provisional"):
            self._maybe_start(text)
            return
        cur = self._current
        if cur is not None and self._norm(text) != cur.norm:
            _log.info("speech resumed - speculation discarded")
            self._drop_current()

    def _maybe_start(self, text: str) -> None:
        if not self.enabled or self._spent or self._current is not None:
            return
        try:
            if self._pressure_fn():
                _log.info("key pool under pressure - no speculation")
                return
        except Exception:  # noqa: BLE001 -- unknown pressure: do not gamble the quota
            return
        self._spent = True
        spec = Speculation(text, self._norm(text), self._clock())
        self._current = spec
        user = self._user_fn()
        th = threading.Thread(target=self._run, args=(spec, user),
                              name="speculative-prethink", daemon=True)
        spec.thread = th
        self._threads = [t for t in self._threads if t.is_alive()]
        self._threads.append(th)
        self.started += 1
        th.start()

    def _run(self, spec: Speculation, user: str) -> None:
        try:
            for ev in self._stream_fn(spec.text, user, cancel=spec.cancel, persist=False):
                spec._push(ev)
        except BaseException as exc:  # noqa: BLE001 -- surfaced to the replayer as an event
            spec._push(("error", repr(exc)))
        finally:
            spec._finish()

    def _drop_current(self) -> None:
        cur, self._current = self._current, None
        if cur is not None:
            cur.discard()

    # -- the caller's side ------------------------------------------------------------
    def reset(self) -> None:
        """A new utterance begins (or the old one was abandoned): drop and re-arm."""
        self._drop_current()
        self._spent = False

    def take(self, final_text: str) -> Optional[Speculation]:
        """Confirmed endpoint. A matching speculation is handed over (ownership passes to
        the caller, who replays `attach()`); anything else is cancelled and discarded.
        Always ends the utterance."""
        cur, self._current = self._current, None
        self._spent = False
        if cur is None:
            return None
        stale = (self._clock() - cur.started) > self._max_age_s
        if stale or self._norm(final_text) != cur.norm or cur.not_speculable():
            cur.discard()
            return None
        self.hits += 1
        return cur
