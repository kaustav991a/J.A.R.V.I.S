import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_click.py - one pinch decision, and fingers that don't flicker.

WHY THIS EXISTS
---------------
WP-4.8 step 7, live 2026-12-22: pinches and hand signs "unreliable". The audit
found three pinch decisions stacked on one hand:

  1. the engine's _PinchTracker (hysteresis 0.30/0.60 + 2-frame debounce),
     which decides Windows clicks;
  2. the daemon's own PINCH_FRAMES = 2 wait before showing "pinch";
  3. GestureCursor.jsx's separate threshold (pinch_amount >= 0.9 for 2
     frames), which decided HUD clicks on the way IN -- so a pinch the engine
     rejected (d_left ~0.32) still clicked the HUD, and a pinch-and-hold
     (the dwell right-click) left-clicked the HUD first.

And finger extension was a bare `tip farther than PIP` test: a finger on the
boundary flipped palm <-> other every few frames.

Now the daemon bumps a `click_seq` in the cursor payload once per ENGINE click
while the HUD is the target, the HUD clicks when it goes up, the daemon shows
the engine's pinch state directly, and extension needs a 0.1 x hand_size margin
to come back after a curl.

hud_clicks() below is the JSX rule, line for line; test_hud_source_pins checks
the JSX still says it.
"""
import math
import re
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_gesture_engine import (  # noqa: E402
    HAND_SIZE, PALM, PIP_IDX, TIP_IDX, WRIST_POS, Sim, _daemon, _FakePointer,
    _FakeStranger, _with_target, make_hand, pinched)

JSX = HERE.parent / "jarvis-frontend" / "src" / "components" / "GestureCursor.jsx"

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def hud_clicks(payloads) -> int:
    """GestureCursor.jsx onCursor: click when click_seq goes up; the first
    payload only sets the baseline."""
    last, n = None, 0
    for p in payloads:
        seq = p.get("click_seq")
        if isinstance(seq, int):
            if last is not None and seq > last:
                n += 1
            last = seq
    return n


def _run(target, frames):
    """Feed frames through the REAL engine and the REAL daemon dispatch."""
    d, events, cfgmod, gd = _daemon()
    sim = Sim()
    sim.feed(make_hand(ext=("index",)), 35)          # index hold engages
    assert sim.e.engaged, "harness: must engage"
    sim.feed(PALM, 30)
    ptr = _FakePointer()
    engine_clicks = 0

    def go():
        nonlocal engine_clicks
        for f in frames:
            intents = sim.e.process(f, sim.t)
            engine_clicks += sum(1 for i in intents if i[0] == "click")
            d._handle_intents(sim.e, ptr, _FakeStranger(), None, f, intents,
                              True, "Right", sim.t)
            sim.t += sim.dt
    _with_target(cfgmod, target, go)
    win = sum(1 for batch in ptr.executed for i in batch if i[0] == "click")
    payloads = [e["p"] for e in events if e["ev"] == gd.EV_GESTURE_CURSOR]
    return engine_clicks, win, hud_clicks(payloads), payloads


TAP = [pinched(0.15)] * 4 + [PALM] * 10
NEAR_MISS = [pinched(0.32)] * 4 + [PALM] * 10     # never crosses pinch_down 0.30
HOLD = [pinched(0.15)] * 50 + [PALM] * 10         # dwell = right click, not left


# ── one pinch, one click ────────────────────────────────────────────────────
def test_one_tap_is_one_click_on_each_path():
    eng, win, hud, _p = _run("os", TAP)
    check(eng == 1, f"the engine commits one click for one tap ({eng})")
    check(win == 1 and hud == 0, f"Windows target: 1 OS click, 0 HUD clicks ({win}, {hud})")
    eng, win, hud, p = _run("hud", TAP)
    check(win == 0 and hud == 1,
          f"HUD target: 0 OS clicks, exactly 1 HUD click ({win}, {hud}; "
          f"click_seq in payload: {'click_seq' in (p[-1] if p else {})})")


def test_a_pinch_the_engine_rejects_clicks_nothing():
    for target in ("os", "hud"):
        eng, win, hud, _p = _run(target, NEAR_MISS)
        check(eng == 0 and win == 0 and hud == 0,
              f"{target}: a near-miss pinch (0.32) clicks nowhere ({eng}, {win}, {hud})")


def test_a_held_pinch_does_not_left_click_the_hud():
    eng, win, hud, _p = _run("hud", HOLD)
    check(eng == 0 and hud == 0, f"a dwell hold never left-clicks the HUD ({eng}, {hud})")


def test_the_ring_shows_the_engines_pinch_at_once():
    d, events, cfgmod, gd = _daemon()
    sim = Sim()
    sim.feed(make_hand(ext=("index",)), 35)
    sim.feed(PALM, 30)
    first_down = None
    shown_at = None
    for k, f in enumerate([pinched(0.15)] * 8):
        intents = sim.e.process(f, sim.t)
        _with_target(cfgmod, "hud", lambda: d._handle_intents(
            sim.e, _FakePointer(), _FakeStranger(), None, f, intents, True, "Right", sim.t))
        sim.t += 0.04                                # > 1/30 s: no coalescing
        if first_down is None and sim.e._left.down:
            first_down = k
        last = [e["p"] for e in events if e["ev"] == gd.EV_GESTURE_CURSOR][-1]
        if shown_at is None and last.get("pose") == "pinch":
            shown_at = k
    check(first_down is not None and shown_at == first_down,
          f"'pinch' shows on the engine's frame, no extra daemon wait "
          f"(engine {first_down}, payload {shown_at})")


def test_hud_source_pins():
    src = JSX.read_text(encoding="utf-8", errors="replace")
    check("click_seq" in src, "GestureCursor.jsx clicks on click_seq")
    check(not re.search(r"\bPINCH_ON\b|pinchRun", src),
          "GestureCursor.jsx no longer runs its own pinch threshold")
    check(re.search(r"seq\s*>\s*lastSeq", src) is not None,
          "and clicks only when the number goes up")


# ── fingers on the boundary ─────────────────────────────────────────────────
def _ring_at(delta_hs):
    """An open palm whose ring tip sits delta_hs x hand_size beyond the PIP
    (measured from the wrist, like the engine does)."""
    lm = list(make_hand())
    pip = lm[PIP_IDX["ring"]]
    vx, vy = pip[0] - WRIST_POS[0], pip[1] - WRIST_POS[1]
    d = math.hypot(vx, vy)
    s = (d + delta_hs * HAND_SIZE) / d
    lm[TIP_IDX["ring"]] = (WRIST_POS[0] + vx * s, WRIST_POS[1] + vy * s, 0.0)
    return lm


def test_a_finger_hovering_on_the_boundary_does_not_flicker():
    sim = Sim()
    sim.feed(PALM, 10)
    poses = []
    for k in range(60):                              # +/-0.03 hs in 3-frame runs
        sim.feed(_ring_at(0.03 if (k // 3) % 2 == 0 else -0.03), 1)
        poses.append(sim.e.pose)
    changes = sum(1 for a, b in zip(poses, poses[1:]) if a != b)
    check(changes <= 1, f"boundary hover: at most one pose change in 60 frames ({changes})")


def test_a_real_curl_still_changes_the_pose():
    sim = Sim()
    sim.feed(PALM, 10)
    sim.feed(_ring_at(-0.4), 4)
    curled = sim.e.pose
    sim.feed(_ring_at(0.4), 4)
    check(curled != "palm" and sim.e.pose == "palm",
          f"a real curl and re-extension still switch ({curled} -> {sim.e.pose})")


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
