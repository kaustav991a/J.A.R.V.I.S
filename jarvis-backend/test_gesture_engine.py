"""Phase G3 + G5.1 — harness for the gesture state machine + pointer backend.

No camera, no mediapipe, no ctypes side effects: synthetic 21-landmark hands
are fed through GestureEngine and intents are asserted. Covers the G3
natural-grab vocabulary (index-up start, back-of-hand stop, palm-centroid
move, fist grab drag, two-finger scroll) plus the G5.1 ergonomics rework:
quick pinch = left click / held pinch = DWELL right click (both on release),
thumb+middle right-click RETIRED, relative trackpad move_delta with an
acceleration curve, and back-of-hand CLUTCH (freeze + reposition, no jump).
"""

import modules.utf8_stdout  # noqa: F401

from modules.gesture_camera import decorate_url
from modules.gesture_engine import GestureConfig, GestureEngine, OneEuroFilter
from modules.gesture_pointer import (
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_WHEEL,
    PointerBackend,
    to_absolute,
)

# ------------------------------------------------------------------ #
# synthetic hand builder
# ------------------------------------------------------------------ #

WRIST_POS = (0.5, 0.6)
FINGER_X = {"index": 0.44, "middle": 0.50, "ring": 0.53, "pinky": 0.56}
PIP_IDX = {"index": 6, "middle": 10, "ring": 14, "pinky": 18}
TIP_IDX = {"index": 8, "middle": 12, "ring": 16, "pinky": 20}
HAND_SIZE = 0.15  # wrist -> middle MCP


def make_hand(ext=("index", "middle", "ring", "pinky"), pinch=None,
              facing=True, shift=(0.0, 0.0)):
    """21 (x, y, z) landmarks. pinch = ("left"|"right", normalised_distance).
    shift translates the whole hand (drives the palm-centroid cursor)."""
    lm = [(WRIST_POS[0], WRIST_POS[1], 0.0)] * 21
    lm[9] = (0.5, WRIST_POS[1] - HAND_SIZE, 0.0)          # middle MCP
    lm[5] = ((0.44, 0.47, 0.0) if facing else (0.56, 0.47, 0.0))   # index MCP
    lm[17] = ((0.56, 0.48, 0.0) if facing else (0.44, 0.48, 0.0))  # pinky MCP
    lm[13] = (0.53, 0.475, 0.0)                            # ring MCP
    for name, x in FINGER_X.items():
        if name in ext:
            pip, tip = (x, 0.40), (x, 0.32)
        else:
            pip, tip = (x, 0.48), (x, 0.55)
        lm[PIP_IDX[name]] = (pip[0], pip[1], 0.0)
        lm[TIP_IDX[name]] = (tip[0], tip[1], 0.0)
    if pinch is None:
        lm[4] = (0.70, 0.55, 0.0)  # thumb far from every fingertip
    else:
        which, d = pinch
        anchor = lm[TIP_IDX["index" if which == "left" else "middle"]]
        lm[4] = (anchor[0] + d * HAND_SIZE, anchor[1], 0.0)
    if shift != (0.0, 0.0):
        lm = [(p[0] + shift[0], p[1] + shift[1], p[2]) for p in lm]
    return lm


PALM = make_hand()                                   # open palm, facing camera
PALM_BACK = make_hand(facing=False)                  # back of hand = stop sign
FIST = make_hand(ext=())                             # grab
INDEX_UP = make_hand(ext=("index",))                 # start trigger
SCROLL_POSE = make_hand(ext=("index", "middle"))


def palm_at(dx, dy=0.0):
    return make_hand(shift=(dx, dy))


def pinched(d=0.2, which="left"):
    """A pinch with the hand otherwise open: the pinching finger dips to the
    thumb, every other finger stays extended (that is what arms the click)."""
    ext = (("middle", "ring", "pinky") if which == "left"
           else ("index", "ring", "pinky"))
    return make_hand(ext=ext, pinch=(which, d))


class Sim:
    """Feeds frames at a fixed fps with monotonically increasing time."""

    def __init__(self, engine=None, fps=30.0):
        self.e = engine or GestureEngine()
        self.dt = 1.0 / fps
        self.t = 0.0

    def feed(self, frame, n=1):
        out = []
        for _ in range(n):
            out += self.e.process(frame, self.t)
            self.t += self.dt
        return out


CMD_INTENTS = ("stop", "swipe_left", "swipe_right", "swipe_up", "swipe_down",
               "dismiss", "summon")


def ptr(out):
    """Pointer-level intents only: WP-3.3 command intents are asserted separately
    (palm-stop is legitimately available before control is engaged)."""
    return [i for i in out if i[0] not in CMD_INTENTS]


def engaged_sim():
    sim = Sim()
    assert sim.feed(INDEX_UP, 35) == [("engaged",)]
    assert sim.e.engaged
    return sim


def kinds(intents):
    return [i[0] for i in intents]


# ------------------------------------------------------------------ #
# start / stop gates
# ------------------------------------------------------------------ #

def test_index_hold_starts_control():
    sim = Sim()
    assert sim.feed(INDEX_UP, 35) == [("engaged",)]
    assert sim.e.engaged


def test_brief_index_does_not_start():
    assert Sim().feed(INDEX_UP, 20) == []


def test_palm_or_fist_never_starts():
    sim = Sim()
    out = ptr(sim.feed(PALM, 60) + sim.feed(FIST, 60) + sim.feed(PALM_BACK, 60))
    assert out == []
    assert not sim.e.engaged


def test_waving_hand_never_starts():
    sim = Sim()
    out = []
    for _ in range(12):  # open/close chatter, nothing held for a second
        out += sim.feed(PALM, 5)
        out += sim.feed(FIST, 5)
    assert ptr(out) == []


def test_back_hand_hold_stops_control():
    sim = engaged_sim()
    out = sim.feed(PALM_BACK, 55)
    assert out == [("disengaged",)]
    assert not sim.e.engaged
    assert sim.feed(pinched(), 6) == []  # gestures dead after stop


def test_brief_back_hand_does_not_stop():
    sim = engaged_sim()
    assert kinds(sim.feed(PALM_BACK, 30)).count("disengaged") == 0
    assert sim.e.engaged


def test_start_progress_reports_while_arming():
    sim = Sim()
    sim.feed(INDEX_UP, 15)
    assert 0.0 < sim.e.start_progress < 1.0


def test_back_palm_freezes_cursor_while_arming():
    sim = engaged_sim()
    sim.feed(PALM, 40)  # settle
    out = sim.feed(make_hand(facing=False, shift=(0.1, 0.0)), 20)
    assert [i for i in out if i[0] == "move"] == []


