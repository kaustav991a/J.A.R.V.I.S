import modules.utf8_stdout  # noqa: F401
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

import numpy as np

import vision
from modules import frame_bus
from modules.config import BACKEND_DIR

passed = 0
total = 0
THR = 0.363


def check(name, fn):
    global passed, total
    total += 1
    try:
        ok = fn()
    except Exception:
        traceback.print_exc(file=sys.stdout)
        ok = False
    print(("ok   " if ok else "FAILED ") + name)
    if ok:
        passed += 1


# ------------------------------------------------------------------ fakes --

class Frame:
    shape = (480, 640, 3)

    def __init__(self, feat=None):
        self.feat = feat


BOX = (100.0, 80.0, 120.0, 140.0)


class FakeProvider:
    """One .read() contract: scripted frames, then 'no new frame' forever."""
    script_len = 0

    def __init__(self, *a, **k):
        self.n = 0
        self.released = False

    def read(self):
        if self.n < FakeProvider.script_len:
            self.n += 1
            return True, Frame()
        time.sleep(0.005)
        return False, None

    def release(self):
        self.released = True


class FakeGate:
    """identify() replays a script: each entry is the list identify returns."""
    threshold = THR

    def __init__(self, script, has=True):
        self.script = list(script)
        self.has = has
        self.calls = 0

    def has_identities(self):
        return self.has

    def identify(self, frame):
        self.calls += 1
        return self.script.pop(0) if self.script else []


def face(name, score):
    return [(name, BOX, score)]


class Patched:
    """Patch vision/frame_bus for one scan, restore after."""

    def __init__(self, gate, known=None, frames=40):
        self.gate = gate
        self.known = {"KAUSTAV": "x.jpg"} if known is None else known
        self.frames = frames
        self.saved = {}

    def __enter__(self):
        FakeProvider.script_len = self.frames
        self.saved = dict(
            gid=vision.get_known_identities, gli=vision._get_login_identifier,
            bus=vision._BusFrames, gap=vision._MIN_INFER_INTERVAL_S,
            act=frame_bus.active, dw=vision.cv2.destroyAllWindows)
        vision.get_known_identities = lambda *a, **k: dict(self.known)
        vision._get_login_identifier = lambda known: self.gate
        vision._BusFrames = FakeProvider
        vision._MIN_INFER_INTERVAL_S = 0.0
        frame_bus.active = lambda: True
        vision.cv2.destroyAllWindows = lambda: None
        return self

    def __exit__(self, *exc):
        s = self.saved
        vision.get_known_identities = s["gid"]
        vision._get_login_identifier = s["gli"]
        vision._BusFrames = s["bus"]
        vision._MIN_INFER_INTERVAL_S = s["gap"]
        frame_bus.active = s["act"]
        vision.cv2.destroyAllWindows = s["dw"]


def scan(gate, timeout=0.4, known=None, frames=40, on_phase=None):
    with Patched(gate, known=known, frames=frames):
        return vision.scan_for_faces(timeout, on_phase)


# ------------------------------------------------------------ behaviour ----

def t_owner_two_frames():
    g = FakeGate([face("KAUSTAV", 0.80), face("KAUSTAV", 0.78)])
    return scan(g) == "KAUSTAV" and g.calls == 2


def t_return_is_plain_str():
    g = FakeGate([face("MOUSUMI", 0.9), face("MOUSUMI", 0.9)])
    r = scan(g)
    return r == "MOUSUMI" and type(r) is str


def t_one_frame_then_none():
    g = FakeGate([face("KAUSTAV", 0.80), []])
    return scan(g) is None


def t_one_frame_then_unknown():
    g = FakeGate([face("KAUSTAV", 0.80), face(None, 0.1), face("KAUSTAV", 0.8)])
    return scan(g) is None       # streak restarted by the unknown face


def t_single_frame_only():
    g = FakeGate([face("KAUSTAV", 0.99)])
    return scan(g) is None


