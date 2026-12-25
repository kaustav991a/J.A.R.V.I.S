"""
face_gate.py — Phase G3 owner gate for gesture control (CPU-cheap, ONNX)
========================================================================

Answers three questions from the SAME frames the gesture loop already has
(no second camera, no TensorFlow):

    1. Is the OWNER at the desk?          -> gestures allowed, PC unlocked
    2. Is a STRANGER showing hands?       -> deny gestures + phone alert
    3. Is anyone there at all / moving?   -> absence -> soft lock

Stack: YuNet face detector + SFace face recogniser — both ship inside
opencv(-contrib), tiny ONNX models in models/, a few ms per check on CPU.
Deliberately NOT DeepFace/TF (ambient_vision's stack): that is ~seconds per
verify; the gate must run every second or two inside a 30 fps loop.

Enrolment: enroll_face.py writes models/owner_embeddings.npz (N SFace
embeddings of the owner). Cosine similarity >= 0.363 = same person (the
SFace-standard threshold).

Pure-logic pieces (AbsenceTracker, cosine_best) have no cv2/numpy state and
are unit-tested in test_face_gate.py with a fake clock. Heavy imports stay
inside FaceGate so importing this module costs nothing (ambient_vision
pattern).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

DETECT_MODEL = os.path.join("models", "face_detection_yunet_2023mar.onnx")
RECOG_MODEL = os.path.join("models", "face_recognition_sface_2021dec.onnx")
OWNER_DB = os.path.join("models", "owner_embeddings.npz")
COSINE_THRESHOLD = 0.363  # SFace-standard same-person threshold
# A face that misses the threshold but still scores this high is far more likely
# the owner off-axis than a different person: live, an off-axis owner lands in
# the high 0.2s/low 0.3s while a genuine stranger sits near 0.0-0.1. Such a face
# is still NOT the owner (gestures stay denied) — it is only counted as weaker
# evidence by StrangerConfirmer, so a head turn can't fire an intruder alert.
UNCERTAIN_FLOOR = float(os.getenv("JARVIS_FACE_UNCERTAIN_FLOOR", "0.25"))


def cosine_best(feat, owner_feats) -> float:
    """Best cosine similarity between one embedding and the owner set.
    Pure math (lists or numpy arrays) so the harness can test it without cv2."""
    import math

    def cos(a, b):
        dot = sum(x * y for x, y in zip(a, b))
        na = math.sqrt(sum(x * x for x in a)) or 1e-9
        nb = math.sqrt(sum(x * x for x in b)) or 1e-9
        return dot / (na * nb)

    return max((cos(feat, o) for o in owner_feats), default=-1.0)


@dataclass
class GateResult:
    any_face: bool = False
    owner_present: bool = False
    stranger_present: bool = False   # a face that is NOT the owner
    owner_score: float = -1.0
    faces: int = 0
    face_box: tuple | None = None    # (x, y, w, h) px of the largest face (G5.4 ROI seed)
    top_score: float = -1.0          # best cosine seen this pass, match or not
    uncertain: bool = False          # the non-owner face scored >= UNCERTAIN_FLOOR
    owner_box: tuple | None = None   # (x, y, w, h) px of the face that matched the owner


class StrangerConfirmer:
    """Debounce for "a stranger is at the desk".

    SFace flips the owner to `stranger` for a check or two whenever he is
    slightly off-axis — harmless while unlocked, but once the desk locks a
    single such check used to fire a Telegram snapshot of the owner himself.
    So require EVIDENCE, not one frame: each consecutive stranger check adds
    1.0 (or 0.5 when `uncertain`, i.e. the face scored close to the owner) and
    the stranger is asserted at `needed`. Any check without a stranger clears
    the streak, and so does a gap longer than `window_s` — two sightings a
    minute apart are not one person walking up.

    Pure logic, fake-clock testable; the daemon feeds it once per face check
    (NOT once per camera frame), so `needed` counts checks at the face cadence.
    """

    def __init__(self, needed: float = 3.0, window_s: float = 3.0,
                 uncertain_weight: float = 0.5):
        self.needed = max(1.0, float(needed))
        self.window_s = window_s
        self.uncertain_weight = uncertain_weight
        self.evidence = 0.0
        self.confirmed = False
        self._last_t: float | None = None

    def update(self, stranger_present: bool, t: float,
               uncertain: bool = False, hold: bool = False) -> bool:
        """Feed one face check; returns True while a stranger is confirmed.

        `hold` (SamePosGrace) withholds the verdict but not the evidence, so the
        check on which the grace ends confirms at once."""
        if not stranger_present:
            self.evidence = 0.0
            self.confirmed = False
            self._last_t = t
            return False
        if self._last_t is not None and (t - self._last_t) > self.window_s:
            self.evidence = 0.0          # stale streak — restart from this check
        self.evidence += self.uncertain_weight if uncertain else 1.0
        self._last_t = t
        self.confirmed = self.evidence >= self.needed and not hold
        return self.confirmed

    def reset(self) -> None:
        self.evidence = 0.0
        self.confirmed = False
        self._last_t = None


SAME_POS_GRACE_S = 10.0
SAME_POS_MISSES = 5
SAME_POS_IOU = 0.5      # about a third of a face width sideways, at the same size


def same_pos_grace_s() -> float:
    """`JARVIS_FACE_SAME_POS_GRACE_S`, else 10 s. 0 (or less) = strict 3-miss mode."""
    try:
        return max(0.0, float(os.environ["JARVIS_FACE_SAME_POS_GRACE_S"]))
    except (KeyError, ValueError):
        return SAME_POS_GRACE_S


def _iou(a, b) -> float:
    """Overlap of two (x, y, w, h) boxes, 0..1."""
    ix = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    iy = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return 0.0
    return ix * iy / (a[2] * a[3] + b[2] * b[3] - ix * iy)


class SamePosGrace:
    """Withholds "stranger" while one face stays where the owner's face just was.

    Kaustav's decision, 2026-12-25 (Option A), knowing it trades some security for
    smoother control. Run 004205: three checks failed in 4.5 s while he sat alone
    at the desk, and gesture control was released.

    A real SFace match of a face that is alone in the frame arms it at that face's
    box. From then on a miss is held only while ALL of these are true: exactly one
    face, over the armed box (the box never follows a miss), at most `misses` in a
    row, at most `grace_s` since the match, and the desk is not locked. The first
    check that breaks one of them ends the grace until the next real match.

    It never says "owner": GateResult.owner_present, the owner's last sighting and
    the unlock are not touched, so unlocking still needs a real match.
    """

    def __init__(self, grace_s: float | None = None, misses: int = SAME_POS_MISSES,
                 emit=None):
        self.grace_s = same_pos_grace_s() if grace_s is None else float(grace_s)
        self.misses = int(misses)
        self._emit = emit or (lambda line: print(line, flush=True))
        self._box: tuple | None = None
        self._t = 0.0
        self._n = 0

    def update(self, res: GateResult, t: float, *, fresh: bool = True,
               locked: bool = False) -> bool:
        """Feed one face check; True = this miss is held."""
        why = None
        if locked:
            why = "locked"
        elif not fresh:
            why = "check failed"            # `res` is an old verdict, not the present
        elif res.faces > 1:
            why = "second face"
        elif not res.faces:
            why = "no face"
        if why is None and res.owner_present:
            if self._n:
                self._emit(f"[FACE-GATE] same-position grace: owner matched again "
                           f"after {self._n} missed")
            self._box, self._t, self._n = (res.owner_box if self.grace_s > 0 else None), t, 0
            return False
        if self._box is None:
            return False
        iou = _iou(self._box, res.face_box) if why is None else 0.0
        if why is None and iou < SAME_POS_IOU:
            why = f"face moved (overlap {iou:.2f})"
        if why is None and t - self._t > self.grace_s:
            why = f"{self.grace_s:g} s cap"
        if why is None and self._n >= self.misses:
            why = f"{self.misses}-miss cap"
        if why is not None:
            if self._n:
                self._emit(f"[FACE-GATE] same-position grace over: {why}, after "
                           f"{self._n} missed in {t - self._t:.1f} s")
            self._box, self._n = None, 0
            return False
        self._n += 1
        self._emit(f"[FACE-GATE] same-position grace: miss {self._n}/{self.misses} held, "
                   f"{t - self._t:.1f} s since the match, overlap {iou:.2f}")
        return True


class AbsenceTracker:
    """Owner-away logic with a motion fallback: a turned head loses the face
    but typing/leaning is still motion — only "no face AND no motion for
    absent_after_s" counts as away. Pure logic, fake-clock testable."""

    def __init__(self, absent_after_s: float = 6.0):
        self.absent_after_s = absent_after_s
        self._last_presence_t: float | None = None
        # Has a face - anyone's - actually been seen? The auto-lock is only
        # armed once one has, because clearing the lock requires one.
        self._saw_a_face = False

    def update(self, owner_present: bool, any_face: bool, moving: bool,
               t: float) -> bool:
        """Feed one observation; returns True when the desk counts as absent."""
        if owner_present or any_face or moving:
            self._last_presence_t = t
            if owner_present or any_face:
                self._saw_a_face = True
            return False
        if self._last_presence_t is None:  # never saw anyone yet — not "left"
            return False
        # **Never enter a state whose exit has never been demonstrated.**
        #
        # 2026-08-30: he was away from home. The daemon's phone-camera URLs were
        # unreachable, so it fell back to the built-in webcam pointed at an empty
        # room. No face was ever seen - but `moving` was, because a frame-diff
        # over a real sensor picks up light changes and noise. That armed the
        # tracker, stillness ran out the timer, and the desk soft-locked.
        #
        # The lock's exits are: be RECOGNISED by the camera, or type the code at
        # the keyboard. Both need a person at the desk. So a lock armed by motion
        # alone, with no face ever seen, is a lock nobody present can open - and
        # he ended up powering the machine off at the case.
        #
        # Motion still keeps a session alive (a turned head loses the face while
        # typing continues, which is the whole reason motion is here). It just
        # cannot be the ONLY evidence that there was ever someone to leave.
        if not self._saw_a_face:
            return False
        return (t - self._last_presence_t) >= self.absent_after_s

    def reset(self, t: float | None = None) -> None:
        self._last_presence_t = t


