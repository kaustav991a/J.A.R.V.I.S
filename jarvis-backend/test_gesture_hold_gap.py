import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_hold_gap.py - the owner hold rides out a half-second hand
dropout, and says why whenever it lets go.

WHY THIS EXISTS
---------------
WP-4.8 run 000541, Step 7. OwnerHold judged hand continuity by the engine's
`lost_grace_s` (0.25 s). That tolerance decides whether a dropout is the same
GESTURE. Borrowed for the owner hold, it meant a hand that blurred for half a
second while his face was out of grace lost control outright. When the hold
ended, the log said only "hold ended", so the run could not tell a gap from a
disengagement or a confirmed stranger.

Now:
  * The hold has its own gap: `HOLD_GAP_S` 1.0 s, env
    `JARVIS_GESTURE_HOLD_GAP_S`. The engine's 0.25 s is untouched.
  * Every time an armed hold ends, one line names the reason: gap,
    disengaged or stranger_confirmed.
  * SECURITY: a confirmed stranger still ends the hold on the frame it is
    confirmed, whatever the gap.

The daemon is built the way `_session` builds it, so a run against the old
code exercises the old 0.25 s gap. No camera, no models. Settings are kept off
.env.
"""
import ast
import os
import sys
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()
_real_dotenv = sys.modules.get("dotenv")
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: False)
try:
    import gesture_daemon as gd  # noqa: E402
    from modules.gesture_engine import GestureConfig  # noqa: E402
finally:
    if _real_dotenv is not None:
        sys.modules["dotenv"] = _real_dotenv
    else:
        sys.modules.pop("dotenv", None)

_checks = 0
_fails: list[str] = []
FRAME = 0.033


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


def _daemon_hold():
    """The hold `_session` builds, with its log lines captured."""
    lines: list[str] = []
    if hasattr(gd, "hold_gap_s"):
        hold = gd.OwnerHold(gd.hold_gap_s(), emit=lines.append)
    else:                                          # the old wiring
        hold = gd.OwnerHold(GestureConfig().lost_grace_s)
    return hold, lines


def _stream(t0, t1, *, owner=lambda t: False, hand=lambda t: True,
            engaged=lambda t: True, stranger=lambda t: False):
    out, t = [], t0
    while t < t1:
        out.append((t, owner(t), hand(t), engaged(t), stranger(t)))
        t = round(t + FRAME, 6)
    return out


def _run(h, frames):
    return [h.update(owner_ok=o, hand=hd, engaged=e, stranger=s, now=t)
            for t, o, hd, e, s in frames]


def _between(frames, verdicts, lo, hi):
    return [v for (t, *_), v in zip(frames, verdicts) if lo <= t < hi]


# ── the gap ─────────────────────────────────────────────────────────────────
def test_the_hold_has_its_own_one_second_gap():
    saved = os.environ.pop("JARVIS_GESTURE_HOLD_GAP_S", None)
    try:
        hold, _ = _daemon_hold()
        check(abs(hold.gap_s - 1.0) < 1e-9, f"the daemon's hold gap is 1.0 s ({hold.gap_s})")
        check(GestureConfig().lost_grace_s == 0.25,
              "the engine's own lost_grace_s stays 0.25 s")
        os.environ["JARVIS_GESTURE_HOLD_GAP_S"] = "1.6"
        check(abs(gd.hold_gap_s() - 1.6) < 1e-9, "JARVIS_GESTURE_HOLD_GAP_S tunes it")
        for bad in ("0", "-1", "abc"):
            os.environ["JARVIS_GESTURE_HOLD_GAP_S"] = bad
            check(gd.hold_gap_s() == 1.0, f"a bad value {bad!r} falls back to 1.0 s")
    except AttributeError as exc:
        check(False, f"no hold_gap_s on the daemon ({exc})")
    finally:
        os.environ.pop("JARVIS_GESTURE_HOLD_GAP_S", None)
        if saved is not None:
            os.environ["JARVIS_GESTURE_HOLD_GAP_S"] = saved


def test_a_half_second_dropout_keeps_control():
    hold, lines = _daemon_hold()
    frames = _stream(0.0, 6.0, owner=lambda t: t < 0.3, hand=lambda t: not (3.0 <= t < 3.5))
    v = _run(hold, frames)
    check(all(v), f"face out of grace, hand gone 0.5 s: control kept ({v.count(False)} denials)")
    check(hold.armed and lines == [], f"the hold is still armed and logged nothing ({lines})")


def test_a_dropout_past_the_gap_ends_it_with_the_reason():
    hold, lines = _daemon_hold()
    frames = _stream(0.0, 8.0, owner=lambda t: t < 0.3 or t >= 6.0,
                     hand=lambda t: not (3.0 <= t < 4.2))
    v = _run(hold, frames)
    check(all(_between(frames, v, 0.0, 3.9)), "control is kept for the first second of the gap")
    after = _between(frames, v, 4.05, 6.0)
    check(after and not any(after), "past 1.0 s the hold ends, denied until he is seen again")
    check(all(_between(frames, v, 6.0, 8.0)), "a fresh owner sighting re-arms it")
    check(len(lines) == 1 and lines[0].startswith("[GESTURE] owner hold released: reason=gap gap=1.")
          and "limit=1.00s holding=yes" in lines[0], f"one line names the gap ({lines})")


# ── the guardrail ───────────────────────────────────────────────────────────
def test_a_confirmed_stranger_ends_it_on_the_same_frame():
    hold, lines = _daemon_hold()
    frames = _stream(0.0, 5.0, owner=lambda t: t < 0.3, stranger=lambda t: 2.0 <= t < 2.1)
    v = _run(hold, frames)
    first = next(i for i, (t, *_rest) in enumerate(frames) if t >= 2.0)
    check(v[first - 1] is True and v[first] is False,
          "the hand is tracked without a gap, and control ends on the stranger's frame")
    check(not any(v[first:]), "and stays ended after the stranger goes")
    check(lines == ["[GESTURE] owner hold released: reason=stranger_confirmed holding=yes"],
          f"one line names the stranger ({lines})")


def test_disengaging_ends_it_with_the_reason():
    hold, lines = _daemon_hold()
    frames = _stream(0.0, 4.0, owner=lambda t: t < 0.3, engaged=lambda t: not (2.0 <= t < 2.1))
    v = _run(hold, frames)
    check(not any(_between(frames, v, 2.0, 4.0)), "a disengage ends the hold")
    check(lines == ["[GESTURE] owner hold released: reason=disengaged holding=yes"],
          f"one line names the disengage ({lines})")


def test_holding_says_whether_the_hold_was_carrying_control():
    hold, lines = _daemon_hold()
    _run(hold, _stream(0.0, 3.0, owner=lambda t: True, engaged=lambda t: t < 2.0))
    check(lines == ["[GESTURE] owner hold released: reason=disengaged holding=no"],
          f"with his face verified the release is marked holding=no ({lines})")


def test_never_armed_never_logs():
    hold, lines = _daemon_hold()
    v = _run(hold, _stream(0.0, 3.0, hand=lambda t: t < 1.0))
    check(not any(v) and lines == [], f"a hand nobody vouched for: no control, no release line ({lines})")


# ── the wiring ──────────────────────────────────────────────────────────────
def test_the_session_builds_the_hold_from_its_own_gap():
    src = (HERE / "gesture_daemon.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    builds = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "OwnerHold"):
            builds.append(ast.get_source_segment(src, node.args[0]) if node.args else None)
    check(builds == ["hold_gap_s()"], f"the one OwnerHold is built with hold_gap_s() ({builds})")
    upd = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
           and isinstance(n.func, ast.Attribute) and n.func.attr == "update"
           and isinstance(n.func.value, ast.Name) and n.func.value.id == "hold"]
    kw = {k.arg: ast.get_source_segment(src, k.value) for k in upd[0].keywords} if upd else {}
    check(kw.get("stranger") == 'bool(gesture_state.get("stranger"))',
          f"the stranger the hold sees is still the confirmed one ({kw.get('stranger')})")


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
