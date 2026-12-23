import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_face_unmirrored.py - every face reader sees the UNMIRRORED frame.

WHY THIS EXISTS
---------------
WP-4.8 run 214046 (desk-20261223-214046.log), 2026-12-23. Gesture control
was denied five times while Kaustav sat at the desk (D:293-302, "stranger
alert SUPPRESSED (tried to use gesture control)"), 1.5 minutes after the
login scan had matched him in under a second (D:184).

SFace is not mirror-invariant (enroll_face.py said so itself). cacbf3a made
webcam 0 mirror ON (D:162), and the gesture daemon ran its face gate on the
mirrored frame. The 2026-12-21 enrolment had been taken unflipped, because
enroll_face read the stale global `"mirror": false`. A flipped probe against
an unflipped gallery dropped the owner, his 3.5 s owner grace ran out, and the
daemon refused his hand. The login scan and ambient vision read unflipped
frames, so they never saw the problem.

Now:
  * gesture_daemon runs gate.check on the frame BEFORE the flip; the face box
    it gets back is reflected (x' = W - x - w) for the mirrored hand ROI.
  * enroll_face takes detections and embeddings from the unmirrored frame,
    whatever the mirror says; the mirror only flips the preview.
  * calibrate_gesture resolves the mirror with resolve_mirror(), and stores
    it for its own camera instead of as the global flag.

No camera, no models, nothing written to disk.
"""
import ast
import os
import sys
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from modules import gesture_calibration as gc  # noqa: E402

_checks = 0
_fails: list[str] = []

W, H = 640, 480
# Asymmetric on purpose: the left half is dark, the right half bright, and a
# ramp across x, so a flipped frame can never compare equal to this one.
RAW = np.zeros((H, W, 3), dtype=np.uint8)
RAW[:, W // 2:, 0] = 255
RAW[:, :, 1] = (np.arange(W) % 256).astype(np.uint8)[None, :]
FACE = (200, 100, 200, 200)                      # x, y, w, h on the RAW frame


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _src(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _method(src: str, cls: str, name: str) -> ast.FunctionDef:
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == name:
                    return item
    raise AssertionError(f"{cls}.{name} not found")


def _function(src: str, name: str) -> ast.FunctionDef:
    for node in ast.parse(src).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found")


def _is_flip_assign(node) -> bool:
    """`frame = cv2.flip(frame, 1)`"""
    return (isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "frame" for t in node.targets)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "flip")


# ── gesture_daemon ──────────────────────────────────────────────────────────

def test_gate_check_reads_the_unmirrored_frame():
    fn = _method(_src("gesture_daemon.py"), "GestureDaemon", "_session")
    calls = [n for n in ast.walk(fn)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "check" and isinstance(n.func.value, ast.Name)
             and n.func.value.id == "gate"]
    check(len(calls) == 1, f"_session calls gate.check once ({len(calls)})")
    arg = calls[0].args[0] if calls and calls[0].args else None
    arg_name = arg.id if isinstance(arg, ast.Name) else ast.dump(arg) if arg else None
    check(arg_name == "unmirrored",
          f"gate.check is handed the unmirrored frame, not {arg_name!r}")

    flips = [n for n in ast.walk(fn) if _is_flip_assign(n)]
    binds = [n for n in ast.walk(fn)
             if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id == "unmirrored" for t in n.targets)]
    check(len(flips) == 1 and len(binds) == 1,
          f"one flip, one `unmirrored` binding ({len(flips)}, {len(binds)})")
    if flips and binds:
        b = binds[0]
        check(isinstance(b.value, ast.Name) and b.value.id == "frame"
              and b.lineno < flips[0].lineno,
              "`unmirrored = frame` is taken BEFORE `frame = cv2.flip(frame, 1)`")


def test_roi_gets_the_reflected_face_box():
    src = _src("gesture_daemon.py")
    seg = ast.get_source_segment(src, _method(src, "GestureDaemon", "_session")) or ""
    check("roi_face_box(res.face_box, fw_px, mirror)" in seg,
          "the ROI's face box goes through roi_face_box(res.face_box, fw_px, mirror)")
    check("= res.face_box\n" not in seg,
          "the raw gate box is no longer unpacked straight into the ROI")


def test_roi_face_box_reflects_x_only():
    import gesture_daemon as gd
    check(gd.roi_face_box(FACE, W, True) == (240.0, 100.0, 200.0, 200.0),
          f"mirror on: x' = W - x - w ({gd.roi_face_box(FACE, W, True)})")
    check(gd.roi_face_box(FACE, W, False) == (200.0, 100.0, 200.0, 200.0),
          "mirror off: the box is unchanged")
    check(gd.roi_face_box(None, W, True) is None, "no face stays no face")


def test_reflected_box_covers_the_same_pixels():
    """Pixel-exact: the box found on the raw frame, reflected, frames the same
    face in the mirrored frame the ROI crops."""
    import gesture_daemon as gd
    x, y, w, h = FACE
    flipped = cv2.flip(RAW, 1)
    rx, ry, rw, rh = (int(v) for v in gd.roi_face_box(FACE, W, True))
    want = cv2.flip(RAW[y:y + h, x:x + w], 1)
    got = flipped[ry:ry + rh, rx:rx + rw]
    check(got.shape == want.shape and np.array_equal(got, want),
          "the reflected box crops the mirror image of the raw face crop")


# ── enroll_face ─────────────────────────────────────────────────────────────

class _FakeDet:
    def __init__(self):
        self.frames = []

    def setInputSize(self, size):
        pass

    def detect(self, frame):
        self.frames.append(frame.copy())
        x, y, w, h = FACE
        row = [x, y, w, h] + [0.0] * 10 + [0.95]
        return 1, np.array([row], dtype=np.float32)


class _FakeRec:
    def __init__(self):
        self.frames = []
        self._rng = np.random.default_rng(7)

    def alignCrop(self, frame, face):
        self.frames.append(frame.copy())
        return self._rng.integers(0, 256, (112, 112, 3), dtype=np.uint8)

    def feature(self, aligned):
        return self._rng.normal(size=(1, 128)).astype(np.float32)


class _FakeFS:
    source = 0

    def __init__(self):
        self.released = False

    def read_new(self, seq, timeout=2.0):
        return seq + 1, RAW.copy()

    def release(self):
        self.released = True


def _import_enroll_face():
    """Import enroll_face without its module-level load_dotenv(): this harness
    must not pull the desk's .env into its own process. Its other imports are
    loaded first, with the real dotenv, because pydantic-settings needs it."""
    import modules.face_gate  # noqa: F401
    import modules.gesture_calibration  # noqa: F401
    saved = sys.modules.get("dotenv")
    sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: False)
    try:
        import enroll_face
        return enroll_face
    finally:
        if saved is None:
            sys.modules.pop("dotenv", None)
        else:
            sys.modules["dotenv"] = saved


def _run_enroll(mirror_env: str):
    """Drive the real enroll_face.main() with a fake camera and fake models.
    Returns (det, rec, saved_feats, previews, exit_code)."""
    ef = _import_enroll_face()
    from modules import gesture_camera

    det, rec, fs = _FakeDet(), _FakeRec(), _FakeFS()
    saved, previews = [], []
    patches = [
        (ef, "build_models", lambda: (det, rec)),
        (ef, "save", lambda feats, owner, path=None: saved.append(list(feats))),
        (ef, "GAP_S", 0.0),
        (gesture_camera, "make_frame_source", lambda *a, **k: fs),
        (gc, "load", lambda p=None: {}),          # no file: the env decides
        (cv2, "imshow", lambda name, img: previews.append(img.copy())),
        (cv2, "waitKey", lambda ms=0: -1),
        (cv2, "destroyAllWindows", lambda: None),
    ]
    originals = [(obj, name, getattr(obj, name)) for obj, name, _ in patches]
    old_argv, old_env = sys.argv, os.environ.get(gc.MIRROR_ENV)
    try:
        for obj, name, val in patches:
            setattr(obj, name, val)
        sys.argv = ["enroll_face.py"]
        os.environ[gc.MIRROR_ENV] = mirror_env
        code = ef.main()
    finally:
        for obj, name, val in originals:
            setattr(obj, name, val)
        sys.argv = old_argv
        if old_env is None:
            os.environ.pop(gc.MIRROR_ENV, None)
        else:
            os.environ[gc.MIRROR_ENV] = old_env
    return det, rec, saved, previews, code, fs


def test_enroll_embeds_the_unmirrored_frame_with_the_mirror_on():
    det, rec, saved, previews, code, fs = _run_enroll("1")
    check(code == 0 and saved and len(saved[0]) >= 3,
          f"enrolment completed (exit {code}, {len(saved[0]) if saved else 0} samples)")
    check(rec.frames and all(np.array_equal(f, RAW) for f in rec.frames),
          f"every SFace crop came from the UNMIRRORED frame "
          f"({sum(np.array_equal(f, RAW) for f in rec.frames)}/{len(rec.frames)})")
    check(det.frames and all(np.array_equal(f, RAW) for f in det.frames),
          "every detection ran on the unmirrored frame too")
    check(fs.released, "the camera was released")


def test_enroll_preview_is_still_mirrored_for_the_person():
    _det, _rec, _saved, previews, _code, _fs = _run_enroll("1")
    flipped = cv2.flip(RAW, 1)
    # (240, 100): away from the text rows and from the drawn face box
    check(previews and np.array_equal(previews[0][240, 100], flipped[240, 100]),
          "the preview a person watches is mirrored")
    box_px = tuple(int(v) for v in previews[0][200, 240]) if previews else None
    check(box_px in ((0, 255, 204), (0, 165, 255)),
          f"the face box is drawn at the reflected x on the preview ({box_px})")


def test_enroll_with_the_mirror_off_is_unchanged():
    _det, rec, saved, previews, code, _fs = _run_enroll("0")
    check(code == 0 and rec.frames and all(np.array_equal(f, RAW) for f in rec.frames),
          "mirror off: embeddings from the unmirrored frame, as before")
    check(previews and np.array_equal(previews[0][240, 100], RAW[240, 100]),
          "mirror off: the preview is not flipped")


def test_enroll_resolves_the_mirror_like_the_daemon():
    src = _src("enroll_face.py")
    main = ast.get_source_segment(src, _function(src, "main")) or ""
    check("resolve_mirror(" in main, "enroll_face.main uses resolve_mirror()")
    check('load().get(' not in main, "no stale `load().get(\"mirror\", ...)` read left")
    check("cv2.flip(frame, 1)" not in main.replace("preview = cv2.flip(frame, 1)", ""),
          "the only flip in enroll_face.main makes the preview")


# ── calibrate_gesture ───────────────────────────────────────────────────────

def test_calibrate_uses_resolve_mirror():
    src = _src("calibrate_gesture.py")
    main = ast.get_source_segment(src, _function(src, "main")) or ""
    check("gesture_calibration.resolve_mirror(cam)" in main,
          "calibrate_gesture.main resolves the mirror with resolve_mirror(cam)")
    check('load().get(' not in main, "calibrate_gesture.main no longer reads load().get")
    check("with_mirror(" in main and "mirror=mirror" not in main,
          "the wizard stores the flag for its camera, not as the global flag")


def test_with_mirror_stores_per_camera_and_keeps_the_rest():
    existing = {"mirror": False, "mirror_by_source": {"net:192.0.2.7:8080": False}}
    out = gc.with_mirror({"sensitivity": 2.0, "mirror": True}, True, 0, existing)
    check(out.get("mirror_by_source") == {"net:192.0.2.7:8080": False, "local:0": True},
          f"this camera added, the other kept ({out.get('mirror_by_source')})")
    check(out.get("mirror") is False,
          "the network streams' legacy flag is carried over, not overwritten")
    check(out.get("sensitivity") == 2.0, "the calibrated fields pass through")
    fresh = gc.with_mirror({"sensitivity": 2.0}, False, "1", {})
    check("mirror" not in fresh and fresh["mirror_by_source"] == {"local:1": False},
          "with no legacy flag on file, none is invented")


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