class MotionDetector:
    """Frame-difference motion score on a tiny grayscale image — ~0.1 ms."""

    def __init__(self, threshold: float = 6.0):
        self.threshold = threshold
        self._prev = None
        self.score = 0.0

    def update(self, frame_bgr) -> bool:
        import cv2

        small = cv2.cvtColor(cv2.resize(frame_bgr, (80, 60)), cv2.COLOR_BGR2GRAY)
        if self._prev is None:
            self._prev = small
            self.score = 0.0
            return False
        diff = cv2.absdiff(small, self._prev)
        self._prev = small
        self.score = float(diff.mean())
        return self.score > self.threshold


class FaceGate:
    """YuNet + SFace owner check. Call check(frame) at YOUR cadence (the
    gesture daemon decides per state — this class does one full pass per call)."""

    def __init__(self, detect_model: str = DETECT_MODEL,
                 recog_model: str = RECOG_MODEL,
                 owner_db: str = OWNER_DB,
                 threshold: float = COSINE_THRESHOLD,
                 max_faces: int = 3,
                 uncertain_floor: float = UNCERTAIN_FLOOR,
                 gallery_dir: str | None = None):
        import threading

        self._gallery_dir = gallery_dir or GALLERY_DIR
        self._gallery: dict = {}
        self._gallery_sig = None
        self._models_failed = False
        self._ident_lock = threading.Lock()
        self.threshold = threshold
        self.max_faces = max_faces
        self.uncertain_floor = uncertain_floor
        self._detect_model = detect_model
        self._recog_model = recog_model
        self._owner_db = owner_db
        self._detector = None
        self._recognizer = None
        self._owner_feats = None
        self._size = None
        self.available = None   # None = not initialised yet, then bool
        self.last = GateResult()
        # F-25. `check()` returns the PREVIOUS result on any fault, which means
        # `.last` cannot tell "a fresh pass saw no face" from "the camera is
        # blind and you are reading a verdict from a minute ago". A caller that
        # cannot tell those apart can arm a barrier on a stale reading and then
        # never satisfy the fresh reading needed to lift it — which is exactly
        # how the desk soft-lock trapped the owner at his own desk.
        #
        # This counter advances ONLY on a completed pass. A fault leaves it
        # alone, so a caller can watch it instead of trusting `.last`. A counter
        # rather than a timestamp on purpose: the daemon runs on
        # `time.perf_counter()` and mixing clocks across a module boundary is its
        # own bug.
        self.checks_ok = 0

    # ------------------------------------------------------------------ #

    def _ensure(self) -> bool:
        if self.available is not None:
            return self.available
        try:
            import cv2
            import numpy as np

            if not (os.path.exists(self._detect_model)
                    and os.path.exists(self._recog_model)):
                raise FileNotFoundError(
                    f"face models missing ({self._detect_model} / "
                    f"{self._recog_model}) — run tools to download opencv_zoo "
                    "YuNet + SFace models")
            db = np.load(self._owner_db)
            self._owner_feats = [f for f in db["embeddings"]]
            if not self._owner_feats:
                raise ValueError("owner_embeddings.npz is empty — run enroll_face.py")
            self._detector = cv2.FaceDetectorYN_create(
                self._detect_model, "", (320, 240), 0.7, 0.3, 5000)
            self._recognizer = cv2.FaceRecognizerSF_create(self._recog_model, "")
            self.available = True
        except Exception as e:  # noqa: BLE001 — gate degrades, never crashes the loop
            print(f"[FACE-GATE] unavailable: {e}", flush=True)
            self.available = False
        return self.available

    def check(self, frame_bgr) -> GateResult:
        """One detect+recognise pass. Returns (and caches on .last) the result.
        On any fault returns the previous result — the daemon's absence timer
        handles prolonged blindness."""
        if not self._ensure():
            return self.last
        try:
            import cv2
            import numpy as np

            h, w = frame_bgr.shape[:2]
            if self._size != (w, h):
                self._detector.setInputSize((w, h))
                self._size = (w, h)
            _, faces = self._detector.detect(frame_bgr)
            res = GateResult()
            if faces is not None and len(faces):
                # largest faces first; cap the per-check work
                faces = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
                res.faces = len(faces)
                res.any_face = True
                res.face_box = tuple(float(v) for v in faces[0][:4])  # largest, (x,y,w,h) px
                best_other = -1.0
                scores = []
                for f in faces[: self.max_faces]:
                    aligned = self._recognizer.alignCrop(frame_bgr, f)
                    feat = self._recognizer.feature(aligned).flatten()
                    score = float(max(
                        np.dot(feat, o) / ((np.linalg.norm(feat) or 1e-9)
                                           * (np.linalg.norm(o) or 1e-9))
                        for o in self._owner_feats))
                    res.top_score = max(res.top_score, score)
                    scores.append(score)
                    if score >= self.threshold:
                        if score > res.owner_score:
                            res.owner_box = tuple(float(v) for v in f[:4])
                        res.owner_present = True
                        res.owner_score = max(res.owner_score, score)
                    else:
                        res.stranger_present = True
                        best_other = max(best_other, score)
                # a near-miss face is probably the owner off-axis, not an
                # intruder — still not the owner, but weaker alert evidence.
                res.uncertain = res.stranger_present and best_other >= self.uncertain_floor
                # Run 004205 released control on three misses, and nothing said how
                # near they were. Largest face first, as in `faces`.
                print(f"[FACE-GATE] score={','.join(f'{s:.3f}' for s in scores)} "
                      f"need={self.threshold:.3f} faces={res.faces} "
                      f"{'owner' if res.owner_present else 'miss'}", flush=True)
            self.last = res
            self.checks_ok += 1     # a real verdict — see the note in __init__
            return res
        except Exception as e:  # noqa: BLE001
            print(f"[FACE-GATE] check fault: {e}", flush=True)
            # Deliberately does NOT advance `checks_ok`: the caller is about to
            # be handed a verdict that is not about the present moment, and it
            # must be able to know that.
            return self.last

    # ------------------------------------------------------------------ #
    # WP-3.4 — named identity gallery. Additive: check() above is untouched.

    def _ensure_models(self) -> bool:
        """Load detector + recogniser only (the owner file is optional here:
        a gallery of named people is enough to identify)."""
        if self._detector is not None and self._recognizer is not None:
            return True
        if self._models_failed:
            return False
        try:
            import cv2

            if not (os.path.exists(self._detect_model)
                    and os.path.exists(self._recog_model)):
                raise FileNotFoundError(
                    f"face models missing ({self._detect_model} / {self._recog_model})")
            self._detector = cv2.FaceDetectorYN_create(
                self._detect_model, "", (320, 240), 0.7, 0.3, 5000)
            self._recognizer = cv2.FaceRecognizerSF_create(self._recog_model, "")
            return True
        except Exception as e:  # noqa: BLE001 — identify degrades to "nobody"
            self._models_failed = True
            self._detector = self._recognizer = None
            _log.warn("identify_unavailable", err=str(e))
            return False

    def _identities(self) -> dict:
        """Owner file + gallery, reloaded when a file appears/changes/vanishes."""
        sig = _gallery_signature(self._gallery_dir, self._owner_db)
        if sig != self._gallery_sig:
            self._gallery = load_gallery(self._gallery_dir, self._owner_db)
            self._gallery_sig = sig
        return self._gallery

    def has_identities(self) -> bool:
        try:
            return bool(self._identities())
        except Exception:  # noqa: BLE001
            return False

    def identify(self, frame_bgr) -> list:
        """Every face in the frame -> (name | None, (x, y, w, h) px, score).

        name is None for a face that matches nobody enrolled (or when there is
        no gallery at all). Never raises."""
        try:
            if not self._ensure_models():
                return []
            import numpy as np

            identities = self._identities()
            out = []
            with self._ident_lock:
                h, w = frame_bgr.shape[:2]
                if self._size != (w, h):
                    self._detector.setInputSize((w, h))
                    self._size = (w, h)
                _, faces = self._detector.detect(frame_bgr)
                if faces is None or not len(faces):
                    return []
                faces = sorted(faces, key=lambda f: f[2] * f[3], reverse=True)
                for f in faces[: self.max_faces]:
                    box = tuple(float(v) for v in f[:4])
                    best_name, best = None, -1.0
                    if identities:
                        feat = self._recognizer.feature(
                            self._recognizer.alignCrop(frame_bgr, f)).flatten()
                        nf = np.linalg.norm(feat) or 1e-9
                        for name, feats in identities.items():
                            for o in feats:
                                s = float(np.dot(feat, o) / (nf * (np.linalg.norm(o) or 1e-9)))
                                if s > best:
                                    best, best_name = s, name
                    out.append((best_name if best >= self.threshold else None, box, best))
            return out
        except Exception as e:  # noqa: BLE001
            _log.warn("identify_fault", err=str(e))
            return []


