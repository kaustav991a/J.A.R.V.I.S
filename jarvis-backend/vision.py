
# A log character must not be able to abort an operation:
# vision has its own __main__ for camera checks. See modules/utf8_stdout.py.
import modules.utf8_stdout  # noqa: F401,E402
import cv2
import os
import time

# HISTORY. The login scan used to verify with a TF-backed face library
# (~295 MB measured). It was made lazy on 2026-11-14 and that did not help: every
# wake scans, so the RAM was only saved until the FIRST wake, and the 5.35 s
# import then landed on that first face scan (GIL stalls during the
# FaceAuthOverlay animation). Lazy only moved the cost. On 2026-11-14, with the
# owner's explicit sign-off, the login scan moved to the ONNX `face_gate`
# (YuNet + SFace, as ambient_vision did in WP-3.4) and the old library is gone
# from this file entirely: nothing heavy imports here, no temp frame is written.
# Fail-closed by design: an unavailable model, an unknown face, a score under the
# gate threshold or a single-frame match all return "no match".

_CONFIRMATIONS = 2          # consecutive frames that must agree on one name
_MIN_INFER_INTERVAL_S = 0.12  # throttle between recognition passes (CPU, and keeps
#                             the confirming frames genuinely distinct)

# =========================
# LOAD KNOWN IDENTITIES
# =========================
def get_known_identities(known_faces_dir="known_faces"):
    identities = {}

    if not os.path.exists(known_faces_dir):
        os.makedirs(known_faces_dir)
        print(f"[VISION] Created {known_faces_dir}/ directory. Add images.")
        return identities

    for filename in os.listdir(known_faces_dir):
        if filename.lower().endswith((".jpg", ".jpeg", ".png")):
            name = os.path.splitext(filename)[0].upper()
            identities[name] = os.path.join(known_faces_dir, filename)

    return identities


# =========================
# LOGIN IDENTIFIER (ONNX face_gate)
# =========================
_LOGIN_GATE = None
_LOGIN_GATE_LOCK = None
_NOFACE_LOGGED: set = set()


def _build_login_gate():
    """A FaceGate whose identity set = gallery + owner file, PLUS an in-memory
    fallback for names that only exist as a known_faces/ image.

    Heavy imports (face_gate/numpy/cv2 models) happen here, at first scan — never
    at `import vision`. Nothing is written to models/ or anywhere else."""
    import threading

    from modules import face_gate
    from modules.config import BACKEND_DIR
    from modules.jlog import get_logger

    log = get_logger("VISION")

    class _LoginGate(face_gate.FaceGate):
        def __init__(self):
            super().__init__(
                detect_model=os.path.join(str(BACKEND_DIR), face_gate.DETECT_MODEL),
                recog_model=os.path.join(str(BACKEND_DIR), face_gate.RECOG_MODEL),
                owner_db=os.path.join(str(BACKEND_DIR), face_gate.OWNER_DB))
            self.known: dict = {}            # {NAME: image path}, set per scan
            self._fb_cache: dict = {}        # path -> ((mtime_ns, size), [emb])
            self._fb_lock = threading.Lock()

        def _fallback_embeddings(self, path):
            try:
                st = os.stat(path)
                sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                return []
            hit = self._fb_cache.get(path)
            if hit is not None and hit[0] == sig:
                return hit[1]
            feats = []
            try:
                import cv2
                img = cv2.imread(path)
                if img is not None and self._ensure_models():
                    with self._ident_lock:
                        h, w = img.shape[:2]
                        self._detector.setInputSize((w, h))
                        self._size = None    # identify() must re-size for frames
                        _, faces = self._detector.detect(img)
                        if faces is not None and len(faces):
                            f = max(faces, key=lambda r: r[2] * r[3])
                            feats = [self._recognizer.feature(
                                self._recognizer.alignCrop(img, f)).flatten()]
            except Exception as e:  # noqa: BLE001 — an unusable image adds nothing
                log.warn("known_face_unusable", file=os.path.basename(path), err=str(e))
                feats = []
            if not feats and (path, sig) not in _NOFACE_LOGGED:
                _NOFACE_LOGGED.add((path, sig))
                log.warn("known_face_no_face", file=os.path.basename(path))
            self._fb_cache[path] = (sig, feats)
            return feats

        def _identities(self):
            base = dict(super()._identities())
            with self._fb_lock:
                for name, path in self.known.items():
                    if name.upper() in base:
                        continue             # a gallery/owner embedding wins
                    feats = self._fallback_embeddings(path)
                    if feats:
                        base[name.upper()] = feats
            return base

    return _LoginGate()


