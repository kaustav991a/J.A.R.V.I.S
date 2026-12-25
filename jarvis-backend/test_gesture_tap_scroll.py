import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_tap_scroll.py - curled taps, joystick scroll, and a way out of the HUD.

WP-4.8 run 004205, Step 7: left click and scroll failed, and the log had no click
line to say why. Offline, a tap with the other fingers curled became a drag when the
hand reopened slowly, a tap whose tips stayed just over 0.30 apart did nothing, scroll
stopped when the hand ran out of frame, and with the HUD window in front no gesture
reached Windows. The real engine and the real daemon dispatch run here, on synthetic
hands. No camera, no mouse, no .env.
"""
import contextlib
import io
import os
import sys
import tempfile
import traceback
import types

os.environ["JARVIS_LOG_DIR"] = tempfile.mkdtemp(prefix="jarvis-tap-")
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

import test_gesture_engine as T  # noqa: E402

FPS = 30
_n, _bad = 0, 0


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print(f"FAIL  {label}")


def curled(d, dy=0.0):
    return T.make_hand(ext=(), pinch=("left", d), shift=(0.0, dy))


def two(dy=0.0):
    return T.make_hand(ext=("index", "middle"), shift=(0.0, dy))


def engaged():
    sim = T.engaged_sim()
    sim.feed(T.PALM, 30)
    return sim


def buttons(frames):
    """Clicks and grabs for these frames, then an open palm."""
    sim = engaged()
    out = [i for f in frames for i in sim.feed(f)] + sim.feed(T.PALM, 12)
    return [i[0] for i in out if i[0] in ("click", "double_click", "right_click",
                                          "drag_start", "drag_end")]


def ticks(out):
    return [i[1] for i in out if i[0] == "scroll"]


# -- curled taps ------------------------------------------------------------- #
def t_a_curled_tap_that_reopens_slowly_is_a_click():
    for shut in (3, 6, 9):
        for slow in (2, 3, 4):
            frames = [curled(0.15)] * shut + [curled(0.45)] * slow + [curled(1.2)] * 2
            got = buttons(frames)
            check(got == ["click"], f"shut {shut} frames, {slow} at 0.45: one click ({got})")
    rising = [curled(0.15)] * 4 + [curled(0.3 + 0.03 * i) for i in range(1, 11)]
    check(buttons(rising) == ["click"], f"opening over 10 frames is a click ({buttons(rising)})")


def t_a_curled_tap_that_never_quite_touches_is_a_click():
    for d in (0.32, 0.36, 0.40):
        for n in (2, 5):
            got = buttons([curled(d)] * n + [curled(1.2)] * 2)
            check(got == ["click"], f"tips {d} apart for {n} frames: one click ({got})")
    check(buttons([curled(0.5)] * 4) == [], "tips 0.5 apart: nothing")
    got = buttons([curled(0.36)] * 3 + [T.PALM] * 5 + [curled(0.36)] * 3)
    check(got == ["click", "double_click"], f"two such taps are a double click ({got})")


def t_fingers_that_curl_before_the_thumb_lands_still_click():
    got = buttons([curled(1.1), curled(0.8), curled(0.5)] + [curled(0.15)] * 5 + [curled(1.2)] * 2)
    check(got == ["click"], f"three fist-shaped frames on the way in: one click ({got})")


def t_grabs_and_holds_are_still_what_they_were():
    for name, frames in (
            ("a fist with the thumb out", [T.FIST] * 10),
            ("a fist parked at 0.35", [curled(0.35)] * 14),
            ("a closing fist that parks at 0.45", [curled(0.2)] * 3 + [curled(0.45)] * 60),
            ("a parked fist that trembles", [curled(0.2)] * 3
             + [curled(0.45 + 0.03 * (-1) ** i) for i in range(30)])):
        got = buttons(frames)
        check(got == ["drag_start", "drag_end"], f"{name} is one grab ({got})")
    sim = engaged()
    out = []
    for f in [curled(0.2)] * 3 + [curled(0.45)] * 20:
        out.append(any(i[0] == "drag_start" for i in sim.feed(f)))
    late = out.index(True) - 3 + 1 if True in out else 99
    check(late <= 8, f"a parked fist grabs within 8 frames ({late})")
    got = buttons([T.pinched(0.15)] * 50)
    check(got == ["right_click"], f"a held pinch is still a right click ({got})")
    sim = engaged()
    sim.feed(T.FIST, 10)
    mid = [i[0] for i in sim.feed(curled(0.2), 6) + sim.feed(T.FIST, 6)]
    check("click" not in mid and "right_click" not in mid, f"no click inside a grab ({mid})")


# -- joystick scroll ----------------------------------------------------------- #
def t_holding_away_from_neutral_keeps_scrolling():
    for name, dy, sign in (("above", -0.1, 1), ("below", 0.1, -1)):
        sim = engaged()
        sim.feed(two(), 6)
        sim.feed(two(dy), 2)
        halves = [ticks(sim.feed(two(dy), FPS)) for _ in range(3)]
        check(all(sum(h) * sign >= 4 for h in halves),
              f"held {name} neutral: ticks in every second ({[sum(h) for h in halves]})")
        check(all(x * sign > 0 for h in halves for x in h), f"held {name}: one direction only")


def t_neutral_is_quiet_and_further_is_faster():
    sim = engaged()
    sim.feed(two(), 6)
    check(not ticks(sim.feed(two(0.02), FPS) + sim.feed(two(-0.02), FPS)), "2% off neutral: nothing")
    near = sum(ticks(sim.feed(two(-0.07), FPS * 2)))
    far = sum(ticks(sim.feed(two(-0.14), FPS * 2)))
    edge = sum(ticks(sim.feed(two(-0.3), FPS * 2)))
    check(0 < near < far < edge <= 32, f"further is faster, up to the cap ({near}, {far}, {edge})")
    check(not ticks(sim.feed(two(), FPS)), "back at neutral it stops")


def t_a_flicker_keeps_the_neutral_and_never_bursts():
    sim = engaged()
    sim.feed(two(), 6)
    sim.feed(two(-0.1), 10)
    sim.feed(T.make_hand(ext=("index",), shift=(0.0, -0.1)), 4)
    after = ticks(sim.feed(two(-0.1), FPS))
    check(sum(after) >= 4, f"four misread frames: scrolling goes on ({sum(after)})")
    sim.feed(None, 10)
    back = ticks(sim.feed(two(-0.1), 3))
    check(sum(back) <= 2, f"a tracking gap does not come out as a burst ({back})")
    sim.feed(T.PALM, FPS)
    check(not ticks(sim.feed(two(-0.1), FPS)), "after a second of open palm the neutral is new")


# -- HUD in front, and the click line ------------------------------------------- #
class _Pointer(T._FakePointer):
    def kinds(self):
        return [i[0] for batch in self.executed for i in batch]


def dispatch(intents, setting="os", front="hud", owner=True, practice=False):
    d, events, cfgmod, gd = T._daemon()
    d._target_cache = (float("inf"), front)
    d.practice_mode = practice
    sim, p, buf = engaged(), _Pointer(), io.StringIO()
    before = d._click_seq
    with contextlib.redirect_stdout(buf):
        T._with_target(cfgmod, setting, lambda: d._handle_intents(
            sim.e, p, T._FakeStranger(), None, T.PALM, intents, owner, "Right", 0.0))
    cursor = [e for e in events if e["ev"] == gd.EV_GESTURE_CURSOR]
    lines = [ln for ln in buf.getvalue().splitlines() if "target=" in ln]
    return p.kinds(), d._click_seq - before, len(cursor), lines


def t_the_hand_reaches_windows_with_the_hud_in_front():
    got, seq, cursor, lines = dispatch([("move", 0.5, 0.99), ("click",)])
    check(got == ["move", "click"], f"the move and the click reach Windows ({got})")
    check(seq == 0 and cursor == 0, f"and no second click or pointer on the HUD ({seq}, {cursor})")
    check(len(lines) == 1 and "click target=windows (hud in front) held=" in lines[0], f"logged ({lines})")
    got = dispatch([("drag_end",)])[0]
    check(got == ["drag_end"], f"a drag that ends over the HUD lets the button go ({got})")
    check(dispatch([("scroll", 2)])[0] == ["scroll"], "scroll reaches the page in front")
    check(dispatch([], practice=True)[2] == 1, "practice mode still shows the reticle")


def t_the_hud_only_setting_still_keeps_windows_out():
    got, seq, cursor, lines = dispatch([("click",)], setting="hud")
    check(got == [] and seq == 1 and cursor == 1, f"HUD only: one HUD click ({got}, {seq}, {cursor})")
    check(len(lines) == 1 and "click target=hud held=" in lines[0], f"logged as the HUD's ({lines})")


def t_every_click_is_logged_once_and_only_when_it_happens():
    for intent, label in (("click", "click"), ("double_click", "double"), ("right_click", "right"),
                          ("drag_start", "grab"), ("drag_end", "drop")):
        lines = dispatch([("move", 0.1, 0.1), (intent,)], front="os")[3]
        check(len(lines) == 1 and lines[0].startswith(f"[GESTURE] {label} target=windows")
              and "in front" not in lines[0], f"{intent}: one line ({lines})")
    check(dispatch([("move", 0.1, 0.1), ("scroll", 3)], front="os")[3] == [], "moves and scroll are not logged")
    got, _seq, _cur, lines = dispatch([("click",)], owner=False)
    check("click" not in got and not lines, f"a denied hand clicks nothing and logs no click ({got}, {lines})")


if __name__ == "__main__":
    for _name, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_name} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
