import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_reticle.py - the HUD pointer gets the engine's filtering.

WHY THIS EXISTS
---------------
WP-4.8 step 7, live 2026-12-22: the pointer was "shaky/jittery". The audit:

  * GestureEngine.hand_xy (the HUD reticle) was the RAW knuckle centroid,
    band-mapped. Only the OS cursor got the One-Euro filter and the deadzone.
  * The daemon put a moving average (alpha 0.35) on it, and the HUD lerped
    again: lag, without the filter that actually removes tremor.
  * models/gesture_calibration.json says sensitivity 3.0: only the middle 23%
    of the frame mapped to the full screen, a 4.3x gain on landmark noise.
  * Nothing froze the reticle while a pinch closed, so the knuckles shifting as
    the fingers curl dragged it off the target being clicked.

Now hand_xy is One-Euro filtered + deadzoned like the OS cursor, frozen while a
pinch closes or the open palm is not showing (a held grab still follows),
sensitivity is capped at 2.0 (box >= 35% of the frame), and the daemon passes
the point through unfiltered.

No camera, no mediapipe: synthetic landmarks through the real engine and the
real daemon publisher.
"""
import random
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules.gesture_engine import GestureConfig, GestureEngine  # noqa: E402
from test_gesture_engine import INDEX_UP, Sim, _daemon, make_hand  # noqa: E402

_checks = 0
_fails: list[str] = []

LIVE_SENS = 3.0                 # the live calibration file
SPREAD_LIMIT = 0.008            # of the screen width: ~15 px on a 1920 px HUD
DEADZONE = GestureConfig().deadzone


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _engaged(sens=LIVE_SENS):
    sim = Sim(GestureEngine(GestureConfig(sensitivity=sens)))
    sim.feed(INDEX_UP, 35)
    assert sim.e.engaged, "harness: index hold must engage"
    return sim


def _cursor_xy(events, gd):
    return [(e["p"]["x"], e["p"]["y"]) for e in events if e["ev"] == gd.EV_GESTURE_CURSOR]


def _spread(vals):
    return max(vals) - min(vals) if vals else 0.0


def test_tremor_at_rest_stays_under_the_spread_limit():
    sim = _engaged()
    d, events, _c, gd = _daemon()
    rng = random.Random(7)
    hand_x, hand_y = [], []
    for i in range(120):                     # 4 s at 30 fps, hand "still"
        jitter = (rng.uniform(-0.003, 0.003), rng.uniform(-0.003, 0.003))
        sim.feed(make_hand(shift=jitter), 1)
        d._publish_cursor(sim.e, "Right", sim.t)
        if i >= 30 and sim.e.hand_xy is not None:   # after the palm settles
            hand_x.append(sim.e.hand_xy[0])
            hand_y.append(sim.e.hand_xy[1])
    pub = _cursor_xy(events, gd)[30:]
    sx, sy = _spread(hand_x), _spread(hand_y)
    px, py = _spread([p[0] for p in pub]), _spread([p[1] for p in pub])
    print(f"      tremor spread: engine x={sx:.4f} y={sy:.4f}; "
          f"published x={px:.4f} y={py:.4f} (limit {SPREAD_LIMIT})")
    check(len(hand_x) > 60, "the reticle is produced while the hand is still")
    check(sx < SPREAD_LIMIT and sy < SPREAD_LIMIT,
          f"+/-0.003 tremor: engine reticle spread under {SPREAD_LIMIT} ({sx:.4f}, {sy:.4f})")
    check(px < SPREAD_LIMIT and py < SPREAD_LIMIT,
          f"+/-0.003 tremor: the HUD payload spread under {SPREAD_LIMIT} ({px:.4f}, {py:.4f})")


def test_a_closing_pinch_does_not_drag_the_pointer():
    sim = _engaged()
    for _ in range(25):
        sim.feed(make_hand(), 1)
    p0 = sim.e.hand_xy
    drift = []
    amounts = []
    for k, dd in enumerate([0.8, 0.65, 0.5, 0.4, 0.3, 0.22, 0.15, 0.15, 0.15]):
        # the knuckles shift as the fingers curl into the pinch
        sim.feed(make_hand(ext=("middle", "ring", "pinky"), pinch=("left", dd),
                           shift=(0.003 * (k + 1), 0.004 * (k + 1))), 1)
        amounts.append(sim.e.pinch_amount)
        if sim.e.hand_xy is not None:
            drift.append(((sim.e.hand_xy[0] - p0[0]) ** 2
                          + (sim.e.hand_xy[1] - p0[1]) ** 2) ** 0.5)
    worst = max(drift) if drift else 1.0
    print(f"      pinch-close drift: worst {worst:.4f} (deadzone {DEADZONE})")
    check(max(amounts) > 0.5, "the sequence really closes a pinch")
    check(worst < DEADZONE, f"the reticle stays put while the pinch closes ({worst:.4f})")


def test_a_held_grab_still_moves_the_pointer():
    sim = _engaged()
    for _ in range(10):
        sim.feed(make_hand(), 1)
    sim.feed(make_hand(ext=()), 4)              # fist -> grab
    assert sim.e._dragging, "harness: a fist must start a drag"
    start = sim.e.hand_xy
    for k in range(1, 16):
        sim.feed(make_hand(ext=(), shift=(0.004 * k, 0.0)), 1)
    check(sim.e.hand_xy[0] > start[0] + 0.05,
          f"a drag is not frozen: the reticle follows the fist "
          f"({start[0]:.3f} -> {sim.e.hand_xy[0]:.3f})")


def test_sensitivity_is_capped_so_the_box_is_at_least_35pct():
    eng = GestureEngine(GestureConfig(sensitivity=LIVE_SENS))
    lo = eng._band_map((0.34, 0.34))
    hi = eng._band_map((0.66, 0.66))
    check(0.0 < lo[0] < 0.1 and 0.9 < hi[0] < 1.0,
          f"x 0.34 / 0.66 are inside the active box, not clamped ({lo[0]:.3f}, {hi[0]:.3f})")
    check(0.0 < lo[1] and hi[1] < 1.0, "same for y")
    sim = _engaged()
    for _ in range(10):
        sim.feed(make_hand(), 1)
    out = sim.feed(make_hand(shift=(0.14, 0.0)), 45)  # centroid x ~0.65, settled
    moves = [i for i in out if i[0] == "move"]
    # capped: (0.6475 - 0.325) / 0.35 = 0.92; uncapped it pins at the edge (1.0)
    check(moves and 0.85 < moves[-1][1] < 0.95,
          f"the OS cursor settles inside the screen, same cap "
          f"(x {moves[-1][1] if moves else None})")


def test_the_daemon_publishes_the_engine_point_unchanged():
    sim = _engaged()
    d, events, _c, gd = _daemon()
    for k in range(20):
        sim.feed(make_hand(shift=(0.004 * k, 0.0)), 1)
        d._publish_cursor(sim.e, "Right", sim.t)
    last = _cursor_xy(events, gd)[-1]
    exp = sim.e.hand_xy
    check(abs(last[0] - exp[0]) < 1e-9 and abs(last[1] - exp[1]) < 1e-9,
          f"no second filter in the daemon (payload {last}, engine {exp})")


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
