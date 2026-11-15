"""Whether JARVIS is permitted to lock this machine at all.

`JARVIS_NEVER_LOCK=1` is an owner-set interlock, not a preference. It exists
because on 2026-08-30 he was away from home, the desk soft-locked itself, and
neither Telegram nor the lock screen would let him back in - he shut the machine
off at the case. The individual defects behind that are fixed (F-83..F-86), but
those fixes are not yet proved live, and until they are he has asked that nothing
JARVIS does can lock the session while he is out.

It is deliberately checked at EVERY path that can lock, rather than at one
convenient chokepoint, because the incident happened precisely when a capability
existed at one layer and the layer above it could not reach it. Three paths can
lock this machine:

    os_agent.lock_workstation()        - the explicit action
    gesture_daemon._lock()             - the biometric soft lock
    gesture_daemon._monitor_power(off) - screen off, which reads as locked

Windows' OWN screensaver lock is untouched and should stay on: that is his
security, it is not JARVIS acting, and it does not lock anyone out of a session
they can sign back into.
"""
import os as _os


_ON = ("1", "true", "yes", "on")


def never_lock() -> bool:
    return (_os.getenv("JARVIS_NEVER_LOCK", "") or "").strip().lower() in _ON


def explicit_lock_allowed() -> bool:
    """May an explicit "lock the screen" raise the soft-lock overlay?

    JARVIS_AUTO_LOCK plays no part: it disables the idle/away timer, and a lock
    he asks for is not the timer. So with the interlock off the answer is always
    yes.

    With JARVIS_NEVER_LOCK on, the answer is no unless he has ALSO set
    JARVIS_VOICE_LOCK=1. The interlock exists because a lock once left him with
    no way back in (see the module docstring); the automatic paths stay shut
    behind it whatever this returns. Letting a spoken command through is a
    separate, deliberate opt-in rather than an exception this code grants
    itself - an action that arrives over Telegram is "explicit" too, and that
    is exactly how 2026-08-30 went.
    """
    if not never_lock():
        return True
    return (_os.getenv("JARVIS_VOICE_LOCK", "") or "").strip().lower() in _ON