def _get_login_identifier(known: dict):
    """Process-wide login gate, told which known_faces/ images exist this scan.
    Returns an object with identify(frame), has_identities() and .threshold."""
    global _LOGIN_GATE, _LOGIN_GATE_LOCK
    import threading

    if _LOGIN_GATE_LOCK is None:
        _LOGIN_GATE_LOCK = threading.Lock()
    with _LOGIN_GATE_LOCK:
        if _LOGIN_GATE is None:
            _LOGIN_GATE = _build_login_gate()
        _LOGIN_GATE.known = dict(known)
        return _LOGIN_GATE


def _accept_threshold(gate) -> float:
    """The score a face must clear. Never below the gate's SFace standard, even if
    someone lowers the gate's own threshold."""
    from modules.face_gate import COSINE_THRESHOLD
    try:
        return max(float(getattr(gate, "threshold", COSINE_THRESHOLD)), COSINE_THRESHOLD)
    except (TypeError, ValueError):
        return COSINE_THRESHOLD


def _largest_face_verdict(gate, frame, threshold):
    """-> (box|None, name|None) for the LARGEST face in the frame. name is set only
    when that face's score clears `threshold`. Anything odd -> (box, None)."""
    try:
        faces = gate.identify(frame)
    except Exception as e:  # noqa: BLE001 — never accept on a fault
        print(f"[VISION] identify fault: {e}")
        return None, None
    if not faces:
        return None, None
    name, box, score = faces[0]   # identify() sorts largest-first
    try:
        ok = bool(name) and float(score) >= threshold
    except (TypeError, ValueError):
        ok = False
    return box, (str(name).upper() if ok else None)


# =========================
# FRAME SOURCES
# =========================
# Two ways to get frames, one `.read()` contract, so the scan loop below doesn't
# branch: either the shared bus (the gesture daemon owns the camera) or our own
# capture (nobody does). See modules/frame_bus.py for why sharing is mandatory.

class _BusFrames:
    """Frames off the shared bus — never opens a camera."""

    def __init__(self, poll_s: float = 0.02):
        from modules import frame_bus
        self._bus = frame_bus
        self._seq = 0          # only ever consume frames we haven't seen
        self._poll_s = poll_s

    def read(self):
        # If the frames come from the HUD's on-demand owner, this scan is a
        # viewer too: keep that owner from idling out mid-scan.
        try:
            from modules import camera_owner
            camera_owner.touch()
        except Exception:  # noqa: BLE001
            pass
        got = self._bus.latest(after_seq=self._seq)
        if got is None:
            # no NEW frame yet (or the owner went away). Sleep briefly so the
            # 10s scan window isn't burned spinning on a slow publisher — the
            # daemon drops to ~2fps when the desk is locked.
            time.sleep(self._poll_s)
            return False, None
        frame, self._seq = got
        return True, frame

    def release(self):
        pass               # we never owned the camera, nothing to hand back


class _CapFrames:
    """Frames from a capture this scan opened itself.

    It PUBLISHES what it reads: owning the camera makes this scan the bus owner
    for its duration, so anything else that wants frames (the HUD's live
    face-auth feed, ambient vision) reads them here instead of opening a second
    capture the phone stream can't serve. Symmetric with gesture_daemon.
    """

    def __init__(self, cap, source: str | None = None):
        self._cap = cap
        self._source = source
        self._open = True

    def holds_device(self) -> bool:
        return self._open

    def read(self):
        ret, frame = self._cap.read()
        if ret and frame is not None:
            from modules import frame_bus
            frame_bus.publish(frame, source=self._source)
        return ret, frame

    def release(self):
        try:
            self._cap.release()
        except Exception:
            pass
        self._open = False
        # we were the owner — don't leave readers thinking a camera is live.
        # (If the gesture daemon started mid-scan it re-publishes within a frame,
        # so clearing here can only ever cost one frame of staleness.)
        from modules import frame_bus
        frame_bus.clear()


