r"""
gesture_arbiter.py — G4 mutual exclusion: hand gestures vs JARVIS GUI automation
================================================================================

Hand-gesture cursor control (gesture_daemon -> SendInput) and JARVIS's own GUI
automation (human_gui_agent -> pyautogui / pywinauto) both drive the SINGLE OS
cursor. Run them at once and they fight: the hand jerks the pointer while JARVIS
is mid-click, or a gesture click lands in the window JARVIS just re-focused.

Before G4 the workaround was manual ("say 'hand control off' first"). This module
is the shared referee that makes the hand-off automatic AND reversible, without
touching the user's own on/off switch (gestures_enabled). Two mechanisms:

    hold(reason)   Hard suspend for the duration of a with-block / decorated call.
                   Reference-counted, so nested GUI ops compose (an autonomous
                   task that calls ghost_type both hold; gestures resume only
                   when the OUTERMOST exits). Use around a whole GUI operation
                   INCLUDING its internal waits (vision-LLM calls, 2 s render
                   sleeps) so a long pause can't let the hand leak back in.

    mark(reason)   Activity pulse: suspend for the next WINDOW_S seconds,
                   self-extending on each call. The cursor atoms (move/click/
                   type/press/scroll) call this, so ANY stray cursor motion
                   outside a hold() still suspends gestures, and control
                   auto-resumes a beat after automation stops. Self-healing:
                   a GUI op that crashes mid-way cannot wedge gestures off
                   forever — the window simply expires.

    is_suspended() The gate the gesture daemon polls every loop.
                   True while (hold count > 0) OR (now < activity window).

Backends (WP-3.2): the state above is process-local by default. When the gesture
daemon runs in the perception process (P2), `use_shared_backend()` swaps in a pair
of `multiprocessing.Value`s -- `suspend_until` (a `time.monotonic()` deadline,
system-wide on Windows; +inf while a hard hold is open) and `suspend_reason` (a
small int code). P1 is the WRITER (hold/mark publish into the pair); P2 is the
READER (is_suspended / active_reason consult it). `use_local_backend()` restores
today's behaviour, which is also the default.

No dependency on the daemon or the GUI agent — both sides import only this, so
there is no import cycle and the referee is unit-testable with no hardware
(the clock is injectable via set_clock()).
"""
from __future__ import annotations

import functools
import threading
import time

# Activity-pulse tail. Also bridges sub-WINDOW_S gaps between consecutive atoms
# (e.g. move -> 0.3 s human pause -> click) so the suspend doesn't flicker off
# between two steps of the same operation.
WINDOW_S = 1.5

_clock = time.monotonic          # overridable for tests via set_clock()
_lock = threading.RLock()
_hold_count = 0
_window_until = 0.0
_reason: str | None = None

# Shared (cross-process) backend. None = local only (the default, today's behaviour).
_shared_until = None       # mp.Value('d')
_shared_reason = None      # mp.Value('i')
_shared_writer = False     # True in P1 (publishes), False in P2 (reads)

# Reason <-> int code for the shared pair. Both processes import this module, so
# the table is the same on both sides; an unknown reason degrades to "gui".
REASON_CODES = ("", "gui", "gui:move", "gui:click", "gui:type", "gui:key",
                "gui:scroll", "gui:ghost_type", "gui:ghost_save", "gui:autonomous")


def _code_of(reason) -> int:
    try:
        return REASON_CODES.index(reason or "")
    except ValueError:
        return 1


def use_shared_backend(suspend_until, suspend_reason, writer: bool) -> None:
    """Switch to the shared mp.Value pair. writer=True in P1, False in P2."""
    global _shared_until, _shared_reason, _shared_writer
    with _lock:
        _shared_until, _shared_reason, _shared_writer = suspend_until, suspend_reason, writer
        _publish_locked()


def use_local_backend() -> None:
    """Back to the process-local state (the default)."""
    global _shared_until, _shared_reason, _shared_writer
    with _lock:
        if _shared_writer and _shared_until is not None:
            try:
                _shared_until.value = 0.0
            except Exception:  # noqa: BLE001
                pass
        _shared_until = _shared_reason = None
        _shared_writer = False


def _publish_locked() -> None:
    """P1 side: mirror the local state into the shared pair (caller holds _lock)."""
    if not _shared_writer or _shared_until is None:
        return
    try:
        _shared_reason.value = _code_of(_reason)
        _shared_until.value = float("inf") if _hold_count > 0 else _window_until
    except Exception:  # noqa: BLE001 — a dead shared segment must not break GUI automation
        pass


def set_clock(fn) -> None:
    """Test hook: replace the monotonic clock (e.g. a controllable fake)."""
    global _clock
    _clock = fn


def _reset() -> None:
    """Test hook: clear all state so cases don't bleed into each other."""
    global _hold_count, _window_until, _reason, _clock
    with _lock:
        _hold_count = 0
        _window_until = 0.0
        _reason = None
        _clock = time.monotonic
        _publish_locked()


def _suspended_locked() -> bool:
    if _hold_count > 0 or _clock() < _window_until:
        return True
    if _shared_until is not None and not _shared_writer:
        try:
            return _clock() < _shared_until.value
        except Exception:  # noqa: BLE001
            return False
    return False


def is_suspended() -> bool:
    """True while JARVIS holds the cursor (hard hold) or acted recently (window)."""
    with _lock:
        return _suspended_locked()


def active_reason() -> str | None:
    """The most recent suspend reason while suspended, else None (for the HUD)."""
    with _lock:
        if not _suspended_locked():
            return None
        if (_shared_until is not None and not _shared_writer
                and _hold_count == 0 and _clock() >= _window_until):
            try:
                code = _shared_reason.value
                return REASON_CODES[code] if 0 <= code < len(REASON_CODES) else "gui"
            except Exception:  # noqa: BLE001
                return "gui"
        return _reason


def mark(reason: str = "gui") -> None:
    """Pulse the activity window WINDOW_S seconds into the future (self-extends)."""
    global _window_until, _reason
    with _lock:
        _window_until = _clock() + WINDOW_S
        _reason = reason
        _publish_locked()


def acquire(reason: str = "gui") -> None:
    """Increment the hard-suspend refcount. Pair with exactly one release()."""
    global _hold_count, _reason
    with _lock:
        _hold_count += 1
        _reason = reason
        _publish_locked()


def release() -> None:
    """Decrement the hard-suspend refcount (clamped at 0 — underflow is a no-op)."""
    global _hold_count
    with _lock:
        if _hold_count > 0:
            _hold_count -= 1
        _publish_locked()


class hold:
    """Context manager: hard-suspend gestures for the duration of the block.

    Reentrant/nestable via the refcount. Releases on the way out even if the
    block raised, so a GUI op that errors mid-way still hands control back.
    """

    def __init__(self, reason: str = "gui"):
        self.reason = reason

    def __enter__(self) -> "hold":
        acquire(self.reason)
        return self

    def __exit__(self, *exc) -> bool:
        release()
        return False  # never swallow the exception


def suspends(reason: str = "gui"):
    """Decorator form of hold() — wrap a coarse GUI entry point in a hard suspend.

    Use on operations whose internal waits (vision-LLM calls, render sleeps,
    focus-recovery pauses) can exceed the mark() window, so gestures stay
    suspended for the whole call rather than flickering back mid-op.
    """

    def deco(fn):
        @functools.wraps(fn)
        def wrap(*args, **kwargs):
            with hold(reason):
                return fn(*args, **kwargs)
        return wrap

    return deco
