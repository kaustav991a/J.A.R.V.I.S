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
every click line carries the gap and the cursor position.

Run 222558 (desk-20261225-222558.log), Step 7: that log named the cause of the lost
taps. 13 pinches stayed down for 1.8 to 25 s with the tips typically 0.31 to 0.53
apart: his relaxed hand never opens past 0.60, so a tap never ended. And a hand
parked at 0.32 right-clicked the taskbar. Now a gap that is clearly wider than at
its closest ends the tap, and a right click needs the tips within 0.25.

The real engine, daemon dispatch and pointer run here, on synthetic hands. No
camera, no mouse, no .env.
"""
import contextlib
import io
import os
import random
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


def loose(d):
    """His hand of run 222558: two fingers still count as out, so it is no fist."""
    return T.make_hand(ext=("middle", "ring"), pinch=("left", d))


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
            check(got == ["click"], f"a tap that relaxed to {gap} for {hold} s: one left click ({got})")
        for gap in (0.28, 0.32, 0.38):
            got = buttons([T.pinched(0.2)] * 4 + secs(T.pinched(gap), hold))
            check(got == [], f"never clearly open, tips {gap} apart for {hold} s: nothing ({got})")
    got = buttons(secs(T.pinched(0.2), 1.0) + secs(T.pinched(0.5), 2.0))
    check(got == ["click"], f"held together 1 s, then relaxed 2 s: a slow tap ({got})")
    got = buttons(secs(T.pinched(0.2), 1.0) + secs(T.pinched(0.5), 0.6) + secs(T.pinched(0.2), 1.0))
    check(got == ["click", "click"], f"relaxed in the middle and closed again: two slow taps ({got})")


def t_a_shaky_hand_parked_at_0_32_is_nothing():
    """5 s around 0.32, dipping under 0.25 often enough to look held."""
    for seed in range(12):
        rnd = random.Random(seed)
        got = buttons([loose(0.2)] * 4 + [loose(min(0.38, max(0.20, rnd.gauss(0.32, 0.05)))) for _ in range(150)])
        check(got == [], f"seed {seed}: no right click, no left click ({got})")


# ── the tap that never opens wide (run 222558) ───────────────────────────────

#: closest gap, typical gap and length of the pinches that got stuck in that run
STUCK = ((.10, .33, 13.78), (.08, .34, 22.51), (.14, .49, 7.47), (.09, .51, 4.72), (.10, .48, 2.34),
         (.15, .50, 2.11), (.11, .52, 4.19), (.20, .53, 4.08), (.10, .46, 3.62), (.09, .53, 1.81),
         (.10, .50, 14.24), (.08, .31, 24.96), (.14, .44, 9.39))


def t_the_stuck_pinches_of_the_run_are_taps():
    for low, rest, held in STUCK:
        rnd = random.Random(int(held * 100))
        frames = ([loose(low)] * 5
                  + [loose(rest + max(-0.05, min(0.05, rnd.gauss(0, 0.02)))) for _ in range(int(held * FPS))])
        sim, out = engaged(), []
        for f in frames[:5 + FPS // 2]:
            out += [i[0] for i in sim.feed(f) if i[0] in CLICKS]
        check(out == ["click"], f"{low} then {rest}: one left click within half a second ({out})")
        rest_of_it = buttons(frames[5 + FPS // 2:], sim)
        check(rest_of_it == [], f"...and nothing more in the {held} s after it ({rest_of_it})")


def t_a_half_open_tap_is_one_click_and_two_are_a_double():
    for peak in (0.33, 0.40, 0.45, 0.53):
        got = buttons([loose(0.10)] * 4 + secs(loose(peak), 2.0))
        check(got == ["click"], f"a tap that opens only to {peak}: one left click ({got})")
        got = buttons([loose(0.10)] * 4 + [loose(peak)] * 6 + [loose(0.10)] * 4 + secs(loose(peak), 2.0))
        check(got == ["click", "double_click"], f"twice, opening to {peak}: a double click ({got})")
        got = buttons([loose(0.10)] * 4 + [loose(peak)] * 6 + secs(loose(0.12), 2.0))
        check(got == ["click", "right_click"], f"a tap, then a real hold from {peak}: both ({got})")
    got = buttons(secs(curled(0.10), 0.6) + secs(curled(0.45), 3.0))
    check(got == ["click"], f"all fingers curled, 0.6 s, then at rest: a click and no grab ({got})")


def t_steering_does_not_click():
    rnd, sim, got = random.Random(7), engaged(), []
    for i in range(60 * FPS):
        f = T.make_hand(shift=(0.1 * ((i // 40) % 3 - 1), 0.0))
        thumb, index = f[4], f[8]
        gap = min(1.0, max(0.32, rnd.gauss(0.6, 0.15))) * T.HAND_SIZE
        f[4] = (index[0] + gap, index[1], thumb[2])
        got += [k[0] for k in sim.feed(f) if k[0] in CLICKS]
    check(got == [], f"a minute of steering with the thumb wandering 0.32 to 1.0: nothing ({got[:5]})")
    for rest in (0.31, 0.33, 0.36):
        rnd, extra = random.Random(int(rest * 100)), []
        for _ in range(5):
            frames = [loose(0.08)] * 4 + [loose(rnd.gauss(rest, 0.03)) for _ in range(10 * FPS)]
            extra += buttons(frames)
        check(extra == ["click"] * 5, f"a shaky hand at rest around {rest} for 10 s, five times: one click each ({extra})")


def t_a_hand_that_drifts_into_a_fist_is_nothing():
    for gap, want in ((0.34, []), (0.45, ["click"]), (0.55, ["click"])):
        got = buttons(secs(T.pinched(0.2), 0.7) + secs(curled(gap), 2.0))
        check(got == want, f"a pinch that curls into a fist, thumb {gap} away: {want}, no grab ({got})")


def t_a_hand_that_was_out_of_sight_is_not_a_hold():
    got = buttons([T.pinched(0.2)] * 6 + secs(None, 1.6))
    check(got == [], f"0.2 s of pinch, then 1.6 s out of the picture: nothing ({got})")
    got = buttons(secs(T.pinched(0.2), 1.0) + secs(None, 0.1) + secs(T.pinched(0.2), 0.8))
    check(got == ["right_click"], f"a hold with a 0.1 s detector gap is still one ({got})")


def t_a_deliberate_hold_is_a_right_click():
    for hold in (1.55, 2.5, 5.0):
        for gap in (0.08, 0.15, 0.20, 0.25):
            got = buttons(secs(T.pinched(gap), hold))
            check(got == ["right_click"], f"tips {gap} apart for {hold} s: one right click ({got})")
    got = buttons([T.pinched(0.2)] * 3 + [T.pinched(0.12 + 0.12 * (i % 2)) for i in range(60)])
    check(got == ["right_click"], f"a trembling hold, 0.12 to 0.24: one right click ({got})")
    got = buttons(secs(T.pinched(0.12), 1.7) + secs(T.pinched(0.4), 2.0))
    check(got == ["right_click"], f"a hold that ends half open: one right click, at once ({got})")
    slow = secs(T.pinched(0.15), 1.6) + [T.pinched(0.40 + 0.03 * i) for i in range(8)]
    check(buttons(slow) == ["right_click"], f"opening slowly after the hold: still one ({buttons(slow)})")
    got = buttons(secs(curled(0.15), 1.7) + [curled(0.45)] * 3 + [curled(1.2)] * 3)
    check(got == ["right_click"], f"a hold with the other fingers curled: one ({got})")


def _held_at(at, gap, hold=1.7, **cfg):
    """A pinch held while the cursor is at `at` (0..1 across and down the screen)."""
    sim = T.engaged_sim_cfg(**cfg) if cfg else engaged()
    if cfg:
        sim.feed(T.PALM, 30)
    got = [i for f in [T.pinched(0.2)] * 2 for i in sim.feed(f)]
    sim.e._last_emit = at                                # a pinch freezes the cursor where it is
    return [i[0] for i in got if i[0] in CLICKS] + buttons(secs(T.pinched(gap), hold), sim)


#: the taskbar, the top border, both sides and a corner, as the log lines had them
EDGES = {"taskbar": (0.30, 1072 / 1080), "bottom": (0.5, 1.0), "top": (0.5, 21 / 1080), "left": (0.0, 0.5),
         "right": (1.0, 0.5), "corner": (1.0, 1.0), "taskbar's upper rim": (0.5, 1033 / 1080)}


def t_at_the_edge_of_the_screen_a_wider_hold_counts():
    """Runs 122215 and 010607: holds he meant, on the taskbar and the top border, were
    cancelled with the tips typically 0.27 to 0.29 apart."""
    for name, at in EDGES.items():
        for gap in (0.26, 0.28, 0.29):
            got = _held_at(at, gap)
            check(got == ["right_click"], f"{name}, tips {gap} apart for 1.7 s: one right click ({got})")
        got = _held_at(at, 0.2)
        check(got == ["right_click"], f"{name}, a tight hold is what it was ({got})")
    for at in ((0.5, 0.5), (0.5, 0.94), (0.5, 0.06), (0.06, 0.5), (0.94, 0.5)):
        for gap in (0.26, 0.28, 0.29):
            got = _held_at(at, gap)
            check(got == [], f"at {at}, tips {gap} apart: nothing, as before ({got})")
        got = _held_at(at, 0.2)
        check(got == ["right_click"], f"at {at}, a tight hold is a right click ({got})")


def t_a_parked_hand_at_the_edge_is_still_nothing():
    """Run 222558: a hand parked at 0.32 right-clicked the taskbar."""
    for name, at in EDGES.items():
        for gap in (0.32, 0.35, 0.38):
            for hold in (1.7, 5.0, 13.0):
                got = _held_at(at, gap, hold)
                check(got == [], f"{name}, a hand parked at {gap} for {hold} s: nothing ({got})")
        got = _held_at(at, 0.50, 3.0)
        check("right_click" not in got, f"{name}, a hand that relaxed to 0.50: no menu ({got})")
    for low, rest, _held in STUCK:
        sim = engaged()
        sim.feed(loose(low), 5)
        sim.e._last_emit = EDGES["taskbar"]
        got = buttons([loose(rest)] * (5 * FPS), sim)
        check("right_click" not in got, f"the stuck pinch {low} then {rest} on the taskbar: no menu ({got})")


def t_the_edge_limit_needs_to_know_the_place():
    limit = getattr(T.GestureEngine, "_hold_limit", None)
    if limit is None:
        check(False, "the engine has a limit for the place of the cursor")
        return
    e = engaged().e
    check(e.cfg.dwell_max_gap == 0.25 and e.cfg.dwell_max_gap < e.cfg.dwell_edge_gap < 0.31,
          f"0.25 everywhere, and at the edge less than any parked hand ({e.cfg.dwell_edge_gap})")
    check(e._last_emit is not None and e._hold_limit() == 0.25, f"the harness' hand is mid-screen ({e._last_emit})")
    e._last_emit = None
    check(e._hold_limit() == 0.25, "no cursor yet: the tight limit")
    e._last_emit = (0.5, 1.0)
    check(e._hold_limit() == e.cfg.dwell_edge_gap, "at the border: the wider one")
    e.cfg.mapping_mode = "relative"
    check(e._hold_limit() == 0.25, "relative mode does not know where the cursor is: tight")
    e.cfg.mapping_mode, e.cfg.dwell_max_gap = "absolute", 0.4
    check(e._hold_limit() == 0.4, "a looser limit he set himself is never tightened by it")
    was = os.environ.get("JARVIS_DWELL_EDGE_GAP")
    os.environ["JARVIS_DWELL_EDGE_GAP"] = "0.25"
    try:
        check(T.GestureConfig.from_env().dwell_edge_gap == 0.25, "JARVIS_DWELL_EDGE_GAP=0.25 turns it off")
    finally:
        os.environ.pop("JARVIS_DWELL_EDGE_GAP")
        if was is not None:
            os.environ["JARVIS_DWELL_EDGE_GAP"] = was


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
    got = buttons([T.pinched(0.2)] * 4 + secs(T.pinched(0.35), 2.5), sim)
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
    check(_field(line, "typical") == 0.45 and _field(line, "release") == 1.2,
          f"...the typical one and the one that ended it ({line!r})")
    _downs, lines = desk([loose(0.10)] * 4 + secs(loose(0.4), 1.0))
    check(len(lines) == 1 and _field(lines[0], "release") == 0.4 and _field(lines[0], "gap") == 0.1,
          f"a half-open tap shows how far it opened ({lines})")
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
    downs, lines = desk([T.pinched(0.2)] * 4 + secs(T.pinched(0.35), 2.5))
    check(downs == [], f"no button goes down ({downs})")
    check(len(lines) == 1 and "hold cancelled" in lines[0] and _field(lines[0], "typical") == 0.35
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
