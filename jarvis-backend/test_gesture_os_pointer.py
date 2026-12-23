import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_os_pointer.py - the Windows OS pointer is as steady as the HUD one.

WHY THIS EXISTS
---------------
WP-4.8 run 214046, Step 7: the HUD pointer (inside Chrome) was steady, and the
OS cursor on the desktop was not. The audit:

  * The HUD pointer reads `GestureEngine.hand_xy`, which `_reticle` filters on
    EVERY hand frame.
  * The OS cursor (`_update_move`, absolute mode) ran its OWN One-Euro filter,
    fed only on frames where the raw pose was an open palm. One frame where a
    finger read as curled starved that filter for a frame, and dropped the
    easing anchor, so the next frame snapped the cursor the full gap.
  * Its G5.5 precision easing used the RAW centroid speed. Landmark jitter on a
    resting hand reads as speed, so a resting hand got little damping.
  * `PointerBackend` sent each target as it came, so the cursor stepped where
    the HUD, which lerps every frame, glided.
  * Nothing logged the mapping mode, the effective sensitivity, a dropout or a
    denial, so the run left no evidence of any of it.

Now the OS target is the engine's continuous filtered point and speed
(`filtered_xy`, `filtered_v`), the backend glides toward it every frame and
lands exactly before a button goes down, and the daemon logs the mapping at
startup and each dropout / denial while engaged.