def t_unknown_face():
    g = FakeGate([face(None, 0.05)] * 10)
    return scan(g) is None


def t_just_under_threshold():
    # gate (wrongly or via a lowered threshold) names the face at a score under
    # the SFace line: the scan's own floor must still refuse it
    g = FakeGate([face("KAUSTAV", THR - 0.001)] * 10)
    return scan(g) is None


def t_exactly_threshold_accepted():
    g = FakeGate([face("KAUSTAV", THR)] * 2)
    return scan(g) == "KAUSTAV"


def t_lowered_gate_threshold_ignored():
    g = FakeGate([face("KAUSTAV", 0.20)] * 10)
    g.threshold = 0.10
    return scan(g) is None


def t_two_names_alternate():
    g = FakeGate([face("KAUSTAV", 0.8), face("MOUSUMI", 0.8)] * 5)
    return scan(g) is None


def t_names_then_one_reaches_count():
    g = FakeGate([face("KAUSTAV", 0.8), face("MOUSUMI", 0.8), face("MOUSUMI", 0.8)])
    return scan(g) == "MOUSUMI"


def t_largest_face_only():
    # a confident small face behind an unknown large one must not be accepted
    two = [(None, BOX, 0.1), ("KAUSTAV", (1.0, 1.0, 10.0, 10.0), 0.9)]
    g = FakeGate([two] * 6)
    return scan(g) is None


def t_identify_fault_refuses():
    class Boom(FakeGate):
        def identify(self, frame):
            raise RuntimeError("model fault")
    return scan(Boom([])) is None


def t_no_identities():
    g = FakeGate([face("KAUSTAV", 0.9)] * 4, has=False)
    r = scan(g, known={})
    return r is None and g.calls == 0     # returns before the camera, like today


def t_gate_construction_fault():
    saved = vision._get_login_identifier

    def boom(known):
        raise RuntimeError("no models")
    vision.get_known_identities, orig = (lambda *a, **k: {"KAUSTAV": "x"}), vision.get_known_identities
    vision._get_login_identifier = boom
    try:
        return vision.scan_for_faces(0.2) is None
    finally:
        vision._get_login_identifier = saved
        vision.get_known_identities = orig


def t_phases_owner():
    seen = []
    g = FakeGate([face("KAUSTAV", 0.8), face("KAUSTAV", 0.8)])
    scan(g, on_phase=lambda stage, box=None, frame_size=None: seen.append((stage, box, frame_size)))
    return [s[0] for s in seen] == ["matching", "matching"] \
        and seen[0][1] == (100, 80, 120, 140) and seen[0][2] == (640, 480)


def t_phases_unknown():
    seen = []
    g = FakeGate([face(None, 0.1), face(None, 0.1)])
    scan(g, on_phase=lambda stage, box=None, frame_size=None: seen.append(stage))
    return seen == ["matching", "scanning", "matching", "scanning"]


def t_phases_no_face():
    seen = []
    scan(FakeGate([[], []]), on_phase=lambda stage, box=None, frame_size=None: seen.append(stage))
    return seen == []


def t_phase_callback_exception_swallowed():
    def bad(stage, box=None, frame_size=None):
        raise RuntimeError("ui down")
    g = FakeGate([face("KAUSTAV", 0.8), face("KAUSTAV", 0.8)])
    return scan(g, on_phase=bad) == "KAUSTAV"


def t_timeout_honoured():
    t0 = time.time()
    r = scan(FakeGate([]), timeout=0.3, frames=10 ** 6)
    dt = time.time() - t0
    return r is None and 0.29 <= dt < 3.0


def t_provider_released():
    rel = []

    class P(FakeProvider):
        def release(self):
            rel.append(1)
    saved = FakeProvider.release
    with Patched(FakeGate([face("KAUSTAV", 0.9)] * 2)):
        vision._BusFrames = P
        r = vision.scan_for_faces(0.4)
    FakeProvider.release = saved
    return r == "KAUSTAV" and rel == [1]