# --------------------------------------------------------------------------- #
# WP-3.4 — gallery on disk: models/identities/<NAME>.npz under BACKEND_DIR.

import re as _re

from modules.config import BACKEND_DIR
from modules.jlog import get_logger as _get_logger

_log = _get_logger("FACE-GATE")

GALLERY_DIR = os.path.join(str(BACKEND_DIR), "models", "identities")
_NAME_RE = _re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")


def valid_identity_name(name) -> bool:
    """A name safe to use as a file stem: no separators, dots or traversal."""
    return isinstance(name, str) and bool(_NAME_RE.fullmatch(name))


def gallery_path(name: str, gallery_dir: str | None = None) -> str:
    if not valid_identity_name(name):
        raise ValueError(f"invalid identity name: {name!r}")
    return os.path.join(gallery_dir or GALLERY_DIR, name.upper() + ".npz")


def _gallery_signature(gallery_dir: str, owner_db: str) -> tuple:
    sig = []
    try:
        names = sorted(os.listdir(gallery_dir)) if os.path.isdir(gallery_dir) else []
    except OSError:
        names = []
    paths = [owner_db] + [os.path.join(gallery_dir, n) for n in names
                          if n.lower().endswith(".npz")]
    for p in paths:
        try:
            st = os.stat(p)
            sig.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((p, None, None))
    return tuple(sig)