# ------------------------------------------------------------------ #
# cursor movement (palm centroid)
# ------------------------------------------------------------------ #

def test_no_move_or_click_before_start():
    sim = Sim()
    out = ptr(sim.feed(PALM, 20) + sim.feed(pinched(), 6) + sim.feed(FIST, 6))
    assert out == []


def test_palm_moves_cursor_margin_mapped():
    sim = engaged_sim()
    out = sim.feed(PALM, 40)  # hold until the filter settles
    moves = [i for i in out if i[0] == "move"]
    assert moves, "engaged open palm must move the cursor"
    assert abs(moves[-1][1] - 0.516) < 0.03    # centroid 0.5075, sensitivity 1.5
    out2 = sim.feed(palm_at(0.15), 40)
    moves2 = [i for i in out2 if i[0] == "move"]
    assert moves2 and moves2[-1][1] > moves[-1][1] + 0.15  # followed rightwards
    assert all(0.0 <= m[1] <= 1.0 and 0.0 <= m[2] <= 1.0 for m in moves + moves2)


def test_deadzone_holds_steady_cursor():
    sim = engaged_sim()
    sim.feed(PALM, 40)  # settle on the target first
    out = []
    for i in range(10):  # sub-deadzone jitter
        out += sim.feed(palm_at(0.0005 * (-1) ** i))
    assert [i for i in out if i[0] == "move"] == []


def test_index_only_does_not_move_cursor_when_active():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(make_hand(ext=("index",), shift=(0.1, 0.0)), 20)
    assert [i for i in out if i[0] == "move"] == []


# ------------------------------------------------------------------ #
# clicks (pinch tap — click fires on pinch-land, never drags)
# ------------------------------------------------------------------ #

def test_pinch_tap_clicks_fast():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 4)          # quick pinch: click fires on release
    out += sim.feed(PALM, 8)
    k = kinds(out)
    assert k.count("click") == 1
    assert "drag_start" not in k and "double_click" not in k and "right_click" not in k


def test_pinch_hold_is_dwell_right_click():
    # G5.1: a left pinch HELD past dwell_right_click_s is a RIGHT click (on
    # release) — never a left click, never a drag (grab is the fist).
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 50)         # held ~1.67s >= 1.5s dwell
    out += sim.feed(PALM, 8)              # release -> decision
    k = kinds(out)
    assert k.count("right_click") == 1
    assert "click" not in k and "double_click" not in k
    assert "drag_start" not in k and "drag_end" not in k


def test_double_tap_same_spot_double_clicks():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 4)
    out += sim.feed(PALM, 8)
    out += sim.feed(pinched(), 4)
    out += sim.feed(PALM, 8)
    k = kinds(out)
    assert k.count("click") == 1 and k.count("double_click") == 1
    assert k.index("click") < k.index("double_click")


def test_slow_second_tap_stays_single():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 4)
    out += sim.feed(PALM, 35)             # > double_window_s apart
    out += sim.feed(pinched(), 4)
    out += sim.feed(PALM, 8)
    k = kinds(out)
    assert k.count("click") == 2 and "double_click" not in k


def test_two_clicks_far_apart_stay_single():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 4)
    out += sim.feed(PALM, 8)              # release the first tap AT spot 0
    out += sim.feed(palm_at(0.15), 12)    # then travel to a new spot
    out += sim.feed(make_hand(ext=("middle", "ring", "pinky"),
                              pinch=("left", 0.2), shift=(0.15, 0.0)), 4)
    out += sim.feed(palm_at(0.15), 8)     # release the second tap AT spot 0.15
    k = kinds(out)
    assert k.count("click") == 2 and "double_click" not in k


def test_single_frame_chatter_rejected():
    sim = engaged_sim()
    out = []
    for _ in range(10):  # one-frame pinch blips must be debounced away
        out += sim.feed(pinched(), 1)
        out += sim.feed(PALM, 3)
    assert [i for i in out if i[0] in ("click", "double_click")] == []


def test_cursor_frozen_during_pinch():
    sim = engaged_sim()
    sim.feed(PALM, 40)                                    # settle
    out = []
    for i in range(6):  # hand wobbles while pinched — cursor must not budge
        out += sim.feed(make_hand(ext=("middle", "ring", "pinky"),
                                  pinch=("left", 0.2), shift=(0.02 * i, 0.01)))
    assert [i for i in out if i[0] == "move"] == []


def test_thumb_middle_no_longer_right_clicks():
    # thumb+middle was RETIRED as the right-click in G5.1 (it reads as an
    # ambiguous "other" pose now); right-click is the left-pinch dwell instead.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(which="right"), 6)
    out += sim.feed(PALM, 6)
    k = kinds(out)
    assert "right_click" not in k and "click" not in k


def test_quick_then_dwell_are_different_clicks():
    # same finger pair, two hold lengths -> two different clicks.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 4) + sim.feed(PALM, 40)      # quick -> left click
    out += sim.feed(pinched(), 50) + sim.feed(PALM, 8)     # held  -> right click
    k = kinds(out)
    assert k.count("click") == 1 and k.count("right_click") == 1
    assert k.index("click") < k.index("right_click")


# ------------------------------------------------------------------ #
# grab (fist) — drag & drop, fully separate from click
# ------------------------------------------------------------------ #

def test_fist_grabs_drags_and_drops():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(FIST, 6)               # close hand -> mouse down
    for i in range(6):
        out += sim.feed(make_hand(ext=(), shift=(0.02 * i, 0.0)))
    out += sim.feed(PALM, 6)              # open hand -> drop
    k = kinds(out)
    assert k.count("drag_start") == 1 and k.count("drag_end") == 1
    assert "click" not in k and "double_click" not in k
    drag_moves = [i for i in out[k.index("drag_start"):] if i[0] == "move"]
    assert drag_moves, "cursor must keep moving while dragging"
    assert k.index("drag_start") < k.index("drag_end")


def test_click_fires_with_other_fingers_curled():
    # thumb+index touch with the rest of the hand relaxed/curled is still a
    # click — the old middle+ring-extended gate silently dropped these.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(make_hand(ext=(), pinch=("left", 0.2)), 4)
    out += sim.feed(PALM, 8)
    k = kinds(out)
    assert k.count("click") == 1
    assert "drag_start" not in k and "double_click" not in k


def test_grab_with_thumb_near_middle_never_right_clicks():
    # a closed hand with the thumb parked over the MIDDLE (not pinching index)
    # is a grab, never a right click.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(make_hand(ext=(), pinch=("right", 0.2)), 10)
    out += sim.feed(PALM, 6)
    k = kinds(out)
    assert "right_click" not in k and "click" not in k
    assert k.count("drag_start") == 1 and k.count("drag_end") == 1