No camera, no mediapipe, no SendInput: synthetic landmarks through the real
engine, a recording send_fn, and the real daemon methods.
"""
import random
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules.gesture_engine import GestureConfig, GestureEngine  # noqa: E402
from modules.gesture_pointer import (MOUSEEVENTF_LEFTDOWN,  # noqa: E402
                                     MOUSEEVENTF_RIGHTDOWN, PointerBackend)
from test_gesture_engine import (INDEX_UP, Sim, _daemon, _with_target,  # noqa: E402
                                 make_hand)

_checks = 0
_fails: list[str] = []

LIVE_SENS = 3.0                 # the live calibration file
SPREAD_LIMIT = 0.008            # same limit the HUD pointer meets (test_gesture_reticle)
FULL = 65535.0


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, flags, dx=0, dy=0, data=0):
        self.calls.append((flags, dx, dy, data))

    def moves(self):
        return [(c[1] / FULL, c[2] / FULL) for c in self.calls
                if c[0] == PointerBackend.MOVE_FLAGS]


def _pointer(rec, glide=None):
    try:
        return PointerBackend(send_fn=rec, glide=glide)
    except TypeError:                      # HEAD: no glide parameter
        return PointerBackend(send_fn=rec)


class Rig:
    """An engaged engine at the live sensitivity driving a recorded OS pointer,
    one execute() per frame as the daemon calls it."""

    def __init__(self, glide=None):
        self.sim = Sim(GestureEngine(GestureConfig(sensitivity=LIVE_SENS)))
        self.sim.feed(INDEX_UP, 35)
        assert self.sim.e.engaged, "harness: index hold must engage"
        self.rec = Recorder()
        self.ptr = _pointer(self.rec, glide)
        self.cursor = None             # where the OS cursor is after each frame

    def frame(self, hand):
        out = self.sim.feed(hand, 1)
        self.ptr.execute(out)
        m = self.rec.moves()
        self.cursor = m[-1] if m else self.cursor
        return out


def _flicker(shift):
    """One frame where the ring finger reads as curled. The knuckles (and so the
    palm centroid) are where they were: only the raw pose flickers."""
    return make_hand(ext=("index", "middle", "pinky"), shift=shift)


def _spread(vals):
    return max(vals) - min(vals) if vals else 0.0


# --------------------------------------------------------------------------- #


def test_a_flicker_frame_does_not_snap_the_os_pointer():
    smooth, flick = Rig(glide=0.0), Rig(glide=0.0)   # glide off: the engine alone
    for r in (smooth, flick):
        for _ in range(20):
            r.frame(make_hand())
    flick_frames = {12, 24}
    gap, jumps_s, jumps_f = [], [], []
    for k in range(40):
        shift = (0.0015 * k, 0.0)
        ps, pf = smooth.cursor, flick.cursor
        smooth.frame(make_hand(shift=shift))
        flick.frame(_flicker(shift) if k in flick_frames else make_hand(shift=shift))
        jumps_s.append(abs(smooth.cursor[0] - ps[0]))
        jumps_f.append(abs(flick.cursor[0] - pf[0]))
        if k >= min(flick_frames):
            gap.append(abs(smooth.cursor[0] - flick.cursor[0]))
    worst_gap = max(gap)
    worst_jump_s, worst_jump_f = max(jumps_s), max(jumps_f)
    print(f"      flicker: worst divergence {worst_gap:.4f}; worst step "
          f"{worst_jump_f:.4f} vs {worst_jump_s:.4f} without the flicker")
    check(flick.sim.e.pose == "palm", "the flicker is a raw-pose flicker, not a pose change")
    # The flicker frame itself holds the cursor (a non-palm frame freezes it so a
    # click cannot drag it, G2), so the most it may trail is that one step.
    check(worst_gap <= worst_jump_s * 1.2,
          f"one flicker frame costs at most the step it held "
          f"({worst_gap:.4f} vs a step of {worst_jump_s:.4f})")
    check(worst_jump_f <= worst_jump_s * 1.6 + 1e-4,
          f"no snap after the flicker ({worst_jump_f:.4f} vs {worst_jump_s:.4f})")


def test_the_filter_is_fed_through_the_flicker():
    r = Rig(glide=0.0)
    for _ in range(20):
        r.frame(make_hand())
    r.frame(make_hand(shift=(0.01, 0.0)))
    before = getattr(r.sim.e, "filtered_xy", None)
    r.frame(_flicker((0.02, 0.0)))
    after = getattr(r.sim.e, "filtered_xy", None)
    check(before is not None and after is not None and after[0] > before[0],
          f"the continuous filtered point moves on a flicker frame ({before} -> {after})")


def _tremor_run(flicker_every=None, glide=None, seed=7):
    """-> (OS cursor spread, HUD reticle spread), each the worse of x and y."""
    r = Rig(glide=glide)
    rng = random.Random(seed)
    xs, ys, hx, hy = [], [], [], []
    for i in range(150):                          # 5 s at 30 fps, hand "still"
        jit = (rng.uniform(-0.003, 0.003), rng.uniform(-0.003, 0.003))
        if flicker_every and i % flicker_every == flicker_every - 1:
            r.frame(_flicker(jit))
        else:
            r.frame(make_hand(shift=jit))
        if i >= 30 and r.cursor is not None:
            xs.append(r.cursor[0])
            ys.append(r.cursor[1])
        if i >= 30 and r.sim.e.hand_xy is not None:
            hx.append(r.sim.e.hand_xy[0])
            hy.append(r.sim.e.hand_xy[1])
    return max(_spread(xs), _spread(ys)), max(_spread(hx), _spread(hy))


SEEDS = range(1, 21)


def test_resting_tremor_stays_under_the_spread_limit_on_the_os_path():
    plain = [_tremor_run(seed=s)[0] for s in SEEDS]
    flick = [_tremor_run(flicker_every=9, seed=s)[0] for s in SEEDS]
    worst, worst_f = max(plain), max(flick)
    added = max(f - p for p, f in zip(plain, flick))
    print(f"      OS tremor spread, worst of {len(SEEDS)} seeds: {worst:.4f}; with a "
          f"flicker every 9 frames {worst_f:.4f}; most a flicker adds {added:.4f} "
          f"(limit {SPREAD_LIMIT})")
    check(worst < SPREAD_LIMIT,
          f"+/-0.003 tremor: OS cursor spread under {SPREAD_LIMIT} ({worst:.4f})")
    check(worst_f < SPREAD_LIMIT,
          f"tremor with a flicker every 9 frames: still under {SPREAD_LIMIT} ({worst_f:.4f})")
    # The same tremor with a one-frame raw-pose flicker in it is the same resting
    # hand: the flicker must not add shake (a quarter of the deadzone, at most).
    check(added <= 0.001,
          f"a one-frame pose flicker adds no shake to a resting hand ({added:.4f})")


def test_a_deliberate_move_still_arrives():
    r = Rig()
    for _ in range(20):
        r.frame(make_hand())
    start = r.cursor
    for k in range(1, 16):
        r.frame(make_hand(shift=(0.006 * k, 0.0)))
    for _ in range(30):
        r.frame(make_hand(shift=(0.09, 0.0)))
    exp = r.sim.e.filtered_xy if hasattr(r.sim.e, "filtered_xy") else None
    check(r.cursor[0] > start[0] + 0.2,
          f"a 0.09 hand move carries the cursor ({start[0]:.3f} -> {r.cursor[0]:.3f})")
    check(exp is not None and abs(r.cursor[0] - exp[0]) < 0.006,
          f"a still hand settles on the engine's filtered point "
          f"({r.cursor[0]:.4f} vs {exp[0] if exp else None})")


# ---- PointerBackend glide ------------------------------------------------- #


def test_glide_steps_toward_the_target_and_lands():
    rec = Recorder()
    p = _pointer(rec, glide=0.5)
    p.execute([("move", 0.2, 0.2)])
    p.execute([("move", 0.6, 0.2)])
    m = rec.moves()
    check(len(m) == 2 and abs(m[0][0] - 0.2) < 1e-4,
          f"the first move goes straight there ({m[:1]})")
    check(len(m) == 2 and 0.3 < m[1][0] < 0.5,
          f"a far target is approached, not jumped to ({m[1:] if len(m) > 1 else m})")
    for _ in range(20):
        p.execute([])                                 # frames with no new target
    m = rec.moves()
    check(abs(m[-1][0] - 0.6) < 2.0 / FULL,
          f"empty frames finish the glide on the target ({m[-1][0]:.5f})")
    n = len(rec.calls)
    p.execute([])
    check(len(rec.calls) == n, "once landed, an empty frame sends nothing")


def test_a_click_lands_on_the_target_not_a_midpoint():
    for kind, flag in (("click", MOUSEEVENTF_LEFTDOWN),
                       ("drag_start", MOUSEEVENTF_LEFTDOWN),
                       ("right_click", MOUSEEVENTF_RIGHTDOWN)):
        rec = Recorder()
        p = _pointer(rec, glide=0.5)
        p.execute([("move", 0.2, 0.3)])
        p.execute([("move", 0.7, 0.3), (kind,)])
        i = next(j for j, c in enumerate(rec.calls) if c[0] == flag)
        last = [c for c in rec.calls[:i] if c[0] == PointerBackend.MOVE_FLAGS][-1]
        check(abs(last[1] / FULL - 0.7) < 2.0 / FULL,
              f"{kind}: the cursor is on the target when the button goes down "
              f"({last[1] / FULL:.4f})")


def test_glide_zero_is_the_old_pass_through():
    rec = Recorder()
    p = _pointer(rec, glide=0.0)
    p.execute([("move", 0.2, 0.2)])
    p.execute([("move", 0.6, 0.2)])
    check([round(x, 3) for x, _ in rec.moves()] == [0.2, 0.6],
          f"glide=0 jumps to each target ({rec.moves()})")


def test_glide_env_and_reset():
    import os

    from modules import gesture_pointer as gp
    saved = os.environ.get("JARVIS_POINTER_GLIDE")
    try:
        os.environ["JARVIS_POINTER_GLIDE"] = "0.3"
        check(abs(gp.glide_from_env() - 0.3) < 1e-9, "JARVIS_POINTER_GLIDE=0.3 is read")
        os.environ["JARVIS_POINTER_GLIDE"] = "5"
        check(gp.glide_from_env() <= 0.9, "a glide that would never land is clamped")
        os.environ["JARVIS_POINTER_GLIDE"] = "nope"
        check(gp.glide_from_env() == gp.DEFAULT_GLIDE, "an unparseable value is the default")
    finally:
        if saved is None:
            os.environ.pop("JARVIS_POINTER_GLIDE", None)
        else:
            os.environ["JARVIS_POINTER_GLIDE"] = saved
    rec = Recorder()
    p = _pointer(rec, glide=0.5)
    p.execute([("move", 0.2, 0.2)])
    p.release_all()
    p.execute([("move", 0.8, 0.8)])
    check(abs(rec.moves()[-1][0] - 0.8) < 1e-4,
          "after release_all the next engage starts fresh (no glide from the old spot)")


def test_relative_moves_read_the_live_cursor():
    rec = Recorder()
    p = PointerBackend(send_fn=rec, cursor_fn=lambda: (0.5, 0.5), glide=0.5)
    p.execute([("move_delta", 0.1, 0.0)])
    p.execute([])
    m = rec.moves()
    check(len(m) == 1 and abs(m[0][0] - 0.6) < 1e-4,
          f"a relative move is sent once, from the live cursor ({m})")


# ---- logs ------------------------------------------------------------------ #


def test_startup_names_the_mapping_and_the_sensitivity():
    import gesture_daemon as gd
    fn = getattr(gd, "pointer_config_line", None)
    check(fn is not None, "the daemon has a pointer startup line")
    if fn is None:
        return
    line = fn(GestureConfig(sensitivity=LIVE_SENS), 0.5)
    print(f"      {line}")
    for want in ("mapping=absolute", "sensitivity=3", "effective=2", "(capped)",
                 "box=35%", "glide=0.5", "min_cutoff="):
        check(want in line, f"absolute line names {want!r}")
    rel = fn(GestureConfig(sensitivity=1.5, mapping_mode="relative"), 0.0)
    for want in ("mapping=relative", "gain=1.4", "effective=1.5"):
        check(want in rel, f"relative line names {want!r}")
    check("(capped)" not in rel, "an uncapped sensitivity is not called capped")
    src = Path(gd.__file__).read_text(encoding="utf-8")
    body = src[src.index("def _session("):]
    check("print(pointer_config_line(engine.cfg, pointer.glide)" in body,
          "_session prints it once the engine and the pointer exist")


def test_dropouts_while_engaged_are_logged_once_each():
    import gesture_daemon as gd
    cls = getattr(gd, "EngagedLog", None)
    check(cls is not None, "the daemon has an engaged-hand log")
    if cls is None:
        return
    lines = []
    log = cls(emit=lines.append)
    t = 0.0

    def run(hand, before, after, n=1):
        nonlocal t
        for _ in range(n):
            log.frame(hand=hand, engaged_before=before, engaged_after=after, now=t)
            t += 1 / 30

    run(True, True, True, 10)
    run(False, True, True, 1)          # a one-frame tracker miss
    run(True, True, True, 5)
    check(lines == [], f"a one-frame miss is not logged ({lines})")
    run(False, True, True, 9)          # 0.3 s gap
    run(True, True, True, 3)
    check(len(lines) == 1 and "hand back after 0.30 s (engaged=yes)" in lines[0],
          f"a 0.3 s dropout is one line with its length ({lines})")
    run(False, True, True, 60)
    run(False, True, False, 1)         # the engine gave up
    run(False, False, False, 30)
    check(len(lines) == 2 and "disengaged" in lines[1],
          f"a dropout that ends the engagement says so, once ({lines[1:]})")
    run(True, False, False, 5)
    run(False, False, False, 20)
    run(True, False, False, 5)
    check(len(lines) == 2, f"a hand coming and going while NOT engaged is quiet ({lines[2:]})")


def test_a_denial_while_engaged_is_logged():
    import gesture_daemon as gd
    cls = getattr(gd, "EngagedLog", None)
    d, _events, cfgmod, _gd = _daemon()
    lines = []
    if cls is not None:
        d._engaged_log = cls(emit=lines.append)
    sim = Sim(GestureEngine())
    sim.feed(INDEX_UP, 35)
    assert sim.e.engaged, "harness: index hold must engage"
    intents = sim.feed(make_hand(shift=(0.05, 0.0)), 3)
    d._last_owner_t = sim.t - 4.2

    class _Stranger:
        confirmed = False

    rec = Recorder()
    _with_target(cfgmod, "os", lambda: d._handle_intents(
        sim.e, PointerBackend(send_fn=rec), _Stranger(), None, None, intents or [("move", .5, .5)],
        False, "Right", sim.t))
    check(not sim.e.engaged, "the denial released control")
    check(len(lines) == 1 and "DENIED while engaged" in lines[0]
          and "4.2 s ago" in lines[0],
          f"one DENIED line with the owner's last sighting ({lines})")
    _with_target(cfgmod, "os", lambda: d._handle_intents(
        sim.e, PointerBackend(send_fn=rec), _Stranger(), None, None, [("move", .5, .5)],
        False, "Right", sim.t))
    check(len(lines) == 1, "a denial with nothing engaged adds no line")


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