def t_nothing_written():
    with tempfile.TemporaryDirectory() as td:
        cwd = os.getcwd()
        os.chdir(td)
        try:
            before = sorted(os.listdir(td))
            scan(FakeGate([face("KAUSTAV", 0.8)] * 2))
            scan(FakeGate([face(None, 0.1)] * 2))
            after = sorted(os.listdir(td))
        finally:
            os.chdir(cwd)
    return before == after == [] and not (Path(BACKEND_DIR) / "temp_face.jpg").exists()


# ------------------------------------------------------ known_faces fallback

class FakeDetector:
    def __init__(self):
        self.detects = 0
        self.size = None

    def setInputSize(self, wh):
        self.size = wh

    def detect(self, img):
        self.detects += 1
        feat = getattr(img, "feat", None)
        if feat is None and hasattr(img, "mean") and float(img.mean()) < 10.0:
            return None, None            # a black image: no face
        return None, np.array([[10, 10, 100, 100, 0.99]], dtype="float32")


class FakeRecognizer:
    def alignCrop(self, img, f):
        return img

    def feature(self, aligned):
        f = getattr(aligned, "feat", None)
        if f is not None:
            return np.asarray(f, dtype="float32")
        m = float(aligned.mean()) / 255.0
        v = np.zeros(128, dtype="float32")
        v[0], v[1] = m, (1 - m * m) ** 0.5
        return v


def vec(c):
    v = np.zeros(128, dtype="float32")
    v[0], v[1] = c, (1 - c * c) ** 0.5
    return v


def make_real_gate(td):
    g = vision._build_login_gate()
    g._gallery_dir = os.path.join(td, "identities")
    g._owner_db = os.path.join(td, "no_owner.npz")
    g._gallery_sig = None
    g._detector = FakeDetector()
    g._recognizer = FakeRecognizer()
    g._ensure_models = lambda: True
    return g


def write_img(path, level):
    import cv2
    cv2.imwrite(path, np.full((64, 64, 3), level, dtype="uint8"))


def t_fallback_only_for_missing_names():
    with tempfile.TemporaryDirectory() as td:
        os.makedirs(os.path.join(td, "identities"))
        np.savez(os.path.join(td, "identities", "KAUSTAV.npz"),
                 embeddings=np.array([vec(0.5)]), name="KAUSTAV")
        write_img(os.path.join(td, "kaustav.jpg"), 200)
        write_img(os.path.join(td, "guest.jpg"), 120)
        g = make_real_gate(td)
        g.known = {"KAUSTAV": os.path.join(td, "kaustav.jpg"),
                   "GUEST": os.path.join(td, "guest.jpg")}
        ids = g._identities()
        # one detect for GUEST's image only; KAUSTAV came from the gallery
        return set(ids) == {"KAUSTAV", "GUEST"} and g._detector.detects == 1 \
            and float(np.dot(ids["KAUSTAV"][0], vec(0.5))) > 0.99


def t_fallback_cached_and_recomputed():
    with tempfile.TemporaryDirectory() as td:
        img = os.path.join(td, "guest.jpg")
        write_img(img, 120)
        g = make_real_gate(td)
        g.known = {"GUEST": img}
        g._identities()
        g._identities()
        g._identities()
        once = g._detector.detects == 1
        os.utime(img, ns=(1_000_000_000, 1_000_000_000))      # mtime change
        g._identities()
        twice = g._detector.detects == 2
        import cv2
        cv2.imwrite(img, np.full((80, 90, 3), 60, dtype="uint8"))  # size change
        g._identities()
        return once and twice and g._detector.detects == 3


def t_fallback_no_face_skipped_and_logged_once():
    with tempfile.TemporaryDirectory() as td:
        black = os.path.join(td, "black.jpg")
        write_img(black, 0)
        g = make_real_gate(td)
        g.known = {"NOBODY": black}
        vision._NOFACE_LOGGED.clear()
        a = g._identities()
        b = g._identities()
        return "NOBODY" not in a and "NOBODY" not in b and len(vision._NOFACE_LOGGED) == 1 \
            and g._detector.detects == 1 and g.has_identities() is False