def test_drag_sticky_through_classify_flicker():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(FIST, 6)                                # grab
    out += sim.feed(make_hand(ext=("index", "ring")), 6)   # "other" mid-drag
    out += sim.feed(make_hand(ext=(), shift=(0.08, 0.0)), 6)
    out += sim.feed(PALM, 6)                               # only open palm drops
    k = kinds(out)
    assert k.count("drag_start") == 1 and k.count("drag_end") == 1
    assert [i for i in out[:-6] if i[0] == "drag_end"] == []  # not dropped early


def test_tilted_fist_one_finger_misread_still_grabs():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(make_hand(ext=("middle",)), 6)  # tip-PIP misreads one finger
    out += sim.feed(PALM, 6)
    k = kinds(out)
    assert k.count("drag_start") == 1 and k.count("drag_end") == 1


def test_tracking_loss_releases_drag_then_disengages():
    sim = engaged_sim()
    sim.feed(PALM, 40)
    sim.feed(FIST, 6)
    out = sim.feed(None, 75)  # hand leaves the frame mid-drag
    k = kinds(out)
    assert k.count("drag_end") == 1 and k.count("disengaged") == 1
    assert k.index("drag_end") < k.index("disengaged")
    assert not sim.e.engaged


# ------------------------------------------------------------------ #
# G6.2 — click / right-click / grab reliability (live-run bug)
# ------------------------------------------------------------------ #

def test_slow_tap_is_left_click_not_right():
    # A deliberate (slow) tap under the raised dwell is a LEFT click. At the old
    # 0.5 s dwell an ~0.6 s pinch was misclassified as a right click.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 18)   # ~0.6 s hold (18 frames @ 30 fps)
    out += sim.feed(PALM, 8)        # release -> decision
    k = kinds(out)
    assert k.count("click") == 1 and "right_click" not in k


def test_fist_thumb_near_index_grabs_not_right_clicks():
    # A closed hand whose thumb rests NEAR the index (the old 0.30-0.40 overlap
    # zone) is a GRAB, not a long pinch — previously it fired a spurious click /
    # right click and the grab never engaged.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(make_hand(ext=(), pinch=("left", 0.35)), 12)  # thumb near index
    out += sim.feed(PALM, 6)
    k = kinds(out)
    assert k.count("drag_start") == 1 and k.count("drag_end") == 1
    assert "right_click" not in k and "click" not in k


def test_curled_click_does_not_bleed_into_grab():
    # A curled-hand pinch tap must not turn into a drag as the hand reopens/closes
    # through the fist-shaped zone (grab cooldown); a real grab a beat later still
    # engages.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(make_hand(ext=(), pinch=("left", 0.2)), 4)   # curled quick tap
    early = sim.feed(FIST, 4)     # fist within the post-pinch cooldown
    late = sim.feed(FIST, 14)     # fist past the cooldown -> real grab
    assert kinds(out + early).count("click") == 1
    assert "drag_start" not in kinds(early)   # cooldown suppressed the bleed
    assert kinds(late).count("drag_start") == 1


def test_g62_click_knobs_env_tunable():
    import os
    keys = ("JARVIS_PINCH_DOWN", "JARVIS_PINCH_UP",
            "JARVIS_DWELL_RIGHT_CLICK_S", "JARVIS_GRAB_AFTER_PINCH_S")
    saved = {k: os.environ.get(k) for k in keys}
    try:
        os.environ["JARVIS_PINCH_DOWN"] = "0.25"
        os.environ["JARVIS_PINCH_UP"] = "0.55"
        os.environ["JARVIS_DWELL_RIGHT_CLICK_S"] = "0.9"
        os.environ["JARVIS_GRAB_AFTER_PINCH_S"] = "0.4"
        c = GestureConfig.from_env()
        assert abs(c.pinch_down - 0.25) < 1e-9
        assert abs(c.pinch_up - 0.55) < 1e-9
        assert abs(c.dwell_right_click_s - 0.9) < 1e-9
        assert abs(c.grab_after_pinch_s - 0.4) < 1e-9
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ------------------------------------------------------------------ #
# G6.4 — a hand CLOSING into a fist transits the pinch zone
# ------------------------------------------------------------------ #

# mid-close: thumb and index are touching, so this reads as a PINCH (d < 0.30)
CLOSING = make_hand(ext=(), pinch=("left", 0.2))
# committed fist with the thumb parked near the index: d=0.45 is >= pinch_down
# (0.30) so the POSE is "fist", but still <= pinch_up (0.60), so an
# already-registered pinch will NOT release here. That gap is the whole bug.
FIST_THUMB_IN = make_hand(ext=(), pinch=("left", 0.45))


def engaged_sim_cfg(**kw):
    sim = Sim(GestureEngine(GestureConfig(**kw)))
    assert sim.feed(INDEX_UP, 35) == [("engaged",)]
    return sim


def test_closing_fist_transit_grabs_not_right_clicks():
    # THE live 2026-07-25 failure, reproduced. Every previous grab test fed a fist
    # straight from an open palm, so the pinch never registered on the way in — a
    # real hand cannot do that. Closing drags thumb and index through the pinch
    # zone, so the pinch lands BEFORE the fist pose commits; the fist then holds
    # d_left under pinch_up so the pinch never releases, rides out the entire grab,
    # and comes up past dwell_right_click_s as a RIGHT CLICK — while drag_start,
    # which requires `not _left.down`, never fires at all.
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(CLOSING, 3)             # transit -> pinch registers down
    out += sim.feed(FIST_THUMB_IN, 50)     # ~1.7s of fist, past the 1.5s dwell
    out += sim.feed(PALM, 6)               # open -> drop
    k = kinds(out)
    assert k.count("drag_start") == 1, f"the grab must fire, got {k}"
    assert k.count("drag_end") == 1, f"and drop on open, got {k}"
    assert "right_click" not in k, f"a grab must never right-click, got {k}"
    assert "click" not in k, f"a grab must never click, got {k}"
    assert k.index("drag_start") < k.index("drag_end")


def test_grab_transit_still_drags_the_cursor():
    # the reclassified grab must behave like any other drag, not just emit once
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(CLOSING, 3)
    out += sim.feed(FIST_THUMB_IN, 4)
    for i in range(6):
        out += sim.feed(make_hand(ext=(), pinch=("left", 0.45),
                                  shift=(0.02 * i, 0.0)))
    out += sim.feed(PALM, 6)
    k = kinds(out)
    assert k.count("drag_start") == 1 and k.count("drag_end") == 1
    moves = [i for i in out[k.index("drag_start"):] if i[0] == "move"]
    assert moves, "cursor must keep moving while dragging"


