import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_owner_hold.py - the owner check holds mid-gesture while the hand
is tracked continuously.

WHY THIS EXISTS
---------------
Kaustav's decision, 2026-12-23: "should the owner check hold mid-gesture
while the hand is tracked continuously? It trades security for smoother
control. == yes".

WP-4.8 run 214046: SFace loses his face whenever he looks down at his hand.
`OWNER_GRACE_S` (3.5 s) ran out mid-gesture, `_handle_intents` denied, and
the two-finger scroll stopped partway.

`OwnerHold` arms on a frame where the raw owner verdict is good, the hand is
in view and the engine is engaged. It keeps the hands' owner verdict while the
hand stays tracked (no gap longer than the hold's own gap, `HOLD_GAP_S` 1.0 s
since sprint batch 2 P7; the class tests below pass 0.25 s explicitly), the
engine stays engaged and no stranger is confirmed. Any break disarms it until
the next owner sighting. It is never used to unlock the soft lock.
test_gesture_hold_gap.py covers the 1.0 s gap and the release-reason lines.

No camera, no models.
"""
import ast
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_checks = 0
_fails: list[str] = []

FRAME = 0.033
GAP = 0.25           # an explicit tight gap for the class tests


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _hold(**kw):
    from gesture_daemon import OwnerHold
    kw.setdefault("emit", lambda line: None)   # release lines: test_gesture_hold_gap
    return OwnerHold(GAP, **kw)


def _run(h, frames):
    """frames: (t, owner_ok, hand, engaged, stranger) -> verdicts."""
    return [h.update(owner_ok=o, hand=hd, engaged=e, stranger=s, now=t)
            for t, o, hd, e, s in frames]


def _stream(t0, t1, *, owner=lambda t: False, hand=lambda t: True,
            engaged=lambda t: True, stranger=lambda t: False):
    out, t = [], t0
    while t < t1:
        out.append((t, owner(t), hand(t), engaged(t), stranger(t)))
        t = round(t + FRAME, 6)
    return out


# ── the hold ────────────────────────────────────────────────────────────────

def test_holds_through_a_long_gesture_after_one_sighting():
    h = _hold()
    v = _run(h, _stream(0.0, 10.0, owner=lambda t: t < 0.5))
    check(all(v), f"10 s of tracked hand after a 0.5 s sighting: control kept ({v.count(False)} denials)")


def test_the_hold_gap_is_its_own_not_the_engines():
    from modules.gesture_engine import GestureConfig
    from gesture_daemon import HOLD_GAP_S
    check(HOLD_GAP_S == 1.0 and GestureConfig().lost_grace_s == 0.25,
          f"the hold tolerates {HOLD_GAP_S} s; the engine's lost_grace_s stays "
          f"{GestureConfig().lost_grace_s} s")


def test_a_short_dropout_keeps_it():
    h = _hold()
    v = _run(h, _stream(0.0, 6.0, owner=lambda t: t < 0.3,
                        hand=lambda t: not (3.0 <= t < 3.2)))
    check(all(v), f"a 0.2 s detector dropout keeps control ({v.count(False)} denials)")
    check(h.armed, "and the hold is still armed at the end")


def test_a_real_loss_breaks_it_until_the_next_sighting():
    h = _hold()
    frames = _stream(0.0, 8.0, owner=lambda t: t < 0.3 or t >= 6.0,
                     hand=lambda t: not (3.0 <= t < 3.5))
    v = _run(h, frames)
    after = [x for (t, *_), x in zip(frames, v) if 3.5 <= t < 6.0]
    check(after and not any(after), "a 0.5 s loss breaks the chain: denied until he is seen again")
    back = [x for (t, *_), x in zip(frames, v) if t >= 6.0]
    check(back and all(back), "a fresh owner sighting re-arms it")


def test_a_confirmed_stranger_breaks_it():
    h = _hold()
    frames = _stream(0.0, 6.0, owner=lambda t: t < 0.3,
                     stranger=lambda t: 2.0 <= t < 2.5)
    v = _run(h, frames)
    later = [x for (t, *_), x in zip(frames, v) if t >= 2.0]
    check(later and not any(later),
          "a confirmed stranger ends the hold, and it stays ended after he goes")


def test_disengaging_breaks_it():
    h = _hold()
    frames = _stream(0.0, 5.0, owner=lambda t: t < 0.3, engaged=lambda t: not (2.0 <= t < 2.1))
    v = _run(h, frames)
    later = [x for (t, *_), x in zip(frames, v) if t >= 2.1]
    check(later and not any(later), "re-engaging without an owner sighting gets no hold")


def test_never_arms_without_an_owner():
    h = _hold()
    v = _run(h, _stream(0.0, 5.0))
    check(not any(v) and not h.armed, "a hand nobody vouched for is never held")


def test_does_not_arm_without_the_hand_or_engagement():
    h = _hold()
    _run(h, [(0.0, True, False, True, False)])
    check(not h.armed, "an owner sighting with no hand in view arms nothing")
    h2 = _hold()
    _run(h2, [(0.0, True, True, False, False)])
    check(not h2.armed, "an owner sighting while disengaged arms nothing")


def test_raw_verdict_always_passes_through():
    h = _hold()
    v = _run(h, [(0.0, True, False, False, True)])
    check(v == [True], "a good raw verdict is never vetoed by the hold")


def test_switch_off_is_strict():
    h = _hold(enabled=False)
    v = _run(h, _stream(0.0, 5.0, owner=lambda t: t < 0.3))
    on = [x for (t, *_), x in zip(_stream(0.0, 5.0), v) if t >= 0.3]
    check(on and not any(on) and not h.armed,
          "JARVIS_GESTURE_OWNER_HOLD=0: the old strict gate, no hold")


# ── the wiring ──────────────────────────────────────────────────────────────

def _session_src():
    src = (HERE / "gesture_daemon.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "GestureDaemon":
            for fn in node.body:
                if isinstance(fn, ast.FunctionDef) and fn.name == "_session":
                    return ast.get_source_segment(src, fn), fn
    raise AssertionError("GestureDaemon._session not found")


def test_session_builds_the_hold_from_its_own_tolerance():
    seg, _ = _session_src()
    check("hold = OwnerHold(hold_gap_s()" in seg,
          "the daemon builds the hold from hold_gap_s()")
    check('"JARVIS_GESTURE_OWNER_HOLD", "1"' in seg, "with an env switch, on by default")


def test_session_gives_the_held_verdict_to_the_hands_only():
    seg, fn = _session_src()
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute)]
    upd = [n for n in calls if n.func.attr == "update"
           and isinstance(n.func.value, ast.Name) and n.func.value.id == "hold"]
    hi = [n for n in calls if n.func.attr == "_handle_intents"]
    proc = [n for n in calls if n.func.attr == "process"
            and isinstance(n.func.value, ast.Name) and n.func.value.id == "engine"
            and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == "pts"]
    check(len(upd) == 1 and len(hi) == 1 and len(proc) == 1,
          f"one hold.update, one _handle_intents, one engine.process(pts) ({len(upd)}, {len(hi)}, {len(proc)})")
    if upd and hi and proc:
        check(proc[0].lineno < upd[0].lineno < hi[0].lineno,
              "hold.update runs after engine.process and before _handle_intents")
        arg = hi[0].args[6] if len(hi[0].args) > 6 else None
        check(isinstance(arg, ast.Name) and arg.id == "hands_owner_ok",
              f"_handle_intents gets the held verdict ({ast.dump(arg) if arg else None})")
        kws = {k.arg for k in upd[0].keywords}
        check({"owner_ok", "hand", "engaged", "stranger", "now"} <= kws,
              f"the hold sees owner, hand, engagement, stranger and time ({kws})")
    branch = seg.index("# ---- locked: the owner")
    lock = seg[seg.index("if self._locked:", branch):][:200]
    check("if owner_ok:" in lock and "hands_owner_ok" not in lock,
          "unlocking the soft lock still needs the raw owner verdict")


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _checks += 1                     # a raising test is one failed check
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