def t_fallback_writes_nothing():
    with tempfile.TemporaryDirectory() as td:
        img = os.path.join(td, "guest.jpg")
        write_img(img, 120)
        before = sorted(os.listdir(td))
        g = make_real_gate(td)
        g.known = {"GUEST": img}
        g._identities()
        return sorted(os.listdir(td)) == before and not os.path.exists(g._gallery_dir)


def t_end_to_end_real_gate_fallback_login():
    """scan -> real FaceGate.identify -> fallback embedding, fake detector/recogniser."""
    with tempfile.TemporaryDirectory() as td:
        img = os.path.join(td, "guest.jpg")
        write_img(img, 128)                       # embedding ~ vec(0.502)
        g = make_real_gate(td)
        # frames: the same person (feat close) twice -> accepted
        close = vec(0.50)
        far = np.zeros(128, dtype="float32")
        far[5] = 1.0                               # orthogonal -> unknown

        class Feed(FakeProvider):
            seq = []

            def read(self):
                if self.n < len(Feed.seq):
                    f = Frame(Feed.seq[self.n])
                    self.n += 1
                    return True, f
                time.sleep(0.005)
                return False, None

        Feed.seq = [close, close]
        with Patched(g, known={"GUEST": img}):
            g.known = {"GUEST": img}
            vision._BusFrames = Feed
            ok = vision.scan_for_faces(0.5) == "GUEST"
            Feed.seq = [far] * 6
            refused = vision.scan_for_faces(0.3) is None
            Feed.seq = [close, far, close]
            partial = vision.scan_for_faces(0.3) is None
        return ok and refused and partial


if __name__ == "__main__":
    for label, fn in [
        ("owner over threshold on 2 frames -> owner", t_owner_two_frames),
        ("return value is a plain upper-case str", t_return_is_plain_str),
        ("one matching frame then no face -> not accepted", t_one_frame_then_none),
        ("one matching frame, unknown, match -> streak restarted, refused", t_one_frame_then_unknown),
        ("a single frame alone is never enough", t_single_frame_only),
        ("unknown face -> refused (None)", t_unknown_face),
        ("score just under threshold -> refused", t_just_under_threshold),
        ("score exactly at threshold on 2 frames -> accepted", t_exactly_threshold_accepted),
        ("a lowered gate threshold cannot weaken the floor", t_lowered_gate_threshold_ignored),
        ("alternating names -> never accepted", t_two_names_alternate),
        ("name accepted once it alone reaches the count", t_names_then_one_reaches_count),
        ("only the largest face decides", t_largest_face_only),
        ("identify() exception -> refused", t_identify_fault_refuses),
        ("no identities -> None before touching the camera", t_no_identities),
        ("gate construction fault -> None", t_gate_construction_fault),
        ("on_phase: matching,matching on a confirmed owner", t_phases_owner),
        ("on_phase: matching,scanning on an unknown face", t_phases_unknown),
        ("on_phase: silent when no face", t_phases_no_face),
        ("on_phase exception cannot fail the scan", t_phase_callback_exception_swallowed),
        ("timeout honoured", t_timeout_honoured),
        ("provider released after the scan", t_provider_released),
        ("nothing written to disk by a scan", t_nothing_written),
        ("fallback only for names without a gallery embedding", t_fallback_only_for_missing_names),
        ("fallback cached; recomputed on mtime/size change", t_fallback_cached_and_recomputed),
        ("fallback image with no face skipped, logged once", t_fallback_no_face_skipped_and_logged_once),
        ("fallback writes no files", t_fallback_writes_nothing),
        ("end to end through the real gate + fallback embedding",
         t_end_to_end_real_gate_fallback_login),
    ]:
        check(label, fn)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