# =========================
# MAIN SCAN FUNCTION
# =========================
def scan_for_faces(timeout=10, on_phase=None):
    """Scan the shared camera for a known face.

    `on_phase(stage, box=None, frame_size=None)` is an OPTIONAL progress callback
    (G6.1): it fires with "matching" + the pixel face box the moment the
    ONNX face gate finds a face and recognition starts, and with "scanning" again
    if that face fails to match and the loop keeps looking. It exists so the
    FaceAuthOverlay can show the real phases instead of a self-timed animation.
    Called from THIS thread (the scan runs in to_thread), so the callback must be
    thread-safe — main.py routes it through socket_manager.schedule_ui_update.
    Any exception it raises is swallowed: progress reporting must never be able
    to fail an authentication.
    """

    def phase(stage, box=None, frame_size=None):
        if on_phase is None:
            return
        try:
            on_phase(stage, box=box, frame_size=frame_size)
        except Exception as e:      # noqa: BLE001 — never fail auth over a UI frame
            print(f"[VISION] on_phase({stage}) failed: {e}")

    identities = get_known_identities()
    try:
        gate = _get_login_identifier(identities)
        # gallery + owner file + usable known_faces/ fallback, all in one answer
        have_ids = bool(gate.has_identities())
    except Exception as e:  # noqa: BLE001 — cannot identify anyone -> refuse
        print(f"[VISION] face gate unavailable: {e}")
        gate, have_ids = None, False
    if not have_ids:
        print("[VISION] No known faces found.")
        return None
    threshold = _accept_threshold(gate)

    print("[VISION] Connecting to Camera...")
    from modules import stall_monitor
    stall_monitor.mark("face scan: camera open")

    # Camera source resolves EXACTLY like the gesture stack (JARVIS_CAM_SOURCES
    # priority list, legacy JARVIS_CAM fallback). This was a hardcoded
    # 192.168.0.106:8080 — a third phone IP that drifted stale, so every face
    # scan bailed with "Camera unreachable" even while the gesture daemon was
    # streaming fine from a different address. open_first_available keeps the
    # fast-fail property the old urllib ping was there for (TCP probe per URL,
    # ~1.5 s, never lets cv2 hang) and additionally frame-validates, so a
    # connected-but-stalled stream is skipped instead of scanned blindly.
    from modules.gesture_camera import (CameraError, open_first_available,
                                        parse_sources)

    # PREFER THE SHARED BUS. If the gesture daemon already owns the camera, read
    # its frames instead of opening a second capture: doing that killed the
    # daemon's stream outright ("camera stream died (30 consecutive read
    # failures)", measured 2026-07-25), and since face-auth runs at every wake it
    # dropped gesture control precisely when the owner walked up. Only when no
    # owner is publishing (daemon off, JARVIS_GESTURE=0, camera still coming up)
    # do we open our own.
    from modules import camera_owner, frame_bus

    # ONE opener at a time. Desk 2026-11-15 12:19: the HUD's face-auth overlay
    # asked for the live feed at the same instant this scan started, the HUD's
    # on-demand owner and this scan both opened index 0, and BOTH were told
    # "no device present" - a USB webcam serves one open at a time. The scan was
    # skipped and he had to sign in by voice. Whoever takes OPEN_LOCK second
    # finds the bus live and reads it instead.
    #
    # The wait for that lock is bounded (camera_owner.OPEN_LOCK_TIMEOUT_S): a
    # wedged opener must not hold a login scan without limit. Review 2026-12-19.
    provider = None
    _open_error = None
    _wait_s = 3.0
    with camera_owner.open_lock() as acquired:
        if not acquired:
            _open_error = CameraError("busy", "another opener held the camera open lock too long")
        elif frame_bus.active():
            provider = _BusFrames()
            print(f"[VISION] camera source: {frame_bus.source()} (shared)")
        elif (_holder := camera_owner.holder()) is not None:
            # Someone has the device open (the gesture daemon, or the perception
            # process) and no picture is coming right now: wait for their frames
            # below, long enough for a stalled camera to be opened again, rather
            # than putting a second capture on it.
            _open_error = CameraError("busy", f"{_holder} owns the camera")
            _wait_s = max(_wait_s, min(float(timeout), 8.0))
        else:
            sources = parse_sources(os.getenv("JARVIS_CAM_SOURCES"), os.getenv("JARVIS_CAM"))
            try:
                cap, chosen = open_first_available(sources, probe_timeout=1.5)
            except CameraError as e:
                _open_error = e
            else:
                provider = _CapFrames(cap, source=str(chosen))
                camera_owner.hold("the face scan", provider.holds_device)
                # publish one frame BEFORE letting go of the lock, so the next
                # opener sees an owner rather than an empty bus
                try:
                    provider.read()
                except Exception:
                    # hand the device back while we still hold the lock, so the
                    # next opener finds it free rather than leaked to this frame
                    provider.release()
                    raise
                print(f"[VISION] camera source: {chosen}")
    if provider is None:
        # Our open failed. If someone else got the device, their frames will do.
        _deadline = time.time() + _wait_s
        while time.time() < _deadline and not frame_bus.active():
            time.sleep(0.05)
        if not frame_bus.active():
            print(f"[VISION] Camera unreachable, skipping facial scan. "
                  f"[{_open_error.kind}] {_open_error}")
            return None
        provider = _BusFrames()
        print(f"[VISION] camera source: {frame_bus.source()} (shared)")

    start_time = time.time()
    detected_name = None
    matching_reported = False

    # Multi-frame confirmation: the SAME name must win on _CONFIRMATIONS
    # consecutive recognition passes. Any pass that sees no face, an unknown face,
    # a score under the threshold or a different name restarts the streak.
    streak_name = None
    streak = 0
    last_infer = 0.0

    print("[VISION] Scanning...")

    # Whatever happens in the loop, the device goes back: a fault in recognition
    # used to leave the capture open until garbage collection. Review 2026-12-19.
    try:
        while time.time() - start_time < timeout:
            ret, frame = provider.read()
            if not ret:
                continue

            # throttle the recognition pass (frames in between are simply skipped
            # and do not touch the streak)
            now = time.monotonic()
            if now - last_infer < _MIN_INFER_INTERVAL_S:
                continue
            last_infer = now

            box, name = _largest_face_verdict(gate, frame, threshold)

            if box is not None:
                print("[VISION] Face detected")
                matching_reported = True
                try:
                    x, y, w, h = (int(v) for v in box)
                    # real "matching" phase: a face IS on camera and recognition
                    # is running. The overlay lifts off its idle scan loop here.
                    phase("matching", box=(x, y, w, h),
                          frame_size=(frame.shape[1], frame.shape[0]))
                except Exception as e:  # noqa: BLE001 — UI only
                    print(f"[VISION] matching phase skipped: {e}")
                print("[VISION] Verifying...")

            if name is None:
                streak_name, streak = None, 0
                # a face was there but nobody we know — back to searching, so the
                # overlay doesn't sit on "matching" for the rest of the window.
                if box is not None and matching_reported:
                    matching_reported = False
                    phase("scanning")
                continue

            if name == streak_name:
                streak += 1
            else:
                streak_name, streak = name, 1
            if streak >= _CONFIRMATIONS:
                detected_name = name
                print(f"[VISION] ✅ MATCH: {detected_name}")
                break
    finally:
        stall_monitor.mark("face scan: releasing the camera")
        provider.release()
    cv2.destroyAllWindows()
    stall_monitor.mark(f"face scan: verdict ({'match' if detected_name else 'no match'})")

    if detected_name:
        return detected_name
    else:
        print("[VISION] ❌ No match")
        return None


# =========================
# TEST
# =========================
if __name__ == "__main__":
    scan_for_faces(timeout=15)