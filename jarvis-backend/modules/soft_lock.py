"""soft_lock.py -- the soft-lock overlay, for a lock he ASKED for.

Desk, 2026-11-15 03:52. Three turns in a row:

    "can you you know lock the screen"  ->  "Locking the screen, Sir. The display is now locked."
    "display is not locked"             ->  "The screen is now locked, Sir."
    "lock the screen"                   ->  "Locking the screen, Sir."

Nothing locked. The first two never reached an action at all (a 3B local model
narrated a lock; see brain_mode.py). The third reached `os_agent.lock_workstation`,
which refused, and the refusal was spoken as success.

There was also no path from a spoken command to the soft-lock overlay. The
overlay belonged to the gesture daemon, which raises it when the owner LEAVES;
with JARVIS_GESTURE=0 or JARVIS_AUTO_LOCK=0 it could not be raised by anything.
JARVIS_AUTO_LOCK governs the idle/away timer and nothing else: an explicit
"lock the screen" is not the timer, and is honoured whatever that flag says.

Ways out of a lock raised here (all of them work with the camera off):
    * type JARVIS_UNLOCK_CODE + Enter  -> the overlay exits by itself
    * "unlock the desk" from his phone -> action `unlock_desk` -> `release()`
    * Ctrl+Alt+Shift+U                 -> the overlay's panic chord, always on
    * the backend exiting             -> stdin EOF closes the overlay
Not by voice since run 171716: anybody in the room can say "unlock the desk"
(absence_lock.desk_locked is the gate).

`spawn` is injectable so the tests raise no window.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from typing import Any, Callable, Optional

from modules.config import BACKEND_DIR

_lock = threading.Lock()
_proc: Any = None


def _default_spawn() -> Any:
    env = dict(os.environ)
    # The code travels in the environment, not argv: argv is readable from any
    # process list on the machine (same reasoning as gesture_daemon._lock, F-25).
    env["JARVIS_UNLOCK_CODE"] = os.getenv("JARVIS_UNLOCK_CODE", "") or ""
    return subprocess.Popen(
        [sys.executable, "lock_overlay.py"], cwd=str(BACKEND_DIR),
        stdin=subprocess.PIPE, env=env,
        creationflags=0x08000000 if sys.platform == "win32" else 0)


def is_up() -> bool:
    """True while an overlay raised here is on screen."""
    with _lock:
        return _proc is not None and _proc.poll() is None


def engage(spawn: Optional[Callable[[], Any]] = None) -> "tuple[bool, str]":
    """Raise the overlay. -> (locked, what to say)."""
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            return True, "The desk is already locked, Sir."
        try:
            _proc = (spawn or _default_spawn)()
        except Exception as exc:  # noqa: BLE001
            _proc = None
            print(f"[SOFT LOCK] overlay spawn failed: {exc}", flush=True)
            return False, f"I could not raise the lock screen, Sir: {exc}"
    print("[SOFT LOCK] desk soft-locked on an explicit command.", flush=True)
    has_code = bool((os.getenv("JARVIS_UNLOCK_CODE", "") or "").strip())
    way_out = ("type your unlock code, or press Control Alt Shift U"
               if has_code else "press Control Alt Shift U")
    return True, f"Desk locked, Sir. To unlock, {way_out}."


#: How long to wait for the overlay to die after terminate(), then after kill().
TERMINATE_WAIT_S = 2.0
KILL_WAIT_S = 2.0


def _forget(proc: Any) -> None:
    """Drop our handle on `proc`, unless a newer overlay has replaced it."""
    global _proc
    with _lock:
        if _proc is proc:
            _proc = None


def _gone(proc: Any, wait_s: float) -> bool:
    """Wait up to `wait_s` for `proc` to exit. -> True once it has."""
    try:
        proc.wait(timeout=wait_s)
    except Exception:  # noqa: BLE001 -- TimeoutExpired, or a handle with no wait()
        pass
    try:
        return proc.poll() is not None
    except Exception:  # noqa: BLE001
        return False


def release() -> bool:
    """Drop the overlay. -> True only when one was up AND is now confirmed gone.

    Review, 2026-12-19: this used to clear its handle BEFORE terminating, and
    report success on the terminate call alone. An overlay that ignored the
    terminate stayed on screen while `is_up()` read False, so the bare word
    "unlock" (which fast_path only honours while a lock is up) stopped working
    on the one screen it exists for. The handle is now kept until the process is
    seen to exit, with kill() behind terminate(). Blocking: up to
    TERMINATE_WAIT_S + KILL_WAIT_S, so call it off the event loop (its one caller,
    action_engine._unlock_desk, runs under asyncio.to_thread). No lock is held
    while waiting, so is_up() never blocks behind it.

    An overlay that had ALREADY exited (the panic chord, the typed code) returns
    False: nothing was unlocked here, and _unlock_desk then goes on to the gesture
    daemon's lock rather than announcing an unlock this call did not perform.
    """
    with _lock:
        proc = _proc
    if proc is None:
        return False
    if proc.poll() is not None:
        _forget(proc)
        return False
    try:
        proc.terminate()
    except Exception as exc:  # noqa: BLE001
        print(f"[SOFT LOCK] overlay terminate failed: {exc}", flush=True)
    if not _gone(proc, TERMINATE_WAIT_S):
        print("[SOFT LOCK] overlay ignored terminate; killing it.", flush=True)
        try:
            proc.kill()
        except Exception as exc:  # noqa: BLE001
            print(f"[SOFT LOCK] overlay kill failed: {exc}", flush=True)
        if not _gone(proc, KILL_WAIT_S):
            print("[SOFT LOCK] overlay is STILL on screen after kill; keeping its "
                  "handle so the lock still reads as up.", flush=True)
            return False
    _forget(proc)
    print("[SOFT LOCK] desk unlocked.", flush=True)
    return True
