"""
gesture_engine.py — Phase G3 gesture state machine (HAND_GESTURE_CONTROL_PLAN.md §2, §3)
=========================================================================================

Pure logic: 21 hand landmarks per frame -> stream of intent tuples. NO I/O, no
mediapipe import, no ctypes — fully unit-testable with synthetic landmark
sequences (test_gesture_engine.py), same no-hardware harness discipline as
Phases 1–4.

Vocabulary (G3 natural-grab rework + G5.1 ergonomics — vocab DECIDED with Kaustav
2026-07-19, RELIABILITY_HARDENING.md §10.7):

    index finger up, 1 s      START control (from idle; other poses ignored)
    open palm (facing camera) MOVE cursor — palm-knuckle centroid, not the
                              fingertip, so a pinch or grab doesn't jerk the
                              cursor off target while the fingers close.
                              G5.1: two mapping modes (GestureConfig.mapping_mode):
                              "absolute" (position->screen band, the G3 default)
                              or "relative" (trackpad: palm DELTA drives the cursor
                              with an acceleration curve — precise when slow, flicks
                              when fast; kills "gorilla arm"). Gate the flip with
                              env JARVIS_GESTURE_RELATIVE=1 until the live gate.
    thumb+index QUICK tap     LEFT CLICK (fires on release; a quick pinch)
    second tap inside 1 s     DOUBLE CLICK (only if the hand stayed put)
    thumb+index HOLD >0.5 s   RIGHT CLICK — pinch-and-hold "dwell", fires on
                              release. Replaces the finicky thumb+middle right-
                              click (RETIRED in G5.1).
    closed fist               GRAB: mouse down while closed, move to drag,
                              open the hand to drop (click and grab are
                              separate gestures on purpose)
    index+middle              SCROLL like a joystick: where the pose lands is
                              neutral, and holding the hand above (below) it
                              keeps scrolling up (down), faster the further away
    back of open hand         CLUTCH (brief) — freeze the cursor and reposition
                              the hand with no jump on re-engage ("lift the mouse").
                              Held 1.5 s it becomes STOP control (disengage).

Input : landmarks = sequence of 21 (x, y, z) in normalised image coords
        (mediapipe order: 0 wrist, 4 thumb tip, 8 index tip, 12 middle tip, …),
        t = monotonic seconds, handedness = "Right" | "Left".
Output: list of intent tuples per frame:

    ("engaged",)            index-up hold turned control ON
    ("disengaged",)         back-of-hand hold turned control OFF (or tracking lost)
    ("move", nx, ny)        ABSOLUTE cursor target, normalised 0..1 (margin-mapped,
                            One-Euro-filtered, deadzoned) — absolute mode
    ("move_delta", dx, dy)  RELATIVE cursor move, signed screen-fraction deltas
                            (accel-scaled, One-Euro-smoothed, deadzoned) — relative
                            mode. The pointer adds these to the live cursor position.
    ("click",)              quick left pinch tap (on release)
    ("double_click",)       two quick left taps inside the double window, same spot
    ("right_click",)        left pinch held past the dwell threshold (on release)
    ("drag_start",)         fist closed -> mouse down
    ("drag_end",)           fist opened -> mouse up
    ("scroll", ticks)       signed wheel ticks (positive = scroll up)

WP-3.3 command gestures (same owner gate as everything above: the daemon drops
every intent from an unverified hand):

    ("stop",)               open palm facing the camera, held still palm_stop_hold_s
                            (wrist speed < palm_stop_max_speed), engaged or not
    ("swipe_left",) / ("swipe_right",) / ("swipe_up",) / ("swipe_down",)
                            open-palm wrist travel >= swipe_dist within
                            swipe_window_s; swipe_refractory_s apart. IDLE only.
    ("dismiss",)            open palm closes to a fist. IDLE only (engaged, a fist is a grab)
    ("summon",)             fist opens to a palm. IDLE only

The pointer backend (modules/gesture_pointer.py) is a dumb executor of these.

Live-readable state for the daemon/HUD (updated every frame, read-only):
    .engaged         bool
    .pose            committed pose: "palm" | "back_palm" | "fist" |
                     "index_only" | "two_finger" | "other" | "none"
    .clutch          bool — back-of-hand freeze active (reposition without moving)
    .start_progress  0..1 while the index-up start hold is arming
    .stop_progress   0..1 while the back-of-hand stop hold is arming
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

# MediaPipe hand landmark indices used by the engine.
WRIST = 0
THUMB_TIP = 4
INDEX_MCP, INDEX_PIP, INDEX_TIP = 5, 6, 8
MIDDLE_MCP, MIDDLE_PIP, MIDDLE_TIP = 9, 10, 12
RING_MCP, RING_PIP, RING_TIP = 13, 14, 16
PINKY_MCP, PINKY_PIP, PINKY_TIP = 17, 18, 20

# WP-4.8 step 7 (2026-12-22): the cursor box may not shrink below 35% of the
# frame (sensitivity 3.0 left 23% = 4.3x landmark noise), and the HUD reticle
# freezes once a pinch is half closed. RETICLE_RESET_S: a gap longer than this
# restarts the reticle filter, so a returning hand appears where it is.
MAX_SENSITIVITY = 2.0
RETICLE_FREEZE_PINCH = 0.5
RETICLE_RESET_S = 0.5
# A curled finger must clear its PIP by this x hand_size to count as extended
# (see GestureEngine._extension).
EXT_MARGIN = 0.1
_FINGERS = (("index", INDEX_PIP, INDEX_TIP), ("middle", MIDDLE_PIP, MIDDLE_TIP),
            ("ring", RING_PIP, RING_TIP), ("pinky", PINKY_PIP, PINKY_TIP))


def _dist(a, b) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


class OneEuroFilter:
    """One-Euro filter (Casiez et al.) — industry standard for cursor jitter.

    Low speed -> heavy smoothing (steady hand = steady cursor); high speed ->
    light smoothing (no perceptible lag on fast moves).
    """

    def __init__(self, min_cutoff: float = 1.2, beta: float = 0.015,
                 d_cutoff: float = 1.0):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.reset()

    def reset(self) -> None:
        self._t = None
        self._x = None
        self._dx = 0.0

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        # Review batch 7: `cutoff` reaches zero on a value a person would
        # reasonably type. `min_cutoff` is live-tunable through
        # JARVIS_GESTURE_SMOOTH (parsed as a bare float, no range check), and
        # "no smoothing" reads as 0 — but cutoff is `min_cutoff + beta*|dx|`,
        # and `_dx` is 0.0 on the first frame after every reset, so
        # JARVIS_GESTURE_SMOOTH=0 divided by zero the moment the hand first
        # moved. Floored rather than validated at parse time, because this is
        # the one line where the division actually happens.
        tau = 1.0 / (2.0 * math.pi * max(cutoff, 1e-6))
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x: float, t: float) -> float:
        if self._t is None:
            self._t, self._x = t, x
            return x
        dt = max(t - self._t, 1e-6)
        self._t = t
        dx = (x - self._x) / dt
        a_d = self._alpha(self.d_cutoff, dt)
        self._dx = a_d * dx + (1 - a_d) * self._dx
        cutoff = self.min_cutoff + self.beta * abs(self._dx)
        a = self._alpha(cutoff, dt)
        self._x = a * x + (1 - a) * self._x
        return self._x


@dataclass
class GestureConfig:
    # camera->screen mapping: only the middle of the frame maps to the full
    # screen so the hand never has to reach the frame edge (G1-proven).
    margin: float = 0.15
    # cursor sensitivity: how much of the frame maps to the full screen.
    # 1.0 = original (middle 70% of the frame). Higher = a smaller central
    # band spans the screen = LESS hand travel for the same cursor distance.
    # Env JARVIS_GESTURE_SENSITIVITY + live +/- keys in gesture_spike.py.
    # Supersedes `margin`.
    sensitivity: float = 1.5
    # One-Euro cursor smoothing (normalised units). Lower min_cutoff = smoother
    # when the hand is still; beta keeps fast moves lag-free.
    min_cutoff: float = 1.0
    beta: float = 0.015
    d_cutoff: float = 1.0
    # no move emitted below this normalised displacement (steady-hand hold).
    deadzone: float = 0.004
    # pinch hysteresis, distances normalised by hand size (wrist->middle MCP):
    # DOWN below pinch_down, UP above pinch_up — the gap kills chatter.
    # G6.2: pinch_down is ALSO the pinch/fist boundary (see _classify). It was
    # 0.40, which overlapped a fist whose thumb rests NEAR (not on) the index:
    # such grabs registered as a long pinch -> spurious RIGHT CLICK, and slow
    # taps crossed the dwell -> right click instead of left. Lowered to 0.30 so a
    # click needs a genuine thumb-index TOUCH and a closed hand (thumb merely
    # near the index) reads as a grab. Live-tunable (env/calibration).
    pinch_down: float = 0.30
    pinch_up: float = 0.60
    # a pinch or pose flip must persist this many consecutive frames.
    debounce_frames: int = 2
    # second pinch tap inside this window = double-click…
    double_window_s: float = 1.0
    # …but only if the cursor moved less than this since the first tap
    # (clicking two different buttons quickly must stay two single clicks).
    double_max_move: float = 0.05
    # index finger up, held this long, turns control ON (from idle).
    start_hold_s: float = 1.0
    # back of the open hand shown this long turns control OFF.
    stop_hold_s: float = 1.5
    # palm must face the camera to drive the cursor; the flipped hand is the
    # stop sign. When False (facing detection broken on this camera), moving
    # works in both orientations and index-up 1 s TOGGLES control instead.
    require_palm_facing: bool = True
    # sign of the wrist->indexMCP x wrist->pinkyMCP cross product that means
    # "palm faces camera" for a RIGHT hand in the (possibly mirrored) frame.
    # Calibratable because frame mirroring flips it.
    palm_sign: int = 1
    # scroll: a joystick around the height where the two-finger pose landed. Up to
    # scroll_deadzone away (frame heights) nothing scrolls; past it the wheel turns
    # at scroll_rate ticks/s per frame height, at most scroll_max_rate. Run 004205:
    # scroll used to follow finger travel, so it stopped when the hand ran out of
    # frame. A pose that comes back within scroll_neutral_s keeps its neutral.
    scroll_rate: float = 100.0
    scroll_deadzone: float = 0.03
    scroll_max_rate: float = 15.0
    scroll_neutral_s: float = 0.5
    # tracking loss: release a drag quickly (dropped frames must not leave the
    # mouse button stuck down), disengage after a longer gap.
    lost_drag_grace_s: float = 0.2
    lost_disengage_s: float = 2.0
    # a dropout shorter than this keeps the committed pose, the start/stop hold
    # timers and the command history (WP-4.8 step 7, 2026-12-22: one missed
    # frame -- a hand crossing his face -- restarted the 1 s index hold).
    lost_grace_s: float = 0.25
    # ---- G5.1 relative-trackpad mapping + acceleration + dwell -------------- #
    # "absolute" = G3 position->screen band (default until the live gate);
    # "relative" = trackpad: palm DELTA drives the cursor with an accel curve.
    mapping_mode: str = "absolute"
    # relative: screen-fraction moved per unit of (One-Euro-smoothed) palm-delta,
    # before the acceleration multiplier. Higher = faster cursor.
    base_gain: float = 1.4
    # acceleration curve A(V) over palm speed V (normalised frame-units / second):
    # below accel_v_lo -> accel_slow (dampen: precision for tiny targets);
    # above accel_v_hi -> accel_fast (amplify: flick across the screen);
    # linear in between.
    accel_slow: float = 0.6
    accel_fast: float = 2.2
    accel_v_lo: float = 0.15
    accel_v_hi: float = 1.5
    # left pinch held at least this long -> RIGHT CLICK on release ("dwell").
    # A shorter pinch is a normal left click. Replaces thumb+middle right-click.
    # G6.2: was 0.5 s — too short, so a deliberate tap (slowed further by the
    # pinch hysteresis + 2-frame debounce on both ends) routinely crossed it and
    # every click became a right click. Live data (Kaustav, 2026-07-19): real taps
    # held 0.2-1.4 s, intentional holds 2.9-4.5 s — a clean gap. 1.5 s makes any
    # tap a left click and only a purposeful hold a right click.
    # LIVE-GATED 2026-07-25 (48 events, phone cam @ sensitivity 3.0): left clicks
    # measured 0.23-1.27 s, right clicks 1.54-11.14 s — 1.5 s lands inside the
    # 1.27/1.54 gap with zero misclassifications. DO NOT LOWER: an intermediate
    # 0.75 s (a stale calibration JSON was shadowing this default with it) turned
    # 16 of those 33 left clicks into right clicks, reproducing the G6.2 bug.
    dwell_right_click_s: float = 1.5
    # Run 170819: 13 right clicks, held up to 13.87 s. A pinch stays down until the
    # gap passes pinch_up, so a hand that relaxed halfway open was still "holding".
    # A hold is a right click only if the tips stayed together: further apart than
    # dwell_max_gap, curled into a fist or out of sight, for longer than
    # dwell_loosen_s (opening the hand takes less), cancels it. So does a median gap
    # above it. Run 222558: 0.40 let a parked hand (0.32) right-click the taskbar.
    dwell_max_gap: float = 0.25
    dwell_loosen_s: float = 0.3
    # At the edge of the screen the hand is at the end of its reach and the tips stay
    # further apart. Runs 122215 and 010607: the holds he meant there had a median of
    # 0.20 to 0.29, and the parked hands of run 222558 one of 0.31 and more. So with the
    # cursor in the outer dwell_edge_margin (the taskbar is 0.044 high) the limit is
    # dwell_edge_gap. Everywhere else it stays dwell_max_gap.
    dwell_edge_gap: float = 0.30
    dwell_edge_margin: float = 0.045
    # Run 222558: 13 pinches stayed down for up to 25 s, because his relaxed hand
    # rests with the tips 0.3 to 0.5 apart and never passes pinch_up. A pinch also
    # ends once the gap is this much wider than at its closest. The next one must
    # then close to dwell_max_gap, so a hand resting near pinch_down does not click.
    tap_reopen: float = 0.20
    # G6.2: after a pinch release, suppress GRAB (fist) for this long so a
    # curled-hand click doesn't bleed straight into a drag as the hand reopens
    # through the fist-shaped zone. A real grab a beat later still engages.
    grab_after_pinch_s: float = 0.25
    # G6.4: the MIRROR of the above. A hand closing into a fist has to transit
    # the pinch zone — thumb and index pass close together on the way in — so the
    # pinch lands BEFORE the fist pose commits. If the fist shows up within this
    # long of the pinch landing, that pinch was transit, not intent: reclassify it
    # as the start of a grab rather than letting it mature into a right-click.
    # Only an IN-PROGRESS pinch is ever reclassified, so a completed tap is safe.
    grab_transit_s: float = 0.4
    # Run 004205: a fist-shaped hand is a GRAB only once the thumb-index gap has
    # settled (moved less than grab_settle_move hand sizes for this long). A tap
    # with the other fingers curled passes through the same shape, but keeps moving.
    # The near value applies while the thumb is within pinch_up of the index.
    grab_settle_s: float = 0.1
    grab_settle_near_s: float = 0.2
    grab_settle_move: float = 0.08
    # ...and with the other fingers curled, a tap whose tips come this close and
    # open again is a click, though they never met inside pinch_down.
    curled_tap_down: float = 0.40
    # ---- G5.5 precision: fine-target damping when the hand is nearly still --- #
    # A SECOND-STAGE gain applied to BOTH mapping modes (absolute has no accel
    # curve, so this is its only precision lever). Below precision_v_lo palm
    # speed the cursor is clamped to precision_gain — steady enough to hit a ×
    # button or set a text caret; above precision_v_hi no damping (normal
    # targeting); linear between. Speed is the palm-centroid velocity in
    # normalised frame-units/second, the same units the accel curve uses.
    precision: bool = True
    precision_gain: float = 0.35
    precision_v_lo: float = 0.08
    precision_v_hi: float = 0.6
    # ---- WP-3.3 command gestures (calibration-file keys, defaults when absent) -- #
    # palm-stop: open palm facing the camera, held this long, wrist slower than
    # palm_stop_max_speed (frame-widths / second, measured over the hold window).
    palm_stop_hold_s: float = 0.35
    palm_stop_max_speed: float = 0.05
    # thumb tip must be this far from the index knuckle (hand sizes): five fingers out.
    palm_thumb_ext: float = 0.5
    # swipe: wrist travel (frame fractions) inside swipe_window_s, then a refractory.
    swipe_dist: float = 0.25
    swipe_window_s: float = 0.3
    swipe_refractory_s: float = 0.8
    # the palm must have been open this long BEFORE the swipe window (a hand being
    # raised into view is not a swipe); a direction reversal of at least wave_amp
    # inside wave_window_s marks a waving hand (no swipe).
    swipe_preroll_s: float = 0.15
    wave_amp: float = 0.04
    wave_window_s: float = 0.8
    # summon needs the fist held this long (transit through a fist shape is not one).
    fist_min_s: float = 0.15
    # dismiss: the palm must have been seen this recently when the fist commits.
    close_from_palm_s: float = 0.6

    @staticmethod
    def from_env() -> "GestureConfig":
        """Resolve config: dataclass defaults < calibration JSON < JARVIS_* env.

        The calibration JSON (modules.gesture_calibration) persists live-tuned
        knobs across restarts; a JARVIS_* env var is a hard per-session override
        applied ONLY when set, so an unset env never clobbers a persisted value.
        Standalone scripts (gesture_spike.py, enroll) + the daemon share this.
        """
        import os

        from modules import gesture_calibration

        cfg = GestureConfig()
        gesture_calibration.apply_to(cfg, gesture_calibration.load())

        pf = os.getenv("JARVIS_PALM_FACING")
        if pf is not None:
            cfg.require_palm_facing = pf == "1"
        ps = os.getenv("JARVIS_PALM_SIGN")
        if ps is not None:
            try:
                cfg.palm_sign = int(ps)
            except (TypeError, ValueError):
                pass
        for env_name, attr in (("JARVIS_GESTURE_SENSITIVITY", "sensitivity"),
                               ("JARVIS_GESTURE_SMOOTH", "min_cutoff"),
                               ("JARVIS_GESTURE_GAIN", "base_gain"),
                               # G6.2 click/grab live-tuning
                               ("JARVIS_PINCH_DOWN", "pinch_down"),
                               ("JARVIS_PINCH_UP", "pinch_up"),
                               ("JARVIS_DWELL_RIGHT_CLICK_S", "dwell_right_click_s"),
                               ("JARVIS_DWELL_MAX_GAP", "dwell_max_gap"),
                               ("JARVIS_DWELL_EDGE_GAP", "dwell_edge_gap"),
                               ("JARVIS_TAP_REOPEN", "tap_reopen"),
                               ("JARVIS_GRAB_AFTER_PINCH_S", "grab_after_pinch_s"),
                               ("JARVIS_GRAB_TRANSIT_S", "grab_transit_s"),
                               ("JARVIS_CURLED_TAP_DOWN", "curled_tap_down"),
                               ("JARVIS_SCROLL_RATE", "scroll_rate"),
                               ("JARVIS_SCROLL_DEADZONE", "scroll_deadzone")):
            v = os.getenv(env_name)
            if v is not None:
                try:
                    setattr(cfg, attr, float(v))
                except (TypeError, ValueError):
                    pass
        rel = os.getenv("JARVIS_GESTURE_RELATIVE")
        if rel is not None:
            cfg.mapping_mode = "relative" if rel == "1" else "absolute"
        pr = os.getenv("JARVIS_GESTURE_PRECISION")
        if pr is not None:
            cfg.precision = pr == "1"
        pg = os.getenv("JARVIS_PRECISION_GAIN")
        if pg is not None:
            try:
                cfg.precision_gain = float(pg)
            except (TypeError, ValueError):
                pass
        return cfg


class _PinchTracker:
    """Debounced hysteresis for one thumb–fingertip pair."""

    def __init__(self, cfg: GestureConfig):
        self._cfg = cfg
        self.down = False
        self.down_t = 0.0
        self._flip_count = 0
        self._low = 0.0            # the closest the tips came in this pinch
        self.half_open = False     # the last pinch ended without passing pinch_up

    def reset(self) -> None:
        self.down = False
        self._flip_count = 0
        self.half_open = False

    def update(self, d: float, t: float, reopens: bool = True) -> str | None:
        """Feed one normalised distance; returns "down"/"up" on transition.

        `reopens`: a gap that is tap_reopen wider than the closest one ends the
        pinch too. False while the hand may be closing into a fist."""
        cfg = self._cfg
        if d > cfg.pinch_up:
            self.half_open = False
        if self.down:
            self._low = min(self._low, d)
            want = d <= cfg.pinch_up and not (reopens and d - self._low >= cfg.tap_reopen)
        else:
            want = d < (min(cfg.pinch_down, cfg.dwell_max_gap) if self.half_open
                        else cfg.pinch_down)
        if want == self.down:
            self._flip_count = 0
            return None
        self._flip_count += 1
        if self._flip_count < self._cfg.debounce_frames:
            return None
        self._flip_count = 0
        self.down = want
        if want:
            self.down_t = t
            self._low = d
            return "down"
        self.half_open = d <= cfg.pinch_up
        return "up"


class _PoseTracker:
    """Debounced pose classifier commit — a pose flip must persist N frames."""

    def __init__(self, cfg: GestureConfig):
        self._cfg = cfg
        self.pose = "none"
        self._candidate = "none"
        self._count = 0

    def reset(self) -> None:
        self.pose = "none"
        self._candidate = "none"
        self._count = 0

    def update(self, raw: str) -> str:
        if raw == self.pose:
            self._candidate, self._count = raw, 0
            return self.pose
        if raw != self._candidate:
            self._candidate, self._count = raw, 1
        else:
            self._count += 1
        if self._count >= self._cfg.debounce_frames:
            self.pose = raw
            self._count = 0
        return self.pose


class GestureEngine:
    """Landmarks in, intents out. Owns no camera, no cursor, no threads."""

    def __init__(self, config: GestureConfig | None = None):
        self.cfg = config or GestureConfig()
        self.engaged = False
        self.pose = "none"
        self.clutch = False                   # back-of-hand freeze (G5.1)
        self.start_progress = 0.0
        self.stop_progress = 0.0
        self._fx = OneEuroFilter(self.cfg.min_cutoff, self.cfg.beta, self.cfg.d_cutoff)
        self._fy = OneEuroFilter(self.cfg.min_cutoff, self.cfg.beta, self.cfg.d_cutoff)
        self._left = _PinchTracker(self.cfg)   # thumb+index (click + dwell right-click)
        self._pose_tracker = _PoseTracker(self.cfg)
        self._start_t: float | None = None   # index-up hold start
        self._stop_t: float | None = None    # back-of-hand hold start
        self._dragging = False
        self._pinch_down_t: float | None = None      # left-pinch land time (dwell timer)
        self._pinch_up_t: float | None = None        # G6.2: last pinch release (grab cooldown)
        self._last_click_t = -1e9
        self.last_pinch_held_s = 0.0    # G6.2 diagnostic: hold length of the last pinch
        self.last_pinch_gap = 0.0       # ...its smallest thumb-index gap (hand sizes)
        self.last_pinch_typical = 0.0   # ...the median one
        self.last_pinch_release = 0.0   # ...and the one that ended it
        self._hold_gaps: list[float] = []            # the pinch now down, frame by frame
        self._hold_ok_t = 0.0                        # when its tips were last seen together
        self._parked = False                         # it relaxed: no right click any more
        self._last_click_pos: tuple[float, float] | None = None
        self._last_emit: tuple[float, float] | None = None   # absolute mode last target
        self._rel_prev: tuple[float, float] | None = None    # relative: prev smoothed centroid
        self._rel_prev_t: float | None = None
        self._scroll_y0: float | None = None         # neutral height of the scroll joystick
        self._scroll_t: float | None = None
        self._scroll_acc = 0.0
        self._fist_ref: float | None = None          # thumb-index gap the settle timer runs on
        self._fist_ref_t = 0.0
        self._closing = False                        # the pinch now down may be a closing fist
        self._near_armed = False                     # curled near-tap: seen open since the last grab
        self._near_n = self._near_open_n = 0
        self._near_gaps: list[float] = []
        self._near_t = 0.0
        self._last_seen_t: float | None = None
        # WP-3.3 command-gesture state
        self.hand_xy: tuple[float, float] | None = None   # filtered palm centroid (HUD reticle)
        self._hx = OneEuroFilter(self.cfg.min_cutoff, self.cfg.beta, self.cfg.d_cutoff)
        self._hy = OneEuroFilter(self.cfg.min_cutoff, self.cfg.beta, self.cfg.d_cutoff)
        self._ret_last: tuple[float, float] | None = None
        self._ret_t: float | None = None
        # The continuous filtered point (band-mapped, One-Euro) and its speed in
        # palm-centroid units/s, updated on EVERY hand frame whatever the pose.
        # The absolute OS cursor reads these (WP-4.8 run 214046, see _update_move).
        self.filtered_xy: tuple[float, float] | None = None
        self.filtered_v = 0.0
        self._ext_state: dict[str, bool] = {}              # finger -> extended (hysteresis)
        self.pinch_amount = 0.0                            # 0..1, 1 = thumb+index touching
        self._cmd_hist: deque = deque()                    # (t, wrist x, wrist y) while palm
        self._palm_run_start: float | None = None
        self._stop_latched = False
        self._swipe_ready_t = -1e9
        self._last_palm_t = -1e9
        self._fist_start_t: float | None = None
        self._prev_pose = "none"

    # ------------------------------------------------------------------ #

    def process(self, landmarks, t: float, handedness: str = "Right") -> list[tuple]:
        """One frame. landmarks may be None (no hand detected)."""
        if landmarks is None:
            return self._on_lost(t)
        self._last_seen_t = t

        lm = [(p[0], p[1]) for p in landmarks]
        hand_size = _dist(lm[WRIST], lm[MIDDLE_MCP])
        if hand_size < 1e-4:
            return self._on_lost(t)

        ext = self._extension(lm, hand_size)
        d_left = _dist(lm[THUMB_TIP], lm[INDEX_TIP]) / hand_size

        raw = self._classify(ext, lm, handedness, d_left)
        pose = self._pose_tracker.update(raw)
        self.pose = pose
        centroid = self._palm_centroid(lm)

        intents: list[tuple] = []
        self.pinch_amount = self._pinch_amount(d_left)
        self.hand_xy = self._reticle(centroid, pose, raw, t)
        self._update_commands(pose, lm, d_left, hand_size, t, intents)
        if not self.engaged:
            self.clutch = False
            self._reset_rel()
            self._update_start_gate(pose, t, intents)
            return intents
        self.start_progress = 0.0

        # A grab is STICKY: once the fist closes, only a clearly opened hand
        # (palm or back-of-hand) drops it — transitional "other" frames while
        # the fist moves must not fumble the drag (live finding).
        if self._dragging and pose in ("palm", "back_palm"):
            self._dragging = False
            intents.append(("drag_end",))

        if self._update_stop_gate(pose, t, intents):
            # Back-of-hand: CLUTCH (freeze) while it arms, STOP once held long
            # enough. Either way nothing else moves this frame; drop the relative
            # anchor so re-facing the palm resumes with no jump ("set the mouse
            # back down" after repositioning the hand).
            self._reset_rel()
            return intents
        self.clutch = False

        settled = self._fist_settled(raw, d_left, t)
        self._update_pinches(pose, ext, d_left, centroid, t, intents, settled)
        self._update_curled_tap(ext, d_left, centroid, t, intents, settled)
        # GRAB starts on a committed fist — but never while a pinch is active, and
        # not in the brief cooldown right after a pinch release (G6.2: a curled
        # click reopens through the fist-shaped zone; that must not become a drag).
        grab_cool = (self._pinch_up_t is not None
                     and t - self._pinch_up_t <= self.cfg.grab_after_pinch_s)
        # ...nor from a hand that has only half opened since its last tap: at rest,
        # with the fingers curled, that looks like a fist.
        if pose in ("palm", "back_palm"):
            self._left.half_open = False
        if pose == "fist" and settled and not self._dragging \
                and not self._left.down and not grab_cool and not self._left.half_open:
            self._dragging = True
            self._near_reset()
            intents.append(("drag_start",))
        scrolling = self._update_scroll(pose, lm, t, intents)

        # The cursor is driven by the palm-knuckle centroid, and ONLY while
        # the open palm shows (raw classify must agree — the instant the
        # fingers start closing the cursor freezes, so a click/grab can't
        # drag it off target: the G2 drag-select bug) or while a grab is
        # held (then it always follows — that IS the drag). Any other frame
        # drops the relative anchor so the next move can't jump.
        if not scrolling and (
                (pose == "palm" and raw == "palm") or self._dragging):
            if self.cfg.mapping_mode == "relative":
                self._update_move_relative(centroid, t, intents)
            else:
                self._update_move(centroid, t, intents)
        else:
            self._reset_rel()
        return intents

    # ------------------------------------------------------------------ #

    def _extension(self, lm, hand_size: float) -> dict:
        """Which fingers are extended: tip farther from the wrist than the PIP.

        With hysteresis (WP-4.8 step 7, 2026-12-22): a curled finger counts as
        extended only once its tip clears the PIP by EXT_MARGIN x hand_size,
        and stays extended until the tip falls back inside the PIP. A finger
        hovering on the boundary used to flip palm <-> other every few frames,
        which the 2-frame pose debounce cannot hide."""
        wrist = lm[WRIST]
        m = EXT_MARGIN * hand_size
        out = {}
        for name, pip, tip in _FINGERS:
            diff = _dist(lm[tip], wrist) - _dist(lm[pip], wrist)
            prev = self._ext_state.get(name)
            if prev is None:
                now = diff > 0.0
            elif prev:
                now = diff >= 0.0
            else:
                now = diff > m
            self._ext_state[name] = now
            out[name] = now
        return out

    @staticmethod
    def _palm_centroid(lm) -> tuple[float, float]:
        """Mean of the four finger knuckles — stable through pinch AND fist."""
        xs = (lm[INDEX_MCP][0] + lm[MIDDLE_MCP][0] + lm[RING_MCP][0] + lm[PINKY_MCP][0]) / 4.0
        ys = (lm[INDEX_MCP][1] + lm[MIDDLE_MCP][1] + lm[RING_MCP][1] + lm[PINKY_MCP][1]) / 4.0
        return (xs, ys)

    def _classify(self, ext, lm, handedness: str, d_left: float) -> str:
        n = ext
        if n["index"] and n["middle"] and n["ring"] and n["pinky"]:
            if not self.cfg.require_palm_facing:
                return "palm"
            return "palm" if self._palm_facing(lm, handedness) else "back_palm"
        if n["index"] and n["middle"] and not n["ring"] and not n["pinky"]:
            return "two_finger"
        if n["index"] and not n["middle"] and not n["ring"] and not n["pinky"]:
            return "index_only"
        # A closed hand is a GRAB only when the thumb is NOT pinching the index:
        # thumb+index touching is always a click intent (user spec), even with
        # the rest of the hand curled. Tolerant of one misread finger (the
        # tip-PIP extension test is noisy on tilted fists — live finding).
        if d_left >= self.cfg.pinch_down \
                and (int(n["index"]) + int(n["middle"]) + int(n["ring"])) <= 1:
            return "fist"
        return "other"

    def _on_lost(self, t: float) -> list[tuple]:
        intents: list[tuple] = []
        self.hand_xy = None           # the daemon holds the reticle through a gap
        self.pinch_amount = 0.0
        gap = None if self._last_seen_t is None else t - self._last_seen_t
        if gap is not None and gap <= self.cfg.lost_grace_s:
            # Brief dropout (detector miss, a hand crossing the face): keep the
            # committed pose, the hold timers and the command history, so the
            # hand comes back to the gesture it was making. Only the relative
            # anchor goes (a hand that moved meanwhile must not jump the cursor),
            # and a drag still releases on its own, shorter, safety grace.
            self._reset_rel()
            if self.engaged and self._dragging and gap > self.cfg.lost_drag_grace_s:
                self._dragging = False
                intents.append(("drag_end",))
            return intents
        self._reset_commands()
        self._ext_state.clear()
        self._start_t = None
        self._stop_t = None
        self.start_progress = 0.0
        self.stop_progress = 0.0
        self._pose_tracker.reset()
        self.pose = "none"
        self.clutch = False
        self._fist_ref = None
        self._near_reset()
        self._reset_rel()
        if not self.engaged or self._last_seen_t is None:
            return intents
        gap = t - self._last_seen_t
        if self._dragging and gap > self.cfg.lost_drag_grace_s:
            self._dragging = False
            intents.append(("drag_end",))
        if gap > self.cfg.lost_disengage_s:
            self._disengage(intents)
        return intents

    def _palm_facing(self, lm, handedness: str) -> bool:
        v1 = (lm[INDEX_MCP][0] - lm[WRIST][0], lm[INDEX_MCP][1] - lm[WRIST][1])
        v2 = (lm[PINKY_MCP][0] - lm[WRIST][0], lm[PINKY_MCP][1] - lm[WRIST][1])
        cross_z = v1[0] * v2[1] - v1[1] * v2[0]
        sign = self.cfg.palm_sign if handedness == "Right" else -self.cfg.palm_sign
        return cross_z * sign > 0

    # ---- WP-3.3 command gestures --------------------------------------- #

    def _band_half(self) -> float:
        """Half-width of the active box that maps to the full screen.

        Sensitivity is capped at MAX_SENSITIVITY (box >= 35% of the frame): the
        live file's 3.0 left only the middle 23%, a 4.3x gain on landmark noise
        -- the WP-4.8 step 7 jitter (2026-12-22)."""
        sens = min(max(self.cfg.sensitivity, 0.1), MAX_SENSITIVITY)
        return max(0.35 / sens, 0.05)

    def _reticle(self, centroid, pose: str, raw: str, t: float):
        """The HUD pointer: the SAME One-Euro + deadzone the OS cursor gets, and
        frozen while a pinch closes (pinch_amount > RETICLE_FREEZE_PINCH) or the
        open palm is not showing -- so a click lands where the hand pointed.
        A held grab still follows (that is the drag). Before 2026-12-22 the HUD
        got the raw band-mapped centroid with only a moving average on it."""
        if self._ret_t is not None and t - self._ret_t > RETICLE_RESET_S:
            self._hx.reset()
            self._hy.reset()
            self._ret_last = None
            self.filtered_xy = None
            self.filtered_v = 0.0
        prev_t, self._ret_t = self._ret_t, t
        bx, by = self._band_map(centroid)
        fx, fy = self._hx(bx, t), self._hy(by, t)
        if self.filtered_xy is not None and prev_t is not None:
            # back to centroid units (x band span), the units precision_v_* use
            self.filtered_v = (_dist((fx, fy), self.filtered_xy) / max(t - prev_t, 1e-6)
                               * 2.0 * self._band_half())
        else:
            self.filtered_v = 0.0
        self.filtered_xy = (fx, fy)
        prev = self._ret_last
        if prev is not None and not self._dragging and (
                self.pinch_amount > RETICLE_FREEZE_PINCH
                or not (pose == "palm" and raw == "palm")):
            return prev
        if prev is not None and _dist((fx, fy), prev) < self.cfg.deadzone:
            return prev
        self._ret_last = (fx, fy)
        return self._ret_last

    def _band_map(self, driver) -> tuple[float, float]:
        half = self._band_half()
        lo, span = 0.5 - half, 2.0 * half
        return (min(max((driver[0] - lo) / span, 0.0), 1.0),
                min(max((driver[1] - lo) / span, 0.0), 1.0))

    def _pinch_amount(self, d_left: float) -> float:
        lo, hi = self.cfg.pinch_down, self.cfg.pinch_up
        if hi <= lo:
            return 1.0 if d_left <= lo else 0.0
        return min(max((hi - d_left) / (hi - lo), 0.0), 1.0)

    def _reset_commands(self) -> None:
        self._cmd_hist.clear()
        self._palm_run_start = None
        self._stop_latched = False
        self._last_palm_t = -1e9
        self._fist_start_t = None
        self._prev_pose = "none"

    @staticmethod
    def _reversals(vals, thr: float) -> int:
        """Zig-zag direction reversals of at least `thr` along one axis."""
        if len(vals) < 2:
            return 0
        ext, direction, count = vals[0], 0, 0
        for v in vals[1:]:
            if direction == 0:
                if abs(v - ext) >= thr:
                    direction, ext = (1 if v > ext else -1), v
            elif direction > 0:
                if v > ext:
                    ext = v
                elif ext - v >= thr:
                    direction, ext, count = -1, v, count + 1
            else:
                if v < ext:
                    ext = v
                elif v - ext >= thr:
                    direction, ext, count = 1, v, count + 1
        return count

    def _update_commands(self, pose, lm, d_left, hand_size, t, intents) -> None:
        """palm-stop (always), swipe / dismiss / summon (idle only: engaged, a fist
        is a grab and a moving palm is the cursor). Each fires once per gesture."""
        cfg = self.cfg
        prev, self._prev_pose = self._prev_pose, pose
        busy = self._dragging or d_left < cfg.pinch_down or self._left.down

        # ---- fist transitions: dismiss (palm -> fist), summon (fist -> palm) ----
        if pose == "palm":
            self._last_palm_t = t
        if pose == "fist":
            if prev != "fist":
                self._fist_start_t = t
                if (not self.engaged and not busy
                        and t - self._last_palm_t <= cfg.close_from_palm_s):
                    intents.append(("dismiss",))
        elif pose == "palm" and prev != "palm":
            if (not self.engaged and not busy and self._fist_start_t is not None
                    and t - self._fist_start_t >= cfg.fist_min_s):
                intents.append(("summon",))
            self._fist_start_t = None
        elif pose != "other":
            self._fist_start_t = None

        # ---- open-palm tracking for stop / swipe ----
        if pose != "palm" or busy:
            self._cmd_hist.clear()
            self._palm_run_start = None
            self._stop_latched = False
            return
        if self._palm_run_start is None:
            self._palm_run_start = t
        wx, wy = lm[WRIST]
        self._cmd_hist.append((t, wx, wy))
        keep = max(1.0, cfg.palm_stop_hold_s * 1.5, cfg.wave_window_s)
        while self._cmd_hist and t - self._cmd_hist[0][0] > keep:
            self._cmd_hist.popleft()

        # ---- palm-stop ----
        thumb_out = (_dist(lm[THUMB_TIP], lm[INDEX_MCP]) / hand_size) >= cfg.palm_thumb_ext
        if not thumb_out:
            self._stop_latched = False
        elif not self._stop_latched:
            anchor = None
            for i, (ts, _x, _y) in enumerate(self._cmd_hist):
                if t - ts >= cfg.palm_stop_hold_s:
                    anchor = i
                else:
                    break
            if anchor is not None:
                win = list(self._cmd_hist)[anchor:]
                xs = [w[1] for w in win]
                ys = [w[2] for w in win]
                diag = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
                elapsed = max(t - win[0][0], 1e-6)
                if diag / elapsed < cfg.palm_stop_max_speed:
                    self._stop_latched = True
                    intents.append(("stop",))
                    return

        # ---- swipe (idle only) ----
        if self.engaged or t < self._swipe_ready_t:
            return
        if t - self._palm_run_start < cfg.swipe_window_s + cfg.swipe_preroll_s:
            return
        win = [w for w in self._cmd_hist if t - w[0] <= cfg.swipe_window_s]
        if len(win) < 2:
            return
        recent = [w for w in self._cmd_hist if t - w[0] <= cfg.wave_window_s]
        if (self._reversals([w[1] for w in recent], cfg.wave_amp)
                or self._reversals([w[2] for w in recent], cfg.wave_amp)):
            return                                     # a waving hand is not a swipe
        dx, dy = win[-1][1] - win[0][1], win[-1][2] - win[0][2]
        axis = 0 if abs(dx) >= abs(dy) else 1
        net = dx if axis == 0 else dy
        off = abs(dy) if axis == 0 else abs(dx)
        if abs(net) < cfg.swipe_dist or off > abs(net) * 0.6:
            return
        path = sum(abs(win[i][1 + axis] - win[i - 1][1 + axis]) for i in range(1, len(win)))
        if path > abs(net) * 1.5:
            return                                     # not one clean stroke
        name = (("swipe_right" if net > 0 else "swipe_left") if axis == 0
                else ("swipe_down" if net > 0 else "swipe_up"))
        self._swipe_ready_t = t + cfg.swipe_refractory_s
        self._cmd_hist.clear()
        self._palm_run_start = t
        intents.append((name,))

    # ---- start / stop gates ------------------------------------------ #

    def _update_start_gate(self, pose: str, t: float, intents: list) -> None:
        """Idle: index finger up, held start_hold_s, turns control ON."""
        if pose != "index_only":
            self._start_t = None
            self.start_progress = 0.0
            return
        if self._start_t is None:
            self._start_t = t
        held = t - self._start_t
        self.start_progress = min(held / self.cfg.start_hold_s, 1.0)
        if held < self.cfg.start_hold_s:
            return
        self._start_t = None
        self.start_progress = 0.0
        self.engaged = True
        self._reset_motion_state()
        intents.append(("engaged",))

    def _update_stop_gate(self, pose: str, t: float, intents: list) -> bool:
        """Active: back of the open hand (or index-up when facing detection is
        off) held stop_hold_s turns control OFF. Returns True while arming so
        the frame drives nothing else."""
        stop_pose = "back_palm" if self.cfg.require_palm_facing else "index_only"
        if pose != stop_pose:
            self._stop_t = None
            self.stop_progress = 0.0
            self.clutch = False
            return False
        if self._stop_t is None:
            self._stop_t = t
        held = t - self._stop_t
        self.stop_progress = min(held / self.cfg.stop_hold_s, 1.0)
        # back-of-hand while arming = CLUTCH (freeze + reposition); index-up-as-
        # stop (facing detection off) is not a clutch pose.
        self.clutch = stop_pose == "back_palm"
        if held >= self.cfg.stop_hold_s:
            self._stop_t = None
            self.stop_progress = 0.0
            self.clutch = False
            self._disengage(intents)
        return True

    def _disengage(self, intents: list) -> None:
        if self._dragging:
            self._dragging = False
            intents.append(("drag_end",))
        self.engaged = False
        self.clutch = False
        self._reset_motion_state()
        intents.append(("disengaged",))

    def _reset_rel(self) -> None:
        """Drop the mapping anchors so the next move re-syncs (no jump / no stale
        velocity). Called on every non-move frame (clutch, pinch, scroll, loss)."""
        self._rel_prev = None
        self._rel_prev_t = None

    def _reset_motion_state(self) -> None:
        self._fx.reset()
        self._fy.reset()
        self._left.reset()
        self._dragging = False
        self._pinch_down_t = None
        self._pinch_up_t = None
        self._last_emit = None
        self._reset_rel()
        self._scroll_y0 = self._scroll_t = None
        self._scroll_acc = 0.0
        self._fist_ref = None
        self._closing = False
        self._near_reset()
        self._start_t = None
        self._stop_t = None
        self.start_progress = 0.0
        self.stop_progress = 0.0

    # ---- clicks / grab / scroll / move ------------------------------- #

    def _fist_settled(self, raw: str, d_left: float, t: float) -> bool:
        """True once a fist-shaped hand has kept its thumb-index gap still."""
        if raw != "fist":
            self._fist_ref = None
            return False
        if self._fist_ref is None or abs(d_left - self._fist_ref) > self.cfg.grab_settle_move:
            self._fist_ref, self._fist_ref_t = d_left, t
        near = d_left <= self.cfg.pinch_up
        need = self.cfg.grab_settle_near_s if near else self.cfg.grab_settle_s
        return t - self._fist_ref_t >= need

    def _near_reset(self) -> None:
        self._near_armed = False
        self._near_n = self._near_open_n = 0
        self._near_gaps: list[float] = []

    def _hold_limit(self) -> float:
        """How far apart the tips may be for a right click, where the cursor is now.
        Relative mode does not know where that is, and keeps the one tight limit."""
        cfg, at = self.cfg, self._last_emit
        if cfg.mapping_mode == "relative" or at is None:
            return cfg.dwell_max_gap
        m = cfg.dwell_edge_margin
        edge = any(v <= m or v >= 1.0 - m for v in at)
        return max(cfg.dwell_max_gap, cfg.dwell_edge_gap) if edge else cfg.dwell_max_gap

    def _track_hold(self, pose: str, d_left: float, t: float) -> None:
        """One frame of a pinch that is down: are the tips still together?"""
        self._hold_gaps.append(d_left)
        if t - self._hold_ok_t > self.cfg.dwell_loosen_s:
            self._parked = True
        if d_left <= self._hold_limit() and pose != "fist":
            self._hold_ok_t = t

    def _note_gaps(self, gaps: "list[float]", release: float) -> None:
        self.last_pinch_gap = min(gaps, default=0.0)
        self.last_pinch_typical = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
        self.last_pinch_release = release

    def _update_curled_tap(self, ext, d_left, centroid, t, intents, settled) -> None:
        """A tap with the other fingers curled whose tips never met inside pinch_down.

        It must start and end open (past pinch_up) and come within curled_tap_down.
        A gap that settles there is a grab, and one that closes further is an
        ordinary pinch, so both end the attempt."""
        cfg = self.cfg
        if self._dragging or self._left.down or settled:
            self._near_reset()
        elif d_left > cfg.pinch_up:
            if self._near_n < cfg.debounce_frames:
                self._near_armed, self._near_n, self._near_open_n = True, 0, 0
                return
            self._near_open_n += 1
            if self._near_open_n >= cfg.debounce_frames:
                self._note_gaps(self._near_gaps, d_left)
                self._near_reset()
                self._pinch_up_t = t
                self.last_pinch_held_s = t - self._near_t
                self._tap(centroid, t, intents)
        elif self._near_armed:
            self._near_open_n = 0
            curled = int(ext["index"]) + int(ext["middle"]) + int(ext["ring"]) <= 1
            if curled and d_left <= cfg.curled_tap_down:
                if not self._near_n:
                    self._near_t = t
                self._near_n += 1
                self._near_gaps.append(d_left)

    def _update_pinches(self, pose, ext, d_left, centroid, t, intents, settled) -> None:
        """The left pinch (thumb+index) does BOTH clicks, split by DWELL (G5.1):

        - a QUICK pinch (down then up under dwell_right_click_s) = LEFT CLICK,
          with the double-click window (a 2nd quick tap, same spot, inside
          double_window_s -> DOUBLE CLICK);
        - a HELD pinch (>= dwell_right_click_s) = RIGHT CLICK, if the tips stayed
          together all along (_track_hold) and typically; a hand that relaxed or
          curled into a fist meanwhile did not mean one, and gets a
          "pinch_cancelled" instead.

        The pinch is up when the gap passes pinch_up or is tap_reopen wider than
        at its closest (run 222558: a relaxed hand never opens to pinch_up).
        Both fire on the UP transition, once the hold length is known — so the
        cursor (frozen during the pinch) has settled on the target. The finicky
        thumb+middle right-click was RETIRED in G5.1. Pinches are suppressed
        inside a committed fist so a grab can't fire a click. `centroid` (palm
        knuckles) is the same-spot reference — stable and mapping-mode-agnostic.
        """
        # Suppress the pinch inside a committed fist so a grab can't fire a click —
        # BUT never abort a pinch that is ALREADY down: as a curled-hand pinch
        # RELEASES, d_left rises back through the fist-shaped zone and the pose can
        # momentarily read "fist"; forcing the pinch open there would misclassify
        # the hold length (G6.2). Once down, let real d_left decide the release.
        # G6.4 GRAB TRANSIT. The guard above only helps while no pinch is down,
        # and a hand CLOSING into a fist always registers the pinch first: thumb
        # and index pass through the pinch zone on the way in, so by the time the
        # pose commits to "fist" `_left.down` is already True. The pinch then rode
        # out the whole grab and released past the dwell as a RIGHT CLICK, while
        # `drag_start` never fired because it requires `not self._left.down`.
        # Live-measured on 2026-07-25: three fists in a row produced zero grabs,
        # and fist -> palm 1.3s later emitted right_click.
        # So if the fist lands within grab_transit_s of the pinch, that pinch was
        # the hand travelling, not a tap: cancel it SILENTLY — no click, no dwell,
        # and deliberately no `_pinch_up_t` (arming the grab cooldown here would
        # block the very grab we're clearing the way for) — and let the grab check
        # in process() fire on this same frame.
        #
        # `d_left <= pinch_up` is what separates this from a genuine tap, and it is
        # the physical criterion, not a heuristic: reclassify ONLY while the pinch
        # is geometrically STUCK down. A closing fist parks the thumb against the
        # fingers (measured d_left ~0.45, under pinch_up=0.60) so the pinch can
        # never release itself — that is the stuck case. A real curled tap flicks
        # the thumb clear instead (d_left ~1.7, well above pinch_up), so its pinch
        # is already releasing on its own; leave it alone and let it fire its click,
        # with grab_after_pinch_s stopping the reopen from bleeding into a drag.
        #
        # Run 004205: that tap was measured flicking open. One that reopens SLOWLY
        # spends a few frames under pinch_up in the same fist shape, and became a
        # drag. A closing fist parks and a tap keeps opening, so the pinch is only
        # cancelled once the gap has settled (_fist_settled).
        if pose != "fist" or not self._left.down:
            self._closing = False
        elif (self._pinch_down_t is not None
                and t - self._pinch_down_t <= self.cfg.grab_transit_s):
            self._closing = True
        if self._closing and settled and d_left <= self.cfg.pinch_up:
            self._left.reset()
            self._pinch_down_t = None
            self._closing = False
            return

        # A grab in progress never pinches. A fist SHAPE without one still may:
        # the other fingers often curl before the thumb lands.
        if self._left.down:
            self._track_hold(pose, d_left, t)
        # A closing fist also dips and reopens halfway, so for grab_transit_s a hand
        # with the other fingers curled ends its pinch only past pinch_up.
        curled = int(ext["index"]) + int(ext["middle"]) + int(ext["ring"]) <= 1
        landing = (self._pinch_down_t is not None
                   and t - self._pinch_down_t <= self.cfg.grab_transit_s)
        ev = self._left.update(2.0 if self._dragging else d_left, t,
                               reopens=not (self._closing or (curled and landing)))
        if ev == "down":
            self._pinch_down_t = self._hold_ok_t = t
            self._hold_gaps, self._parked = [d_left], False
            return
        if ev != "up":
            return
        self._pinch_up_t = t   # G6.2: arm the grab cooldown

        down_t = self._pinch_down_t
        self._pinch_down_t = None
        held = (t - down_t) if down_t is not None else 0.0
        self.last_pinch_held_s = held   # diagnostic readout (spike prints it)
        self._note_gaps(self._hold_gaps, d_left)

        if held >= self.cfg.dwell_right_click_s:
            loose = self._parked or self.last_pinch_typical > self._hold_limit()
            intents.append(("pinch_cancelled",) if loose else ("right_click",))
            self._last_click_t = -1e9   # a dwell is not a left tap
            return
        self._tap(centroid, t, intents)

    def _tap(self, centroid, t, intents) -> None:
        """One finished left tap: a click, or the second half of a double click."""
        same_spot = (self._last_click_pos is None
                     or _dist(centroid, self._last_click_pos) <= self.cfg.double_max_move)
        if t - self._last_click_t <= self.cfg.double_window_s and same_spot:
            self._last_click_t = -1e9
            intents.append(("double_click",))
        else:
            self._last_click_t = t
            self._last_click_pos = centroid
            intents.append(("click",))

    def _update_scroll(self, pose: str, lm, t: float, intents) -> bool:
        if pose != "two_finger" or self._dragging or self._left.down:
            return False
        y = lm[INDEX_TIP][1]
        last, self._scroll_t = self._scroll_t, t
        if self._scroll_y0 is None or last is None or t - last > self.cfg.scroll_neutral_s:
            self._scroll_y0, self._scroll_acc = y, 0.0
            return True
        off = self._scroll_y0 - y          # hand up (y shrinks) -> positive -> scroll up
        push = abs(off) - self.cfg.scroll_deadzone
        if push <= 0.0:
            self._scroll_acc = 0.0
            return True
        rate = min(push * self.cfg.scroll_rate, self.cfg.scroll_max_rate)
        # a gap in the pose or the tracking must not come out as a burst
        self._scroll_acc += math.copysign(rate, off) * min(t - last, 0.1)
        ticks = int(self._scroll_acc)
        if ticks:
            self._scroll_acc -= ticks
            intents.append(("scroll", ticks))
        return True

    def _update_move(self, driver, t, intents) -> None:
        # The target is the engine's CONTINUOUS filtered point (`filtered_xy`,
        # set by `_reticle` on every hand frame): the sensitivity-scaled band
        # map through the same One-Euro filter the HUD pointer uses.
        #
        # WP-4.8 run 214046: the OS cursor used to run its own filter, fed only
        # on open-palm frames, and eased on the RAW centroid speed with an
        # anchor that any non-palm frame dropped. A single-frame pose flicker
        # starved the filter for a frame and then snapped the cursor (no easing
        # on the first frame after the drop), and raw landmark jitter read as
        # speed, so a resting hand got no precision damping at all. The HUD
        # pointer, filtered every frame, was steady; the desktop was not.
        if self.filtered_xy is None:          # process() always runs _reticle first
            self.filtered_xy = self._band_map(driver)
        tx, ty = self.filtered_xy
        # G5.5 precision: when the palm is moving slowly (filtered speed, in the
        # centroid units the accel curve uses), EASE toward the target instead
        # of snapping, so a tremor can't knock the cursor off a tiny target. The
        # deadzone is tested against the target (not the eased step), so the
        # cursor keeps inching until it is within deadzone of the target - same
        # landing point as with precision off, just a gentler approach.
        nx, ny = tx, ty
        if self._last_emit is not None:
            p = self._precision_gain(self.filtered_v)
            if p < 1.0:
                nx = self._last_emit[0] + p * (tx - self._last_emit[0])
                ny = self._last_emit[1] + p * (ty - self._last_emit[1])
        if self._last_emit is not None \
                and _dist((tx, ty), self._last_emit) < self.cfg.deadzone:
            return
        self._last_emit = (nx, ny)
        intents.append(("move", nx, ny))

    # ---- G5.1 relative-trackpad move --------------------------------- #

    def _accel(self, v: float) -> float:
        """Acceleration multiplier for palm speed v (frame-units / second).

        Slow  -> accel_slow (dampen: precision on tiny targets).
        Fast  -> accel_fast (amplify: flick across the screen).
        Linear in between. Monotonic, so a steady drag scales smoothly.
        """
        lo, hi = self.cfg.accel_v_lo, self.cfg.accel_v_hi
        if v <= lo:
            return self.cfg.accel_slow
        if v >= hi:
            return self.cfg.accel_fast
        f = (v - lo) / (hi - lo)          # 0..1
        return self.cfg.accel_slow + f * (self.cfg.accel_fast - self.cfg.accel_slow)

    def _precision_gain(self, v: float) -> float:
        """G5.5 fine-target damping (both mapping modes). Extra gain reduction at
        low palm speed v (frame-units/s) so a tremor can't knock the cursor off a
        tiny target: below precision_v_lo -> precision_gain, above precision_v_hi
        -> 1.0 (no damping), linear between. Transient only — it eases the
        approach, it does not shift where the cursor lands (see _update_move)."""
        if not self.cfg.precision:
            return 1.0
        lo, hi = self.cfg.precision_v_lo, self.cfg.precision_v_hi
        if v <= lo:
            return self.cfg.precision_gain
        if v >= hi or hi <= lo:
            return 1.0
        f = (v - lo) / (hi - lo)
        return self.cfg.precision_gain + f * (1.0 - self.cfg.precision_gain)

    def _update_move_relative(self, centroid, t, intents) -> None:
        """Trackpad mapping: emit a signed screen-fraction DELTA from the change
        in the (One-Euro-smoothed) palm centroid, scaled by base_gain * accel.

        The One-Euro filters smooth the centroid position; the delta is taken
        between consecutive smoothed positions. `_rel_prev` is dropped (set None)
        on any non-move frame (clutch, pinch, scroll, loss) — so the frame after a
        freeze just re-syncs the anchor and emits nothing, guaranteeing NO cursor
        jump on re-engage ("lift the mouse, set it back down"). x is already
        mirror-correct upstream (the camera loop flips the frame)."""
        sx = self._fx(centroid[0], t)
        sy = self._fy(centroid[1], t)
        if self._rel_prev is None or self._rel_prev_t is None:
            self._rel_prev = (sx, sy)
            self._rel_prev_t = t
            return  # anchor sync frame — no move (prevents the re-engage jump)
        dx_n = sx - self._rel_prev[0]
        dy_n = sy - self._rel_prev[1]
        dt = max(t - self._rel_prev_t, 1e-6)
        self._rel_prev = (sx, sy)
        self._rel_prev_t = t
        dist = math.hypot(dx_n, dy_n)
        if dist < self.cfg.deadzone:
            return
        v = dist / dt
        # accel handles the mid/high range (flick vs precision); the G5.5
        # precision gain adds a harder clamp in the ultra-slow fine-targeting
        # regime so tiny targets are selectable. The two multiply.
        gain = self.cfg.base_gain * self._accel(v) * self._precision_gain(v)
        intents.append(("move_delta", dx_n * gain, dy_n * gain))
