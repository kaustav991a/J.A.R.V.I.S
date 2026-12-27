"""test_voice_lock.py -- an explicit "lock the screen" locks, or says it did not.

Desk 2026-11-15 03:52: three lock commands, three spoken confirmations, no lock.

Run: venv\\Scripts\\python.exe test_voice_lock.py
"""
import modules.utf8_stdout  # noqa: F401  -- must be first
import os
import sys

from modules import fast_path, lock_policy, soft_lock

passed = 0
total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


class FakeProc:
    def __init__(self):
        self.alive = True

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.alive = False


def with_env(**kw):
    saved = {k: os.environ.get(k) for k in kw}
    for k, v in kw.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

    def restore():
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return restore


def t_explicit_lock_is_recognised_however_it_is_padded():
    for said in ("lock the screen", "lock screen", "lock my pc", "engage lockdown",
                 "can you you know lock the screen",            # verbatim, 03:52
                 "Jarvis, lock my computer please", "lock the desk now",
                 "initiate lockdown", "lock it down", "please lock this pc"):
        fp = fast_path.match(said)
        check(f"{said!r} is a lock command",
              bool(fp) and fp.get("action") == {"action_type": "os_control", "target": "lock_screen"},
              str(fp))
    for said in ("unlock the desk", "unlock the screen", "don't lock the screen",
                 "is the screen locked", "display is not locked",   # verbatim, 03:53
                 "why did you lock the screen", "turn off auto lock", "auto lock off",
                 "never lock my pc", "how do I lock the screen", "the lock screen wallpaper is nice",
                 "tell me about black holes"):
        check(f"{said!r} is NOT a lock command", not fast_path.explicit_lock(said))


def t_unlock_is_deterministic_too():
    """Live 13:05: locked by voice, said 'unlock the screen', was told
    'Unlock not available via command' from behind the overlay."""
    want = {"action_type": "unlock_desk", "target": "keep"}
    for said in ("unlock the screen", "ok and unlock the screen", "unlock the desk",
                 "unlock my pc", "Jarvis unlock it", "please unlock the computer"):
        fp = fast_path.match(said)
        check(f"{said!r} is an unlock command", bool(fp) and fp.get("action") == want, str(fp))
    for said in ("unlock", "jarvis unlock", "how do I unlock", "unlock please"):
        check(f"behind the overlay, {said!r} unlocks", fast_path.explicit_unlock(said, locked=True))
    check("...but a bare 'unlock' with nothing locked is left to the brain",
          not fast_path.explicit_unlock("unlock", locked=False))
    for said in ("don't unlock the screen", "how do I unlock the screen", "is the desk unlocked",
                 "unlock my phone", "lock the screen"):
        check(f"{said!r} is NOT an unlock command", not fast_path.explicit_unlock(said, locked=False))
    check("'don't unlock' is refused even behind the overlay",
          not fast_path.explicit_unlock("don't unlock", locked=True))
    for said in ("unlock the screen", "unlock the desk"):
        check(f"{said!r} never reads as a LOCK", not fast_path.explicit_lock(said))


def t_auto_lock_flag_does_not_gate_an_explicit_lock():
    restore = with_env(JARVIS_AUTO_LOCK="0", JARVIS_NEVER_LOCK=None, JARVIS_VOICE_LOCK=None)
    try:
        check("JARVIS_AUTO_LOCK=0: an explicit lock is still allowed",
              lock_policy.explicit_lock_allowed() is True)
        src = open(lock_policy.__file__, encoding="utf-8").read()
        check("lock_policy never reads JARVIS_AUTO_LOCK", 'getenv("JARVIS_AUTO_LOCK"' not in src)
    finally:
        restore()


def t_never_lock_interlock_holds_unless_he_opts_in():
    restore = with_env(JARVIS_NEVER_LOCK="1", JARVIS_VOICE_LOCK=None)
    try:
        check("JARVIS_NEVER_LOCK=1 alone: the interlock holds", lock_policy.explicit_lock_allowed() is False)
        os.environ["JARVIS_VOICE_LOCK"] = "1"
        check("JARVIS_NEVER_LOCK=1 + JARVIS_VOICE_LOCK=1: a spoken lock is allowed",
              lock_policy.explicit_lock_allowed() is True)
        check("...and the automatic paths are still shut", lock_policy.never_lock() is True)
    finally:
        restore()


def t_overlay_lifecycle():
    procs = []

    def spawn():
        procs.append(FakeProc())
        return procs[-1]

    soft_lock.release()
    check("not locked to begin with", not soft_lock.is_up())
    ok, msg = soft_lock.engage(spawn)
    check("engage raises the overlay", ok and soft_lock.is_up() and len(procs) == 1, msg)
    check("...and says how to get back in", "Control Alt Shift U" in msg, msg)
    check("...but not by voice, which is off behind it (run 171716)", " say " not in msg, msg)
    ok, msg = soft_lock.engage(spawn)
    check("a second lock does not stack a second overlay", ok and len(procs) == 1, msg)
    check("release drops it", soft_lock.release() and not soft_lock.is_up() and not procs[0].alive)
    check("release with nothing up is a no-op", soft_lock.release() is False)

    def broken():
        raise OSError("tkinter missing")

    ok, msg = soft_lock.engage(broken)
    check("a failed spawn is reported as a failure, not a lock",
          ok is False and not soft_lock.is_up() and "could not" in msg, msg)


def t_engine_tells_the_truth():
    from action_engine import ActionEngine

    real = soft_lock.engage
    calls = []
    soft_lock.engage = lambda spawn=None: (calls.append(1) or (True, "Desk locked, Sir."))
    try:
        restore = with_env(JARVIS_AUTO_LOCK="0", JARVIS_NEVER_LOCK=None, JARVIS_VOICE_LOCK=None)
        try:
            out = ActionEngine._lock_desk(object())
            check("JARVIS_AUTO_LOCK=0: 'lock the screen' engages the overlay",
                  calls == [1] and out == "Desk locked, Sir.", out)
        finally:
            restore()
        restore = with_env(JARVIS_NEVER_LOCK="1", JARVIS_VOICE_LOCK=None)
        try:
            out = ActionEngine._lock_desk(object())
            check("interlock on: nothing is engaged", calls == [1], str(calls))
            check("...and the reply says it did NOT lock",
                  out.startswith("I could not lock") and "Nothing was locked" in out, out)
        finally:
            restore()
    finally:
        soft_lock.engage = real

    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py"),
               encoding="utf-8").read()
    check("the narrator no longer turns any 'lock' result into 'Locking the screen, Sir.'",
          'return "Locking the screen, Sir."' not in src)


if __name__ == "__main__":
    print("voice lock harness")
    for fn in (t_explicit_lock_is_recognised_however_it_is_padded, t_unlock_is_deterministic_too,
               t_auto_lock_flag_does_not_gate_an_explicit_lock,
               t_never_lock_interlock_holds_unless_he_opts_in,
               t_overlay_lifecycle, t_engine_tells_the_truth):
        fn()
    print("-" * 60)
    print(f"{passed} passed, {total - passed} failed")
    sys.exit(0 if passed == total else 1)
