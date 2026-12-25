import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_parked_pinch.py - a right click needs fingers held together.

WHY THIS EXISTS
---------------
WP-4.8 run 170819 (desk-20261225-170819.log), 2026-12-25, Step 7: 13 right clicks
came out next to 16 left clicks, held 1.63 to 13.87 s, seven of them over 3 s, and
the taskbar icon did not open. A pinch lands under a 0.30 gap but stays "down" until
0.60, so a hand that relaxed at 0.45, or curled into a fist, was still a held pinch.
When it opened at last, the hold was past the 1.5 s dwell: a right click.

The log had neither the gap between the fingers nor the place of the click, so it
could not say which of those clicks he meant or what they hit.

Now a hold past the dwell is a right click only if the tips stayed together, and
every click line carries the gap and the cursor position. The real engine, daemon
dispatch and pointer run here, on synthetic hands. No camera, no mouse, no .env.
"""
import contextlib
import io
import os
import re
import sys
import tempfile
import traceback
import types

os.environ["JARVIS_LOG_DIR"] = tempfile.mkdtemp(prefix="jarvis-parked-")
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
from modules import gesture_pointer as gp  # noqa: E402

FPS = 30
CLICKS = ("click", "double_click", "right_click", "drag_start", "drag_end")
_n, _bad = 0, 0


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print(f"FAIL  {label}")


def curled(d):
    return T.make_hand(ext=(), pinch=("left", d))


def engaged():
    sim = T.engaged_sim()
    sim.feed(T.PALM, 30)
    return sim


def secs(frame, s):
    return [frame] * int(round(s * FPS))


def buttons(frames, sim=None):
    sim = sim or engaged()
    out = [i for f in frames for i in sim.feed(f)] + sim.feed(T.PALM, 12)
    return [i[0] for i in out if i[0] in CLICKS]


# ── the hold ─────────────────────────────────────────────────────────────────

def t_a_parked_hand_is_not_a_right_click():
    for hold in (1.7, 2.0, 3.0, 5.0, 13.0):
        for gap in (0.42, 0.50, 0.58):
            got = buttons([T.pinched(0.2)] * 4 + secs(T.pinched(gap), hold))
            check(got == [], f"tips relaxed to {gap} apart for {hold} s: nothing ({got})")
    got = buttons(secs(T.pinched(0.2), 1.0) + secs(T.pinched(0.5), 2.0))
    check(got == [], f"held together 1 s, then relaxed 2 s: nothing ({got})")
    got = buttons(secs(T.pinched(0.2), 1.0) + secs(T.pinched(0.5), 0.6) + secs(T.pinched(0.2), 1.0))
    check(got == [], f"relaxed in the middle and closed again: nothing ({got})")


def t_a_hand_that_drifts_into_a_fist_is_nothing():
    for gap in (0.34, 0.45, 0.55):
        got = buttons(secs(T.pinched(0.2), 0.7) + secs(curled(gap), 2.0))
        check(got == [], f"a pinch that curls into a fist, thumb {gap} away: no click, no grab ({got})")


def t_a_hand_that_was_out_of_sight_is_not_a_hold():
    got = buttons([T.pinched(0.2)] * 6 + secs(None, 1.6))
    check(got == [], f"0.2 s of pinch, then 1.6 s out of the picture: nothing ({got})")
    got = buttons(secs(T.pinched(0.2), 1.0) + secs(None, 0.1) + secs(T.pinched(0.2), 0.8))
    check(got == ["right_click"], f"a hold with a 0.1 s detector gap is still one ({got})")


def t_a_deliberate_hold_is_a_right_click():
    for hold in (1.55, 2.5, 5.0):
        got = buttons(secs(T.pinched(0.15), hold))
        check(got == ["right_click"], f"tips together for {hold} s: one right click ({got})")
    got = buttons([T.pinched(0.2)] * 3 + [T.pinched(0.22 + 0.12 * (i % 2)) for i in range(60)])
    check(got == ["right_click"], f"a trembling hold, 0.22 to 0.34: one right click ({got})")
    slow = secs(T.pinched(0.15), 1.6) + [T.pinched(0.40 + 0.03 * i) for i in range(8)]
    check(buttons(slow) == ["right_click"], f"opening slowly after the hold: still one ({buttons(slow)})")
    got = buttons(secs(curled(0.15), 1.7) + [curled(0.45)] * 3 + [curled(1.2)] * 3)
    check(got == ["right_click"], f"a hold with the other fingers curled: one ({got})")


def t_taps_are_what_they_were():
    for shut in (3, 9, 30):
        got = buttons([curled(0.15)] * shut + [curled(0.45)] * 3 + [curled(1.2)] * 2)
        check(got == ["click"], f"a curled tap of {shut / FPS:.1f} s: one left click ({got})")
    got = buttons([curled(0.36)] * 4 + [curled(1.2)] * 2)
    check(got == ["click"], f"a curled tap that never quite touches: one left click ({got})")
    got = buttons(secs(T.pinched(0.2), 0.3) + secs(T.pinched(0.5), 0.8))
    check(got == ["click"], f"a lazy tap, 1.1 s in all: one left click ({got})")
    got = buttons([curled(0.2)] * 3 + [curled(0.45)] * 60)
    check(got == ["drag_start", "drag_end"], f"a closing fist is still a grab ({got})")


def t_nothing_is_left_over_after_a_cancelled_hold():
    sim = engaged()
    got = buttons([T.pinched(0.2)] * 4 + secs(T.pinched(0.5), 2.5), sim)
    then = buttons([T.pinched(0.2)] * 5, sim) + buttons(secs(T.pinched(0.2), 1.7), sim)
    check(got == [] and then == ["click", "right_click"],
          f"the next tap is one click and the next hold one right click ({got}, {then})")


# ── the log line ─────────────────────────────────────────────────────────────

def desk(frames, setting="os", cursor=(0.5, 0.25)):
    """Frames through the engine, the daemon's dispatch and the real pointer, with
    SendInput replaced. Returns (buttons pressed, click lines)."""
    d, _events, cfgmod, _gd = T._daemon()
    d._target_cache = (float("inf"), "os")
    sent, buf, sim = [], io.StringIO(), engaged()
    ptr = gp.PointerBackend(send_fn=lambda flags, dx=0, dy=0, data=0: sent.append(flags),
                            cursor_fn=lambda: cursor)

    def go():
        for f in list(frames) + [T.PALM] * 12:
            d._handle_intents(sim.e, ptr, T._FakeStranger(), None, f, sim.feed(f), True, "Right", 0.0)
    real = gp.__dict__.get("_screen")
    gp._screen = lambda: (-1920, 0, 3840, 1080)          # two screens, the left one first
    try:
        with contextlib.redirect_stdout(buf):
            T._with_target(cfgmod, setting, go)
    finally:
        gp._screen = real
    downs = [f for f in sent if f in (T.MOUSEEVENTF_LEFTDOWN, T.MOUSEEVENTF_RIGHTDOWN)]
    return downs, [ln for ln in buf.getvalue().splitlines() if "target=" in ln]


def _field(line, name):
    m = re.search(rf" {name}=([\d.]+)", line)
    return float(m[1]) if m else None


def t_the_line_has_the_gap_and_the_place():
    downs, lines = desk([curled(0.18)] * 4 + [curled(0.45)] * 2 + [curled(1.2)] * 2)
    line = lines[0] if lines else ""
    check(downs == [T.MOUSEEVENTF_LEFTDOWN] and len(lines) == 1, f"a curled tap: one press, one line ({lines})")
    check(line.startswith("[GESTURE] click target=windows held=") and _field(line, "gap") == 0.18,
          f"...with the closest gap ({line!r})")
    check("at=(0, 270)" in line, f"...and the cursor in screen pixels, across both screens ({line!r})")

    downs, lines = desk([curled(0.36)] * 4 + [curled(1.2)] * 2, cursor=(0.75, 1.0))
    check(len(lines) == 1 and _field(lines[0], "gap") == 0.36 and "at=(960, 1080)" in lines[0],
          f"a tap that never quite touched says so ({lines})")

    downs, lines = desk(secs(T.pinched(0.2), 1.7))
    check(downs == [T.MOUSEEVENTF_RIGHTDOWN] and len(lines) == 1 and "right target=" in lines[0]
          and _field(lines[0], "gap") == 0.2 and _field(lines[0], "typical") == 0.2 and "at=(" in lines[0],
          f"a right click has them too, and the typical gap of the hold ({lines})")

    downs, lines = desk([T.FIST] * 10)
    check(len(lines) == 2 and all("at=(" in ln for ln in lines), f"so do a grab and a drop ({lines})")

    downs, lines = desk([curled(0.18)] * 4 + [curled(1.2)] * 2, setting="hud")
    check(downs == [] and len(lines) == 1 and re.search(r"click target=hud .* at=\(0\.\d+, 0\.\d+\)", lines[0]),
          f"a HUD click gives its place on the HUD ({lines})")


def t_a_cancelled_hold_is_logged_and_presses_nothing():
    downs, lines = desk([T.pinched(0.2)] * 4 + secs(T.pinched(0.5), 2.5))
    check(downs == [], f"no button goes down ({downs})")
    check(len(lines) == 1 and "hold cancelled" in lines[0] and _field(lines[0], "typical") == 0.5
          and _field(lines[0], "held") > 2.4, f"the log says why there was no right click ({lines})")


if __name__ == "__main__":
    for _name, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_name} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