def test_fist_after_the_transit_window_leaves_the_pinch_alone():
    # The reclassify is time-boxed on purpose. A pinch deliberately held well past
    # grab_transit_s is INTENT, so curling up afterwards must not retroactively
    # become a grab. Pins the window so it can't be widened until it swallows real
    # pinches. Since run 170819 it is not a right click either: the hand let go of
    # the hold by drifting into a fist (test_gesture_parked_pinch.py).
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(pinched(), 20)          # ~0.67s hold, past grab_transit_s=0.4
    out += sim.feed(FIST_THUMB_IN, 30)     # only now curl up
    out += sim.feed(PALM, 8)
    k = kinds(out)
    assert "drag_start" not in k, f"a matured pinch is not a grab, got {k}"
    assert "right_click" not in k, f"a hold that became a fist is nothing, got {k}"
    assert k.count("pinch_cancelled") == 1, f"and says so, got {k}"


def test_quick_tap_then_deliberate_fist_keeps_both():
    # regression guard on the neighbouring G6.2 behaviour: a quick tap is still a
    # click, and a fist a beat later is still a grab. The transit reclassify must
    # not eat the tap (it only ever touches a pinch that is STILL down).
    sim = engaged_sim()
    sim.feed(PALM, 40)
    out = sim.feed(make_hand(ext=(), pinch=("left", 0.2)), 4)   # tap
    out += sim.feed(PALM, 10)                                   # release -> click
    late = sim.feed(FIST_THUMB_IN, 14)                          # then a real grab
    assert kinds(out).count("click") == 1, f"tap survives, got {kinds(out)}"
    assert kinds(late).count("drag_start") == 1, f"grab fires, got {kinds(late)}"


def test_grab_transit_zero_disables_the_reclassify():
    # Safety valve: if the window ever misfires on someone's hand, 0 turns the
    # reclassify off: no grab. The old right click does not come back with it, since
    # a hold that parks as a fist is cancelled (run 170819).
    sim = engaged_sim_cfg(grab_transit_s=0.0)
    sim.feed(PALM, 40)
    out = sim.feed(CLOSING, 3)
    out += sim.feed(FIST_THUMB_IN, 50)
    out += sim.feed(PALM, 6)
    k = kinds(out)
    assert "drag_start" not in k, f"disabled -> no reclassify, got {k}"
    assert "right_click" not in k and k.count("pinch_cancelled") == 1, f"cancelled, got {k}"


def test_grab_transit_env_tunable():
    import os
    saved = os.environ.get("JARVIS_GRAB_TRANSIT_S")
    try:
        os.environ["JARVIS_GRAB_TRANSIT_S"] = "0.65"
        assert abs(GestureConfig.from_env().grab_transit_s - 0.65) < 1e-9
    finally:
        if saved is None:
            os.environ.pop("JARVIS_GRAB_TRANSIT_S", None)
        else:
            os.environ["JARVIS_GRAB_TRANSIT_S"] = saved


# ------------------------------------------------------------------ #
# scroll
# ------------------------------------------------------------------ #

def test_two_finger_scroll_up():
    sim = engaged_sim()
    out = []
    for i in range(10):  # hand moves up -> positive ticks, no cursor moves
        out += sim.feed(make_hand(ext=("index", "middle"),
                                  shift=(0.0, -0.012 * i)))
    # held there: the joystick keeps turning (run 004205; it used to need travel)
    out += sim.feed(make_hand(ext=("index", "middle"), shift=(0.0, -0.108)), 20)
    ticks =[i[1] for i in out if i[0] == "scroll"]
    assert sum(ticks) >= 3
    assert all(t > 0 for t in ticks)
    assert [i for i in out if i[0] == "move"] == []


# ------------------------------------------------------------------ #
# pose exposure (daemon/HUD live state)
# ------------------------------------------------------------------ #

def test_pose_attribute_tracks_committed_pose():
    sim = engaged_sim()
    sim.feed(PALM, 5)
    assert sim.e.pose == "palm"
    sim.feed(FIST, 5)
    assert sim.e.pose == "fist"
    sim.feed(PALM_BACK, 5)
    assert sim.e.pose == "back_palm"
    sim.feed(None, 2)          # 2 dropped frames: inside lost_grace_s (2026-12-22)
    assert sim.e.pose == "back_palm"
    sim.feed(None, 10)         # a real loss (> 0.25 s) clears it
    assert sim.e.pose == "none"


# ------------------------------------------------------------------ #
# One-Euro filter
# ------------------------------------------------------------------ #

def test_one_euro_converges_on_step():
    f = OneEuroFilter()
    f(0.0, 0.0)
    ys = [f(1.0, 0.033 * (i + 1)) for i in range(60)]
    assert ys == sorted(ys)      # monotonic approach, no overshoot
    assert ys[-1] > 0.95


def test_one_euro_attenuates_jitter():
    f = OneEuroFilter()
    xs = [0.5 + 0.05 * (-1) ** i for i in range(60)]
    ys = [f(x, 0.033 * i) for i, x in enumerate(xs)]
    tail = ys[10:]
    assert max(tail) - min(tail) < 0.05  # < half the input swing


# ------------------------------------------------------------------ #
# pointer backend (fake SendInput)
# ------------------------------------------------------------------ #

class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, flags, dx=0, dy=0, data=0):
        self.calls.append((flags, dx, dy, data))


def test_pointer_move_absolute_virtualdesk():
    rec = Recorder()
    PointerBackend(send_fn=rec).execute([("move", 0.5, 0.25)])
    flags, dx, dy, _ = rec.calls[0]
    assert flags == PointerBackend.MOVE_FLAGS
    assert abs(dx - 32768) <= 1 and abs(dy - 16384) <= 1


def test_pointer_click_and_drag_buttons():
    rec = Recorder()
    PointerBackend(send_fn=rec).execute(
        [("click",), ("drag_start",), ("drag_end",), ("right_click",)])
    flags = [c[0] for c in rec.calls]
    assert flags == [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP,
                     MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP,
                     MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP]


def test_pointer_double_click_is_two_clicks():
    rec = Recorder()
    PointerBackend(send_fn=rec).execute([("double_click",)])
    assert [c[0] for c in rec.calls] == [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP,
                                         MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP]


def test_pointer_scroll_signed_wheel():
    rec = Recorder()
    b = PointerBackend(send_fn=rec)
    b.execute([("scroll", 3), ("scroll", -2)])
    assert [(c[0], c[3]) for c in rec.calls] == [
        (MOUSEEVENTF_WHEEL, 360), (MOUSEEVENTF_WHEEL, -240)]