def _read_embeddings(path: str):
    """List of embedding vectors from one .npz, or None (logged) if unusable."""
    try:
        import numpy as np

        with np.load(path, allow_pickle=False) as db:
            emb = np.asarray(db["embeddings"], dtype="float32")
            if emb.ndim != 2 or emb.shape[0] == 0 or not np.isfinite(emb).all():
                raise ValueError(f"bad embeddings shape {emb.shape}")
            name = str(db["name"]) if "name" in db.files else ""
        return name, [row for row in emb]
    except Exception as e:  # noqa: BLE001 — a bad file is skipped, never fatal
        _log.warn("gallery_skip", file=os.path.basename(path), err=str(e))
        return None


def load_gallery(gallery_dir: str | None = None, owner_db: str | None = None) -> dict:
    """{NAME: [embedding, ...]} from the owner file plus every gallery file.

    Missing directory/file -> empty contribution. Corrupt file -> logged and
    skipped. Never raises. A gallery file for the owner's name merges with it."""
    gallery_dir = gallery_dir or GALLERY_DIR
    out: dict = {}
    if owner_db and os.path.isfile(owner_db):
        got = _read_embeddings(owner_db)
        if got is not None:
            out.setdefault((got[0] or "OWNER").upper(), []).extend(got[1])
    try:
        files = sorted(os.listdir(gallery_dir)) if os.path.isdir(gallery_dir) else []
    except OSError as e:
        _log.warn("gallery_dir_unreadable", err=str(e))
        files = []
    for fn in files:
        if not fn.lower().endswith(".npz"):
            continue
        stem = fn[:-4]
        if not valid_identity_name(stem):
            _log.warn("gallery_skip", file=fn, err="invalid name")
            continue
        got = _read_embeddings(os.path.join(gallery_dir, fn))
        if got is not None:
            out.setdefault(stem.upper(), []).extend(got[1])
    return out


_shared_gate = None
_shared_gate_lock = None


def _get_shared_gate() -> "FaceGate":
    """Process-wide gate for identify() callers (ambient vision). Separate from
    the gesture daemon's own FaceGate, so the two never share a detector."""
    global _shared_gate, _shared_gate_lock
    import threading

    if _shared_gate_lock is None:
        _shared_gate_lock = threading.Lock()
    with _shared_gate_lock:
        if _shared_gate is None:
            _shared_gate = FaceGate(
                detect_model=os.path.join(str(BACKEND_DIR), DETECT_MODEL),
                recog_model=os.path.join(str(BACKEND_DIR), RECOG_MODEL),
                owner_db=os.path.join(str(BACKEND_DIR), OWNER_DB))
        return _shared_gate


def identify(frame_bgr) -> list:
    """Module-level convenience: list[(name | None, (x, y, w, h) px, score)]."""
    return _get_shared_gate().identify(frame_bgr)


def has_identities() -> bool:
    return _get_shared_gate().has_identities()
