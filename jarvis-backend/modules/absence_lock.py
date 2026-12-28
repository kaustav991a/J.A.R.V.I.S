"""absence_lock.py - while he is away, the desk takes no commands.

Until 2026-12-25 "Securing the interface until your return" was a sentence. The
monitor sent the HUD a `security_locked` frame, the HUD changed a label, and every
voice and typed command still ran (WP-4.8 run 170819: he said "hey jarvis" to the
locked desk and was asked what he wanted).

ONE lock for the process. `background_monitor.ProactiveAgent` arms it when the
sensors agree that he left, and every door at the desk asks it first:

    the voice loop, the full-duplex microphone, /api/backdoor (the HUD's command
    line), /api/tasks, /api/autopilot, an approval of an agent step, and the brain
    itself, for a door nobody thought of.

WHAT LIFTS IT
    * a known face, seen by the presence rule or by the wake-up face scan;
    * JARVIS_UNLOCK_CODE, typed on the HUD's lock screen.
Nothing said aloud lifts it. A spoken code would go to a cloud transcriber and into
the desk log.

WHAT IT DOES NOT TOUCH
    His phone: Telegram and the app sign in on their own, and being away is when he
    needs them. Stopping speech with the palm, his voice or the HUD. Windows itself.

IT NEVER ARMS WITHOUT A WAY BACK IN. On 2026-08-30 a lock left him outside his own
desk and he cut the power. So it stays down when JARVIS_NEVER_LOCK is set (that
interlock covers every lock, see lock_policy.py), and when no unlock code is
configured, because then a camera fault would leave no exit. Both are logged, and he
does not claim to have locked anything. A restart drops the lock, and the wake-up
face scan takes its place.
"""
from __future__ import annotations

import contextvars
import hmac
import os
import threading
import time

CODE_ENV = "JARVIS_UNLOCK_CODE"

#: This many wrong codes in the window, and the next try has to wait it out.
MAX_WRONG = 5
WRONG_WINDOW_S = 60.0

#: The refusal. Shown, never spoken: nobody is at the desk, and a voice off camera
#: made him talk to an empty room (WP-4.8 run 222558). The brain returns this text
#: for a turn it refuses, so a caller that would speak a reply must look for it.
SHOWN = "DESK LOCKED // SHOW YOUR FACE OR TYPE THE UNLOCK CODE"

#: `absence_lock` is what the HUD locks on. The status alone is also the login screen's.
LOCK_FRAME = {"status": "security_locked", "message": "USER ABSENT. UI LOCKED.",
              "is_proactive": True, "absence_lock": True}
#: The same lock, for a HUD that should say a voice command was just refused.
REFUSED_FRAME = {**LOCK_FRAME, "message": SHOWN, "refused": True}


def _env_code() -> str:
    return (os.getenv(CODE_ENV) or "").strip()


def _never() -> bool:
    from modules.lock_policy import never_lock
    return never_lock()


class AbsenceLock:
    """Armed or not, and the code check. Any thread may call it."""

    def __init__(self, *, clock=time.monotonic, code_fn=_env_code, never_fn=_never):
        self._clock = clock
        self._code_fn = code_fn
        self._never_fn = never_fn
        self._mutex = threading.Lock()
        self._up = False
        self._wrong: list[float] = []

    @property
    def up(self) -> bool:
        return self._up

    def arm(self) -> bool:
        """Raise it. -> False, with the reason logged, when it must stay down."""
        if self._never_fn():
            print("[LOCK] absence lock NOT armed: JARVIS_NEVER_LOCK is set.", flush=True)
            return False
        if not self._code_fn():
            print(f"[LOCK] absence lock NOT armed: {CODE_ENV} is not set, so a camera "
                  f"fault would leave no way back in.", flush=True)
            return False
        with self._mutex:
            fresh, self._up = not self._up, True
            self._wrong.clear()
        if fresh:
            print("[LOCK] absence lock UP: the desk takes no voice or typed commands.",
                  flush=True)
        return True

    def disarm(self, via: str) -> bool:
        """Lower it. -> was it up?"""
        with self._mutex:
            was, self._up = self._up, False
            self._wrong.clear()
        if was:
            print(f"[LOCK] absence lock down (via {via}).", flush=True)
        return was

    def wait_s(self) -> int:
        """Seconds until another code may be tried. 0 = now."""
        with self._mutex:
            return self._wait_s(self._clock())

    def _wait_s(self, now: float) -> int:
        self._wrong = [t for t in self._wrong if now - t < WRONG_WINDOW_S]
        if len(self._wrong) < MAX_WRONG:
            return 0
        return max(1, int(WRONG_WINDOW_S - (now - self._wrong[0]) + 0.999))

    def check_code(self, typed: str) -> bool:
        """Is this the code? Lowers nothing: the caller lifts the lock, so the HUD and
        the monitor hear about it too. What was typed is never logged."""
        code = self._code_fn()
        typed = (typed or "").strip()
        with self._mutex:
            now = self._clock()
            if self._wait_s(now):
                return False
            if code and typed and hmac.compare_digest(typed.encode("utf-8"), code.encode("utf-8")):
                self._wrong.clear()
                return True
            if typed:
                self._wrong.append(now)
            return False


#: The desk's lock.
LOCK = AbsenceLock()

_from_phone: contextvars.ContextVar = contextvars.ContextVar("absence_lock_from_phone", default=False)


def mark_phone_turn(on: bool = True) -> None:
    """This task, and the threads it hands work to, answer a phone and not the desk."""
    _from_phone.set(bool(on))


def from_phone() -> bool:
    """Is this turn one from his phone?"""
    return _from_phone.get()


def refuses() -> bool:
    """Must the caller refuse this turn? True at the desk while the lock is up."""
    return LOCK.up and not _from_phone.get()


# ── voice, and every lock there is ──────────────────────────────────────────
# Run 171716: he typed "lock the screen", said "hey jarvis", and was asked what he wanted.
# Only this module's lock was asked. A voice now meets one gate for all three: this lock,
# the lock he asks for (soft_lock.py) and the gesture camera's. Typed commands and his
# phone ask `refuses` as before, so "unlock the desk" still works from there.

def soft_locked() -> bool:
    """The overlay is up: a lock he asked for, or the gesture camera's."""
    from modules.screen_context import _soft_lock_up
    return _soft_lock_up()


def desk_locked() -> bool:
    """Is the desk locked, by anything? No voice is answered then. Asked every 20 ms
    while the microphone is open."""
    return LOCK.up or soft_locked()


async def show_refusal(send) -> None:
    """Tell the HUD that a voice was refused. Nothing is said. `send` takes a HUD frame.

    REFUSED_FRAME raises the absence lock's own screen, which only that lock takes down
    again. For the other locks it is a toast. The same `corr` keeps it to one at a time."""
    if LOCK.up:
        await send(dict(REFUSED_FRAME))
        return
    from modules import event_bus
    from modules.contracts import AlertPayload, Ev, Priority, Source, make_event
    bus = event_bus.get_bus()
    if bus is not None:
        bus.publish(make_event(
            Ev.SYS_ALERT, Source.SYSTEM,
            AlertPayload(level="warn", title="DESK LOCKED",
                         message="Voice command refused. Type the unlock code first.", speak=False),
            priority=Priority.AMBIENT, corr="desk-locked"))
