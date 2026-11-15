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
    * say "unlock the desk"            -> action `unlock_desk` -> `release()`
    * type JARVIS_UNLOCK_CODE + Enter  -> the overlay exits by itself
    * Ctrl+Alt+Shift+U                 -> the overlay's panic chord, always on
    * the backend exiting             -> stdin EOF closes the overlay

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
    way_out = ("say 'unlock the desk', type your unlock code, or press Control Alt Shift U"
               if has_code else "say 'unlock the desk', or press Control Alt Shift U")
    return True, f"Desk locked, Sir. To unlock, {way_out}."


def release() -> bool:
    """Drop the overlay. True if one was up."""
    global _proc
    with _lock:
        proc, _proc = _proc, None
    if proc is None or proc.poll() is not None:
        return False
    try:
        proc.terminate()
    except Exception as exc:  # noqa: BLE001
        print(f"[SOFT LOCK] overlay terminate failed: {exc}", flush=True)
        return False
    print("[SOFT LOCK] desk unlocked.", flush=True)
    return True