def test_pointer_ignores_engage_intents():
    rec = Recorder()
    PointerBackend(send_fn=rec).execute([("engaged",), ("disengaged",)])
    assert rec.calls == []


def test_to_absolute_clamps():
    assert to_absolute(-0.5) == 0
    assert to_absolute(2.0) == 65535


# ------------------------------------------------------------------ #
# camera URL helper (stream-lag carry-forward)
# ------------------------------------------------------------------ #

def test_ip_webcam_url_gets_resolution_query():
    assert decorate_url("http://192.168.0.105:8080/video") == \
        "http://192.168.0.105:8080/video?640x480"


def test_url_with_query_or_other_shape_untouched():
    assert decorate_url("http://h:8080/video?320x240") == "http://h:8080/video?320x240"
    assert decorate_url("http://h/stream.mjpg") == "http://h/stream.mjpg"
    assert decorate_url("http://h:8080/video", res=None) == "http://h:8080/video"


# ------------------------------------------------------------------ #
# G5.1 — relative trackpad mapping + acceleration + clutch
# ------------------------------------------------------------------ #

def rel_sim(fps=30.0):
    sim = Sim(GestureEngine(GestureConfig(mapping_mode="relative")), fps=fps)
    assert sim.feed(INDEX_UP, 35) == [("engaged",)]
    return sim


def test_mapping_mode_defaults_to_absolute():
    assert GestureConfig().mapping_mode == "absolute"


def test_env_toggles_relative_mapping():
    import os
    old = os.environ.get("JARVIS_GESTURE_RELATIVE")
    try:
        os.environ["JARVIS_GESTURE_RELATIVE"] = "1"
        assert GestureConfig.from_env().mapping_mode == "relative"
        os.environ["JARVIS_GESTURE_RELATIVE"] = "0"
        assert GestureConfig.from_env().mapping_mode == "absolute"
    finally:
        if old is None:
            os.environ.pop("JARVIS_GESTURE_RELATIVE", None)
        else:
            os.environ["JARVIS_GESTURE_RELATIVE"] = old


def test_relative_emits_move_delta_not_absolute():
    sim = rel_sim()
    sim.feed(PALM, 5)                      # anchor sync (no emit)
    out = []
    for i in range(1, 8):                  # hand travels rightward
        out += sim.feed(palm_at(0.02 * i), 1)
    deltas = [i for i in out if i[0] == "move_delta"]
    assert deltas, "relative palm must emit move_delta"
    assert all(d[1] > 0 for d in deltas)          # rightward hand -> +dx
    assert [i for i in out if i[0] == "move"] == []   # never absolute in relative mode


def test_accel_curve_dampens_slow_amplifies_fast():
    e = GestureEngine(GestureConfig(mapping_mode="relative"))
    c = e.cfg
    assert e._accel(0.0) == c.accel_slow
    assert e._accel(c.accel_v_lo) == c.accel_slow
    assert e._accel(c.accel_v_hi) == c.accel_fast
    assert e._accel(1e9) == c.accel_fast
    mid = e._accel((c.accel_v_lo + c.accel_v_hi) / 2.0)
    assert c.accel_slow < mid < c.accel_fast          # monotonic ramp
    assert c.accel_slow < 1.0 < c.accel_fast          # slow dampens, fast amplifies


def test_relative_deadzone_ignores_micro_jitter():
    sim = rel_sim()
    sim.feed(PALM, 5)
    out = []
    for i in range(10):                   # sub-deadzone wobble
        out += sim.feed(palm_at(0.0005 * (-1) ** i))
    assert [i for i in out if i[0] == "move_delta"] == []


def test_relative_clutch_freezes_and_reengages_without_jump():
    sim = rel_sim()
    sim.feed(PALM, 5)
    sim.feed(palm_at(0.1), 5)             # establish motion
    # back-of-hand = clutch: reposition the hand far while frozen
    sim.feed(make_hand(facing=False, shift=(0.1, 0.0)), 5)
    out_clutch = sim.feed(make_hand(facing=False, shift=(0.4, 0.0)), 5)
    assert sim.e.clutch is True
    assert [i for i in out_clutch if i[0] == "move_delta"] == []   # frozen
    # re-face the palm at the NEW hand location -> resume, no jump
    out_resume = sim.feed(palm_at(0.4), 8)
    deltas = [i for i in out_resume if i[0] == "move_delta"]
    assert all(abs(d[1]) < 0.1 for d in deltas), "clutch must prevent a re-engage jump"
    assert sim.e.clutch is False


def test_clutch_flag_false_when_not_back_palm():
    sim = rel_sim()
    sim.feed(PALM, 6)
    assert sim.e.clutch is False


def test_relative_disengage_still_works():
    sim = rel_sim()
    out = sim.feed(PALM_BACK, 55)         # sustained back-of-hand = STOP
    assert ("disengaged",) in out
    assert not sim.e.engaged and sim.e.clutch is False


def test_pointer_move_rel_adds_delta_to_cursor():
    rec = Recorder()
    b = PointerBackend(send_fn=rec, cursor_fn=lambda: (0.5, 0.5))
    b.execute([("move_delta", 0.1, -0.2)])
    flags, dx, dy, _ = rec.calls[0]
    assert flags == PointerBackend.MOVE_FLAGS
    assert abs(dx - to_absolute(0.6)) <= 1
    assert abs(dy - to_absolute(0.3)) <= 1


def test_pointer_move_rel_clamps_at_edges():
    rec = Recorder()
    b = PointerBackend(send_fn=rec, cursor_fn=lambda: (0.95, 0.05))
    b.execute([("move_delta", 0.5, -0.5)])
    _, dx, dy, _ = rec.calls[0]
    assert dx == to_absolute(1.0) and dy == to_absolute(0.0)


# ------------------------------------------------------------------ #
# G5.5 precision / fine-target damping
# ------------------------------------------------------------------ #

def test_precision_gain_ramp():
    e = GestureEngine(GestureConfig())
    c = e.cfg
    assert e._precision_gain(0.0) == c.precision_gain
    assert e._precision_gain(c.precision_v_lo) == c.precision_gain
    assert e._precision_gain(c.precision_v_hi) == 1.0
    assert e._precision_gain(1e9) == 1.0
    mid = e._precision_gain((c.precision_v_lo + c.precision_v_hi) / 2.0)
    assert c.precision_gain < mid < 1.0          # monotonic ramp
    assert c.precision_gain < 1.0                 # slow speed is damped


def test_precision_disabled_is_unity():
    e = GestureEngine(GestureConfig(precision=False))
    assert e._precision_gain(0.0) == 1.0
    assert e._precision_gain(1e9) == 1.0


