import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_dropout.py - short dropouts and the ROI crop.

WHY THIS EXISTS
---------------
WP-4.8 step 7, live 2026-12-22: "a hand in front of my face drops the signs",
"gestures unreliable". The audit found:

  * GestureEngine._on_lost reset the committed pose, the 1 s start/stop hold
    timers and the command history on ONE missed frame. A detector blink
    restarted the index hold from zero.
  * gesture_roi.face_anchored_box put its top edge at the face centre near the
    camera (down = 0.35 of the FRAME), and at the waist across the room. A hand
    raised beside the face was outside the search crop.
  * With a face in view and no hand tracked, next_crop never returned the full
    frame, so a hand outside the face box was never looked for.
  * RoiTracker.update moved the crop every frame (EMA follow), so MediaPipe's
    VIDEO-mode tracker saw the hand jump inside its input on every frame.

Now a dropout up to lost_grace_s (0.25 s) keeps pose + timers, the face box is
sized in face heights and covers the face, every K-th search frame is the full
frame, and the crop holds still inside a deadband.

No camera, no mediapipe: synthetic landmarks + pure geometry.
"""
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import gesture_roi as gr  # noqa: E402
from modules.gesture_roi import RoiTracker  # noqa: E402
from test_gesture_engine import INDEX_UP, Sim  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _inside(pt, box):
    x, y, w, h = box
    return x <= pt[0] <= x + w and y <= pt[1] <= y + h


# ── engine: a blink is not a loss ───────────────────────────────────────────
def test_index_hold_survives_two_dropped_frames():
    sim = Sim()
    out = sim.feed(INDEX_UP, 15)            # 0.5 s of the 1 s hold
    out += sim.feed(None, 2)                # detector blink: 2 frames, 67 ms
    t_back = sim.t
    out += sim.feed(INDEX_UP, 20)           # 0.67 s more
    engaged_at = sim.t
    check(("engaged",) in out and sim.e.engaged,
          f"the 1 s index hold engages through a 2-frame dropout "
          f"(engaged={sim.e.engaged} at {engaged_at:.2f} s, hand back at {t_back:.2f} s)")


def test_pose_is_kept_through_the_blink():
    sim = Sim()
    sim.feed(INDEX_UP, 10)
    before = sim.e.pose
    sim.feed(None, 2)
    check(before not in ("none", None) and sim.e.pose == before,
          f"the committed pose survives 2 dropped frames ({before} -> {sim.e.pose})")
    check(sim.e.hand_xy is None, "but the engine reports no hand point during the gap")


def test_a_real_loss_still_restarts_the_hold():
    sim = Sim()
    out = sim.feed(INDEX_UP, 15)
    out += sim.feed(None, 15)               # 0.5 s gone: a real loss
    out += sim.feed(INDEX_UP, 20)
    check(("engaged",) not in out and not sim.e.engaged,
          "a 0.5 s loss restarts the 1 s hold (the grace is not a memory)")
    check(sim.e.start_progress < 0.8, f"progress restarted ({sim.e.start_progress:.2f})")


# ── ROI: where we look ──────────────────────────────────────────────────────
def test_a_hand_above_the_face_centre_is_in_the_search_box():
    for label, face in (("near", (0.40, 0.20, 0.20, 0.25)),
                        ("mid", (0.42, 0.30, 0.12, 0.15)),
                        ("far", (0.46, 0.30, 0.06, 0.08))):
        fx, fy, fw, fh = face
        box = gr.face_anchored_box(face)
        face_c = (fx + fw / 2, fy + fh / 2)
        raised = (fx + fw * 1.1, fy + fh * 0.2)      # beside the face, above its centre
        check(_inside(face_c, box), f"{label}: the face centre is inside the search box")
        check(_inside(raised, box),
              f"{label}: a hand raised beside the face, above its centre, is inside "
              f"(pt {raised[0]:.3f},{raised[1]:.3f}; box top {box[1]:.3f})")
        check(box[1] + box[3] > fy + fh * 2.0,
              f"{label}: the box still reaches the chest")


def test_the_full_frame_is_scanned_every_k_frames_with_a_face_visible():
    t = RoiTracker()
    face = (0.42, 0.30, 0.12, 0.15)
    crops = [t.next_crop(640, 480, face) for _ in range(16)]
    nones = [i for i, c in enumerate(crops) if c is None]
    k = t.full_scan_every if hasattr(t, "full_scan_every") else None
    check(len(nones) >= 3, f"full-frame looks happen while a face is in view ({nones})")
    longest = 0
    run = 0
    for c in crops:
        run = run + 1 if c is not None else 0
        longest = max(longest, run)
    check(k is not None and longest < k,
          f"no run of {k} face-box frames without a full-frame look (longest {longest})")
    check(crops[0] is not None, "the first search frame still uses the face box")


def test_small_hand_motion_keeps_the_crop_steady():
    t = RoiTracker()
    box = (0.45, 0.40, 0.10, 0.12)
    t.update(box)
    c0 = t.next_crop(640, 480)
    for dx, dy in ((0.015, 0.0), (0.02, 0.01), (-0.01, 0.015), (0.0, -0.02)):
        t.update((box[0] + dx, box[1] + dy, box[2], box[3]))
        check(t.next_crop(640, 480) == c0,
              f"a {max(abs(dx), abs(dy)):.3f} shift (inside the deadband) keeps the crop")
    t.update((box[0] + 0.08, box[1], box[2], box[3]))
    check(t.next_crop(640, 480) != c0, "a real move (0.08) still moves the crop")
    t2 = RoiTracker()
    t2.update(box)
    c1 = t2.next_crop(640, 480)
    t2.update((box[0] - 0.02, box[1] - 0.02, box[2] * 1.5, box[3] * 1.5))
    check(t2.next_crop(640, 480) != c1, "a hand coming 50% closer resizes the crop")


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
