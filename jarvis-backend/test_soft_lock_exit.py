"""Harness: the soft lock must always have a way out, and JARVIS must know it.

WHY THIS EXISTS
---------------
2026-08-30. He was away from home. The desk soft-locked, and he could not get it
back — he ended up powering the machine off at the case. Four separate defects
lined up, and each one alone would have been survivable.

**1. Motion armed a lock only a FACE can clear.** His phone-camera URLs were
unreachable (the phone was with him), so the daemon fell back to the built-in
webcam pointed at an empty room:

    [GESTURE] camera auto-select: chose 0 from ['http://10.171.25.26:8080/video',
              ..., 0]

No face was ever seen. But `AbsenceTracker.update` treated `moving` as presence,
and a frame-difference over a real sensor picks up light changes and noise. That
armed the tracker; stillness ran out the timer; the desk locked. The lock's exits
are *be recognised by the camera* or *type the code at the keyboard* — both need
a person there. **Never enter a state whose exit has never been demonstrated.**

**2. There was no unlock action at all.** Over the Telegram bridge he wrote
*"Turn off the soft lock. I'm not at the home .."*, and the log shows what
happened:

    [ACTION ENGINE] Processing payload:
        {'action_type': 'os_control', 'target': 'lock_screen'}

It locked the screen again. The daemon could always do this — `set_auto_lock(False)`
unlocks if locked — but nothing exposed it, so the model reached for the nearest
action in its vocabulary and got the exact opposite. **A capability the assistant
cannot reach is not a capability**, and a model with no right action will pick a
wrong one rather than say it has none.

**3. The admin override did not work on the lock screen.** He typed
`JARVIS_ADMIN_OVERRIDE_CODE` at the overlay. It compared only against
`JARVIS_UNLOCK_CODE`, and swallows every other key, so there was not even
feedback. An override that fails on the one screen you cannot walk away from is
not an override.

**4. He asked JARVIS to read the code out of `.env`** — that needs
`run_terminal_command`, permanently BLOCKED by governance. Correct, and it closed
the last door.

WHAT THIS PINS
--------------
Every one of the four, because they were independent and any one of them would
have let him back in.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_checks = 0
_fails: list[str] = []


def check(cond: bool, label: str) -> None:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


# ── 1 · motion alone must not arm the lock ─────────────────────────────────

def test_motion_alone_never_arms_the_lock():
    from modules.face_gate import AbsenceTracker

    t = AbsenceTracker(absent_after_s=10.0)
    # an empty room with a live sensor: motion flickers, no face ever
    check(t.update(False, False, True, 0.0) is False, "motion is not absence")
    for n in range(1, 60):
        got = t.update(False, False, False, float(n))
        if got:
            break
    check(not t.update(False, False, False, 1000.0),
          "a lock is NEVER armed by motion alone — no face was ever seen, so "
          "nothing could clear the lock it would have created")


def test_a_face_still_arms_it_normally():
    """The feature must still work. He walks up, is seen, leaves."""
    from modules.face_gate import AbsenceTracker

    t = AbsenceTracker(absent_after_s=10.0)
    check(t.update(True, True, True, 0.0) is False, "owner present is not absent")
    check(t.update(False, False, False, 5.0) is False, "5s < 10s is not yet away")
    check(t.update(False, False, False, 11.0) is True,
          "and once he HAS been seen, leaving still locks the desk")


def test_motion_after_a_face_still_counts_as_presence():
    """The reason motion is there at all: a turned head loses the face while
    typing continues. That must keep the session alive."""
    from modules.face_gate import AbsenceTracker

    t = AbsenceTracker(absent_after_s=10.0)
    t.update(True, True, False, 0.0)             # seen once
    for n in range(1, 40):                        # then only motion
        check_at = t.update(False, False, True, float(n))
        if check_at:
            break
    check(not t.update(False, False, True, 100.0),
          "motion keeps a session alive once a face has been seen")


# ── 2 · an unlock action exists, is governed, and is ADVERTISED ─────────────

def test_the_unlock_action_exists():
    from action_engine import ActionEngine
    check(hasattr(ActionEngine, "_unlock_desk"),
          "there is an action that can clear the soft lock")


def test_governance_knows_it():
    from governance_manager import GovernanceManager
    g = GovernanceManager()
    check(g.is_known("unlock_desk"),
          "governance knows unlock_desk — an unknown action fails safe to BLOCK, "
          "which would have left him locked out just as effectively")
    ruleset = json.loads((HERE / "governance.json").read_text(encoding="utf-8"))
    tier = ruleset.get("rules", {}).get("unlock_desk")
    check(tier == "AUTO",
          f"and it is AUTO, not CONFIRM — a confirmation prompt he cannot see is "
          f"another closed door (got {tier!r})")


def test_the_model_is_told_the_action_exists():
    """The last mile, and the one that actually caused this. The handler existing
    changes nothing if the action list the brain reads does not mention it."""
    src = (HERE / "brain.py").read_text(encoding="utf-8")
    check(src.count('"unlock_desk"') >= 2,
          f"unlock_desk is in the action list(s) the model reads "
          f"({src.count(chr(34) + 'unlock_desk' + chr(34))} mentions)")
    check("unlock/soft lock off" in src,
          "and the routing hints send an unlock request to it")
    check("NEVER answer an unlock request with os_control lock_screen" in src,
          "and the wrong answer it actually gave is named, because that is the "
          "one the model already chose once")


# ── 2b · "remember" was the SAME defect, found five hours later ────────────
#
# 2026-09-05, row 9.1. He said "Remember that I prefer my code indented with 9
# spaces". The log, in this order:
#
#     [MEMORY_MANAGER] Persisted 1/1 new memories for KAUSTAV.
#     [GOVERNANCE] action='remember' -> tier=BLOCK
#     [JARVIS] I don't have an action called 'remember', Sir, so I refused it
#              ... there is simply no such capability.
#
# The extractor had already stored it. The model reached for an action nothing
# implements, the fail-safe BLOCK fired correctly, and the refusal told him his
# preference had NOT been recorded while it sat in the database. Goal 1's defect
# inverted: claiming not to have done a thing that was done.


def test_remember_is_a_real_action():
    from action_engine import ActionEngine
    check(hasattr(ActionEngine, "_remember"),
          "there is an action that can store a memory on request")


def test_governance_knows_remember():
    from governance_manager import GovernanceManager
    g = GovernanceManager()
    check(g.is_known("remember"),
          "governance knows 'remember' - unknown means BLOCK, which is what "
          "produced the false refusal")
    ruleset = json.loads((HERE / "governance.json").read_text(encoding="utf-8"))
    check(ruleset.get("rules", {}).get("remember") == "AUTO",
          "and storing something he asked to be stored needs no confirmation")


def test_the_model_is_told_remember_exists():
    """The half that actually failed, in both cases."""
    src = (HERE / "brain.py").read_text(encoding="utf-8")
    check(src.count('"remember":') >= 2,
          f"'remember' is in the action list(s) the model reads "
          f"({src.count(chr(34) + 'remember' + chr(34) + ':')} mentions)")
    check("remember that" in src.lower(),
          "with the phrasing he actually uses")


# ── 3 · the admin override opens the lock screen ───────────────────────────

def test_the_lock_overlay_accepts_the_admin_override():
    src = (HERE / "lock_overlay.py").read_text(encoding="utf-8")
    check("JARVIS_ADMIN_OVERRIDE_CODE" in src,
          "the overlay accepts the admin override code")
    # 2026-12-19: the comparison moved into check_typed_unlock (which also logs
    # the unlock); it still walks every accepted code.
    check("any(c and tail.endswith(c) for c in accepted)" in src,
          "...and checks BOTH codes, not just the first one set")
    check("if not accepted:" in src,
          "the swallow-all-keys guard follows the accepted list, so setting only "
          "the admin code still gives a way in")


def test_the_overlay_still_names_its_exits():
    """F-25's lesson, which this must not undo: every exit that exists is on the
    screen. The person standing there cannot grep the source."""
    src = (HERE / "lock_overlay.py").read_text(encoding="utf-8")
    check('send "unlock the desk"' in src, "the exit from his phone is offered")
    check("admin override code works here too" in src,
          "and the newly-accepted code is ANNOUNCED — an exit he does not know "
          "about is one he does not have")


# ── 2026-12-19 · release() keeps the lock until the overlay is really gone ────
# It cleared its handle BEFORE terminating and reported success on the terminate
# call alone, so an overlay that ignored terminate stayed up while is_up() read
# False - and the bare word "unlock" is only honoured while is_up() is True.

class _Proc:
    """A Popen-shaped fake. `dies_on` names the calls that end it."""

    def __init__(self, dies_on=("terminate",), terminate_raises=False, wait_cap_s=None):
        self.alive = True
        self.dies_on = set(dies_on)
        self.terminate_raises = terminate_raises
        self.wait_cap_s = wait_cap_s
        self.calls = []

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.calls.append("terminate")
        if self.terminate_raises:
            raise OSError("access denied")
        if "terminate" in self.dies_on:
            self.alive = False

    def kill(self):
        self.calls.append("kill")
        if "kill" in self.dies_on:
            self.alive = False

    def wait(self, timeout=None):
        import subprocess
        import time
        if self.alive:
            time.sleep(min(timeout or 0, self.wait_cap_s or timeout or 0))
            raise subprocess.TimeoutExpired("lock_overlay", timeout)
        return 0


def _with_overlay(proc, fn, term_s=0.01, kill_s=0.01):
    from modules import soft_lock
    saved = (soft_lock.TERMINATE_WAIT_S, soft_lock.KILL_WAIT_S)
    soft_lock.TERMINATE_WAIT_S, soft_lock.KILL_WAIT_S = term_s, kill_s
    try:
        soft_lock.release()
        soft_lock._proc = None
        soft_lock.engage(lambda: proc)
        return fn(soft_lock)
    finally:
        proc.alive = False
        soft_lock.release()
        soft_lock._proc = None
        soft_lock.TERMINATE_WAIT_S, soft_lock.KILL_WAIT_S = saved


def test_an_obedient_overlay_is_released_with_terminate_alone():
    p = _Proc()
    ok, up = _with_overlay(p, lambda sl: (sl.release(), sl.is_up()))
    check(ok is True and up is False and p.calls == ["terminate"],
          f"terminate is enough: released, not up, no kill ({p.calls})")


def test_an_overlay_that_ignores_terminate_is_killed():
    p = _Proc(dies_on=("kill",))
    ok, up = _with_overlay(p, lambda sl: (sl.release(), sl.is_up()))
    check(ok is True and up is False and p.calls == ["terminate", "kill"],
          f"terminate ignored: kill follows and the lock is released ({p.calls})")


def test_a_terminate_that_raises_still_reaches_kill():
    p = _Proc(dies_on=("kill",), terminate_raises=True)
    ok = _with_overlay(p, lambda sl: sl.release())
    check(ok is True and p.calls == ["terminate", "kill"],
          f"a terminate that raises is not the end of it ({p.calls})")


def test_an_overlay_that_survives_kill_still_reads_as_locked():
    from modules import fast_path
    p = _Proc(dies_on=())
    ok, up, bare = _with_overlay(
        p, lambda sl: (sl.release(), sl.is_up(), fast_path.explicit_unlock("unlock")))
    check(ok is False, "release does not claim an unlock it could not perform")
    check(up is True, "the overlay is still on screen, so is_up() still says so")
    check(bare is True, "...so the bare word 'unlock' is still honoured on that screen")


def test_an_overlay_that_already_exited_is_not_reported_as_unlocked():
    p = _Proc()
    def run(sl):
        p.alive = False                     # closed by the panic chord or the code
        return sl.release(), sl._proc, p.calls
    ok, handle, calls = _with_overlay(p, run)
    check(ok is False and handle is None and calls == [],
          "already gone: handle dropped, nothing terminated, and no unlock claimed "
          "(so _unlock_desk goes on to the gesture daemon's lock)")


def test_is_up_never_waits_behind_a_release():
    import threading
    import time
    p = _Proc(dies_on=("kill",), wait_cap_s=0.3)

    def run(sl):
        t = threading.Thread(target=sl.release, daemon=True)
        t.start()
        time.sleep(0.05)                    # release is now inside wait()
        started = time.monotonic()
        up = sl.is_up()
        took = time.monotonic() - started
        t.join(3.0)
        return up, took
    up, took = _with_overlay(p, run, term_s=0.3, kill_s=0.3)
    check(up is True and took < 0.05,
          f"while release() waits, is_up() answers at once and still says locked ({took:.3f}s)")


def test_the_only_caller_runs_release_off_the_event_loop():
    src = (HERE / "action_engine.py").read_text(encoding="utf-8")
    check("await asyncio.to_thread(self._unlock_desk, target)" in src,
          "release() blocks for up to 4 s, and its one caller reaches it via to_thread")


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