def test_precision_env_toggle():
    import os
    keys = ("JARVIS_GESTURE_PRECISION", "JARVIS_PRECISION_GAIN")
    saved = {k: os.environ.get(k) for k in keys}
    try:
        os.environ["JARVIS_GESTURE_PRECISION"] = "0"
        assert GestureConfig.from_env().precision is False
        os.environ["JARVIS_GESTURE_PRECISION"] = "1"
        os.environ["JARVIS_PRECISION_GAIN"] = "0.2"
        c = GestureConfig.from_env()
        assert c.precision is True and abs(c.precision_gain - 0.2) < 1e-9
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_precision_dampens_slow_relative_move():
    # a slow drift travels LESS far with precision on than off, but still tracks
    def total(precision):
        e = GestureEngine(GestureConfig(mapping_mode="relative", precision=precision))
        sim = Sim(e)
        assert sim.feed(INDEX_UP, 35) == [("engaged",)]
        sim.feed(PALM, 5)                       # anchor sync (no emit)
        out = []
        for i in range(1, 15):                  # steady slow rightward drift
            out += sim.feed(palm_at(0.006 * i), 1)
        return sum(d[1] for d in out if d[0] == "move_delta")
    on, off = total(True), total(False)
    assert off > on > 0, f"precision should dampen slow drift (on={on}, off={off})"


def test_precision_leaves_target_unbiased_absolute():
    # precision only eases the APPROACH — a settled cursor lands on the same
    # target with precision on or off (the easing fixed point is the target).
    def endpos(precision):
        e = GestureEngine(GestureConfig(precision=precision))
        sim = Sim(e)
        assert sim.feed(INDEX_UP, 35) == [("engaged",)]
        sim.feed(PALM, 40)
        out = sim.feed(palm_at(0.2), 40)        # big shift, then settle
        moves = [m for m in out if m[0] == "move"]
        return moves[-1][1] if moves else None
    on, off = endpos(True), endpos(False)
    assert on is not None and off is not None
    assert abs(on - off) < 0.01, f"precision must not bias the target (on={on}, off={off})"


# ------------------------------------------------------------------ #
# WP-3.3 command gestures: palm-stop, swipe, dismiss, summon
# ------------------------------------------------------------------ #

import math

SWIPES = ("swipe_left", "swipe_right", "swipe_up", "swipe_down")


def cmds(out, names=CMD_INTENTS):
    return [i[0] for i in out if i[0] in names]


def stroke(sim, dx=0.0, dy=0.0, frames=6, base=(0.0, 0.0)):
    """A clean open-palm stroke of (dx, dy) over `frames` frames."""
    out = []
    for k in range(1, frames + 1):
        f = k / frames
        out += sim.feed(palm_at(base[0] + dx * f, base[1] + dy * f), 1)
    return out


def test_palm_stop_needs_full_hold():
    sim = Sim()
    out = sim.feed(PALM, 10)                 # 0.30 s: not yet
    assert cmds(out) == [], out
    out = sim.feed(PALM, 3)                  # past 0.35 s
    assert cmds(out) == ["stop"], out
    assert not sim.e.engaged
    assert cmds(sim.feed(PALM, 90)) == []    # fires ONCE for a long hold


def test_palm_stop_fires_when_engaged_too():
    sim = engaged_sim()
    out = sim.feed(PALM, 20)
    assert cmds(out).count("stop") == 1, out


def test_palm_stop_refires_after_hand_drops():
    sim = Sim()
    assert cmds(sim.feed(PALM, 14)) == ["stop"]
    sim.feed(FIST, 6)
    assert cmds(sim.feed(PALM, 14)).count("stop") == 1


def test_moving_palm_does_not_stop():
    sim = Sim()
    out = []
    for _ in range(60):                      # 0.2 frame-widths / s, steady drift
        out += sim.feed(palm_at(0.2 * sim.t), 1)
    assert "stop" not in cmds(out), out


def test_back_of_hand_never_stops():
    assert cmds(Sim().feed(PALM_BACK, 40)) == []


def test_palm_stop_without_thumb_out_is_not_five_fingers():
    lm = make_hand()
    lm[4] = (lm[5][0] + 0.005, lm[5][1], 0.0)    # thumb tucked on the index knuckle
    assert "stop" not in cmds(Sim().feed(lm, 40))


def test_swipes_fire_once_each_direction():
    for name, dx, dy in (("swipe_right", 0.4, 0.0), ("swipe_left", -0.4, 0.0),
                         ("swipe_down", 0.0, 0.4), ("swipe_up", 0.0, -0.4)):
        sim = Sim()
        sim.feed(PALM, 20)
        out = stroke(sim, dx, dy) + sim.feed(palm_at(dx, dy), 20)
        assert cmds(out, SWIPES) == [name], (name, out)


def test_short_or_slow_travel_is_not_a_swipe():
    sim = Sim()
    sim.feed(PALM, 20)
    out = stroke(sim, 0.15, 0.0)                                  # under 0.25
    out += stroke(sim, 0.4, 0.0, frames=40, base=(0.15, 0.0))     # 0.4 but over 1.3 s
    assert cmds(out, SWIPES) == [], out


def test_waving_hand_fires_no_swipe():
    sim = Sim()
    sim.feed(PALM, 20)
    out = []
    for _ in range(120):
        out += sim.feed(palm_at(0.15 * math.sin(2 * math.pi * 3.0 * sim.t)), 1)
    assert cmds(out, SWIPES) == [], out


def test_swipe_refractory_holds_800ms():
    cfg = GestureConfig(swipe_preroll_s=0.0)             # isolate the refractory
    sim = Sim(GestureEngine(cfg))
    sim.feed(PALM, 20)
    out = stroke(sim, 0.4)
    assert cmds(out, SWIPES) == ["swipe_right"], out
    sim.feed(palm_at(0.4), 4)
    out = stroke(sim, -0.4, base=(0.4, 0.0))             # ~0.37 s later: refractory
    assert cmds(out, SWIPES) == [], out
    sim.feed(palm_at(0.0), 60)
    out = stroke(sim, 0.4)                               # long after
    assert cmds(out, SWIPES) == ["swipe_right"], out


def test_thresholds_overridable():
    sim = Sim(GestureEngine(GestureConfig(swipe_dist=0.1)))
    sim.feed(PALM, 20)
    out = stroke(sim, 0.15)
    assert cmds(out, SWIPES) == ["swipe_right"], out
    sim = Sim(GestureEngine(GestureConfig(palm_stop_hold_s=1.0)))
    assert "stop" not in cmds(sim.feed(PALM, 20))
    assert "stop" in cmds(sim.feed(PALM, 20))


def test_swipe_not_while_engaged():
    sim = engaged_sim()
    sim.feed(PALM, 20)
    out = stroke(sim, 0.4)
    assert cmds(out, SWIPES) == [], out


def test_dismiss_and_summon_fire_once():
    sim = Sim()
    out = sim.feed(PALM, 10)
    out += sim.feed(FIST, 12)
    assert cmds(out, ("dismiss", "summon")) == ["dismiss"], out
    out = sim.feed(PALM, 12)
    assert cmds(out, ("dismiss", "summon")) == ["summon"], out
    assert cmds(sim.feed(PALM, 30) + sim.feed(FIST, 1), ("summon",)) == []


def test_fist_without_prior_palm_is_not_dismiss():
    sim = Sim()
    out = sim.feed(FIST, 30)
    assert cmds(out, ("dismiss", "summon")) == [], out


def test_nothing_fires_during_a_drag():
    sim = engaged_sim()
    sim.feed(PALM, 5)
    out = sim.feed(FIST, 6)
    assert ("drag_start",) in out and sim.e._dragging
    for k in range(1, 10):
        out += sim.feed(make_hand(ext=(), shift=(0.05 * k, 0.0)), 1)
    out += sim.feed(make_hand(ext=(), shift=(0.45, 0.0)), 40)
    assert cmds(out) == [], out


def test_pinch_hold_blocks_commands():
    sim = Sim()
    sim.feed(PALM, 20)
    out = sim.feed(make_hand(pinch=("left", 0.1)), 30)   # all fingers out but pinching
    assert cmds(out) == [], out


def test_command_config_defaults_and_calibration_roundtrip():
    import os
    import tempfile
    from modules import gesture_calibration as gc
    d = GestureConfig()
    assert (d.palm_stop_hold_s, d.palm_stop_max_speed) == (0.35, 0.05)
    assert (d.swipe_dist, d.swipe_window_s, d.swipe_refractory_s) == (0.25, 0.3, 0.8)
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "cal.json")
        old = os.environ.get("JARVIS_GESTURE_CALIBRATION")
        os.environ["JARVIS_GESTURE_CALIBRATION"] = p
        try:
            assert GestureConfig.from_env().swipe_dist == 0.25        # absent -> default
            assert gc.save({"swipe_dist": 0.4, "sensitivity": 2.0})
            c = GestureConfig.from_env()
            assert c.swipe_dist == 0.4 and c.sensitivity == 2.0
        finally:
            if old is None:
                os.environ.pop("JARVIS_GESTURE_CALIBRATION", None)
            else:
                os.environ["JARVIS_GESTURE_CALIBRATION"] = old


# ------------------------------------------------------------------ #
# WP-3.3 daemon level: owner gate, SAFETY stop, 30 Hz cursor, hud target
# ------------------------------------------------------------------ #

class _FakePointer:
    def __init__(self):
        self.executed = []
        self.released = 0

    def execute(self, intents):
        self.executed.append(list(intents))

    def release_all(self):
        self.released += 1


class _FakeStranger:
    confirmed = False


class _Settings:
    def __init__(self, target):
        self.jarvis_gesture_target = target


def _daemon():
    import modules.config as cfgmod
    import gesture_daemon as gd
    events = []
    d = gd.GestureDaemon(emit=events.append)
    d._target_cache = (-1e9, "os")
    return d, events, cfgmod, gd


def _with_target(cfgmod, target, fn):
    real = cfgmod.get_settings
    cfgmod.get_settings = lambda: _Settings(target)
    try:
        return fn()
    finally:
        cfgmod.get_settings = real


def test_daemon_stop_is_safety_priority_and_owner_gated():
    d, events, cfgmod, gd = _daemon()
    eng = GestureEngine()
    ptr_ = _FakePointer()

    def run():
        out, denied = d._handle_intents(eng, ptr_, _FakeStranger(), None, PALM,
                                        [("stop",)], True, "Right", 0.0)
        assert out == [("stop",)] and not denied
        out, denied = d._handle_intents(eng, ptr_, _FakeStranger(), None, PALM,
                                        [("stop",), ("swipe_left",)], False, "Right", 1.0)
        assert out == [] and denied
    _with_target(cfgmod, "os", run)
    intent_evs = [e for e in events if e["ev"] == gd.EV_GESTURE_INTENT]
    assert len(intent_evs) == 1, events          # the non-owner hand published nothing
    assert intent_evs[0]["p"]["intent"] == "stop" and intent_evs[0]["pri"] == 0


def test_daemon_command_intents_published_in_os_target_pointer_unchanged():
    d, events, cfgmod, gd = _daemon()
    ptr_ = _FakePointer()
    _with_target(cfgmod, "os", lambda: d._handle_intents(
        GestureEngine(), ptr_, _FakeStranger(), None, PALM,
        [("click",), ("swipe_right",)], True, "Right", 0.0))
    names = [e["p"]["intent"] for e in events if e["ev"] == gd.EV_GESTURE_INTENT]
    assert names == ["swipe_right"], names       # pointer intents are not published in os mode
    assert ptr_.executed == [[("click",), ("swipe_right",)]]


def test_daemon_hud_target_skips_pointer_but_publishes():
    d, events, cfgmod, gd = _daemon()
    ptr_ = _FakePointer()
    _with_target(cfgmod, "hud", lambda: d._handle_intents(
        GestureEngine(), ptr_, _FakeStranger(), None, PALM,
        [("click",), ("scroll", 3), ("swipe_up",)], True, "Right", 0.0))
    assert ptr_.executed == [], "PointerBackend.execute must be skipped for target=hud"
    got = [(e["p"]["intent"], e["p"]["target"]) for e in events
           if e["ev"] == gd.EV_GESTURE_INTENT]
    assert got == [("click", "hud"), ("scroll", "hud"), ("swipe_up", "hud")], got


def test_daemon_foreground_hud_window_selects_hud():
    d, events, cfgmod, gd = _daemon()
    from types import SimpleNamespace
    from modules import screen_context
    snap = SimpleNamespace(payload=SimpleNamespace(title="J.A.R.V.I.S", excluded=False))
    real = screen_context.current_context
    screen_context.current_context = lambda probe=False: snap
    try:
        assert _with_target(cfgmod, "os", lambda: d._target(5.0)) == "hud"
    finally:
        screen_context.current_context = real
    d._target_cache = (-1e9, "os")
    assert _with_target(cfgmod, "os", lambda: d._target(9.0)) == "os"


def test_daemon_cursor_coalesced_to_30hz_and_only_when_engaged_or_practice():
    d, events, cfgmod, gd = _daemon()
    eng = GestureEngine()
    Sim(eng).feed(PALM, 1)
    for i in range(240):                          # 2 s of frames at 120 Hz, not engaged
        d._publish_cursor(eng, "Right", i / 120.0)
    assert not [e for e in events if e["ev"] == gd.EV_GESTURE_CURSOR]
    d.practice_mode = True
    for i in range(240):
        d._publish_cursor(eng, "Right", i / 120.0)
    cur = [e for e in events if e["ev"] == gd.EV_GESTURE_CURSOR]
    assert 45 <= len(cur) <= 61, len(cur)         # <= 30 Hz over 2 s
    p = cur[0]["p"]
    assert 0.0 <= p["x"] <= 1.0 and 0.0 <= p["y"] <= 1.0 and "pinch" in p


def test_dispatch_publishes_on_bus_and_is_silent_without_one():
    import gesture_daemon as gd
    from modules import event_bus
    from modules.contracts import Ev, Priority
    seen = []

    class FakeBus:
        def publish_threadsafe(self, evt):
            seen.append(evt)

    prev = getattr(event_bus, "_BUS", None)
    event_bus.set_bus(None)
    gd.dispatch_perception_event({"ev": gd.EV_GESTURE_INTENT,
                                  "p": {"intent": "stop", "target": "os"}, "pri": 0})
    event_bus.set_bus(FakeBus())
    try:
        gd.dispatch_perception_event({"ev": gd.EV_GESTURE_INTENT,
                                      "p": {"intent": "stop", "target": "os"}, "pri": 0})
        gd.dispatch_perception_event({"ev": gd.EV_GESTURE_CURSOR,
                                      "p": {"x": 0.5, "y": 0.5, "pinch": 0.2, "engaged": True}})
    finally:
        event_bus.set_bus(prev)
    assert [e.type for e in seen] == [Ev.GESTURE_INTENT, Ev.GESTURE_CURSOR]
    assert seen[0].priority == Priority.SAFETY and seen[0].payload["intent"] == "stop"


def test_daemon_stop_only_while_speaking():
    """Desk 2026-11-16: an open palm drifting past his face fired STOP while
    JARVIS was silent. The palm is a stop only while he is talking."""
    d, events, cfgmod, gd = _daemon()
    d.speaking_probe = lambda: False
    _with_target(cfgmod, "os", lambda: d._handle_intents(
        GestureEngine(), _FakePointer(), _FakeStranger(), None, PALM,
        [("stop",)], True, "Right", 0.0))
    assert not [e for e in events if e["ev"] == gd.EV_GESTURE_INTENT], events
    d.speaking_probe = lambda: True
    _with_target(cfgmod, "os", lambda: d._handle_intents(
        GestureEngine(), _FakePointer(), _FakeStranger(), None, PALM,
        [("stop",)], True, "Right", 1.0))
    assert [e["p"]["intent"] for e in events if e["ev"] == gd.EV_GESTURE_INTENT] == ["stop"]
    d.speaking_probe = lambda: 1 / 0         # a broken probe fails OPEN for a safety gesture
    assert d._is_speaking() is True


def test_daemon_login_gate_and_manual_override():
    d, _events, _c, _gd = _daemon()
    assert d._desk_awake() is True            # no probe wired = no gate (harness default)
    awake = {"v": False}
    d.awake_probe = lambda: awake["v"]
    assert d._desk_awake() is False           # STAGE 0: hands are inert
    awake["v"] = True
    assert d._desk_awake() is True            # logged in
    awake["v"] = False
    d.set_gestures_enabled(True)              # "gestures on" by voice
    assert d._desk_awake() is True
    d.set_gestures_enabled(False)
    assert d._desk_awake() is False
    d.awake_probe = lambda: 1 / 0             # broken probe must not brick control
    assert d._desk_awake() is True


class _CursorEngine:
    engaged = True
    pose = "palm"
    pinch_amount = 0.0
    hand_xy = (0.5, 0.5)

    class _L:
        down = False
    _left = _L()


def _cursors(events, gd):
    return [e["p"] for e in events if e["ev"] == gd.EV_GESTURE_CURSOR]


def test_cursor_passes_engine_point_and_holds_through_dropout():
    # 2026-12-22 (WP-4.8 step 7): the engine's hand_xy is One-Euro filtered and
    # deadzoned now, so the daemon passes it through. Its own EMA (alpha 0.35)
    # used to filter the reticle a second time -- lag without less jitter.
    d, events, _c, gd = _daemon()
    eng = _CursorEngine()
    d._publish_cursor(eng, "Right", 0.00)
    eng.hand_xy = (1.0, 0.5)
    d._publish_cursor(eng, "Right", 0.05)
    xs = [c["x"] for c in _cursors(events, gd)]
    assert xs[0] == 0.5 and xs[1] == 1.0, xs     # no second filter in the daemon
    eng.hand_xy = None                          # detector drops the hand
    d._publish_cursor(eng, "Right", 0.15)       # 100 ms: inside the grace -> held
    d._publish_cursor(eng, "Right", 0.25)       # 200 ms: still held
    held = _cursors(events, gd)
    assert len(held) == 4 and held[2] == held[1] == held[3], held
    d._publish_cursor(eng, "Right", 0.50)       # 450 ms since last sight: released
    assert len(_cursors(events, gd)) == 4
    eng.hand_xy = (0.1, 0.1)                    # back after a long gap: appears in place
    d._publish_cursor(eng, "Right", 1.0)
    assert _cursors(events, gd)[-1]["x"] == 0.1


def test_cursor_pinch_is_the_engines():
    # 2026-12-22 (WP-4.8 step 7): one pinch decision. The engine's _left tracker
    # already has hysteresis + a 2-frame debounce; the daemon's own 2-frame wait
    # on top of it only delayed the ring, so the payload now mirrors _left.down.
    d, events, _c, gd = _daemon()
    eng = _CursorEngine()
    t = 0.0
    d._publish_cursor(eng, "Right", t)
    eng._left = type("L", (), {"down": True})()
    t += 0.04
    d._publish_cursor(eng, "Right", t)
    assert _cursors(events, gd)[-1]["pose"] == "pinch"
    eng._left = type("L", (), {"down": False})()
    t += 0.04
    d._publish_cursor(eng, "Right", t)
    assert _cursors(events, gd)[-1]["pose"] != "pinch"


if __name__ == "__main__":  # plain-python runner, same no-pytest pattern as the other harnesses
    import sys
    import traceback

    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception:
            failed += 1
            print(f"FAIL  {name}")
            traceback.print_exc()
    print(f"\n{len(tests) - failed}/{len(tests)} passed.")
    sys.exit(1 if failed else 0)
