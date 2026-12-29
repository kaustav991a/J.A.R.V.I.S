"""
Ambient vision daemon — shared optical cache has **no heavy imports** so brain /
background_monitor / pytest can load without YOLO, ONNX or OpenCV.
Vision stacks (cv2, ultralytics, the ONNX face models) load lazily inside the
daemon tick.

WP-3.4: the daemon is a `SensorDaemon` (demand tiers, throttle, heartbeat,
backoff). Frames come from `modules.frame_bus`; persons from YOLOv8n; identity
from `modules.face_gate.identify` (YuNet + SFace, ONNX). The TensorFlow verify
path, the cropped-photo scratch file and the emotion model are gone: nothing is
written to disk.
Presence changes and detections are published as events, on transitions only.
"""
import datetime
import threading
import time
import os

from modules.contracts import (
    DemandTier, Detection, Ev, Priority, SensorDaemon, Source,
    VisionDetectionsPayload, VisionPresencePayload, make_event,
)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default

# Camera (IP Webcam) endpoints — env-overridable so the IP can change without code edits.
# CAMERA_URL is the MJPEG video stream; CAMERA_BASE is the lightweight reachability ping.


def _default_camera_url() -> str:
    """First stream URL of the SHARED camera priority list.

    ambient_vision, gesture_daemon and vision.scan_for_faces must follow the same
    phone address; each used to carry its own hardcoded IP and they drifted apart
    (this one and vision.py both pointed at a 192.168.0.106 that no longer
    existed). Parsed by hand rather than via gesture_camera.parse_sources because
    this module deliberately has NO heavy imports (that one pulls in cv2).
    Device indices are skipped — an int index is meaningless as a URL.
    """
    raw = os.getenv("JARVIS_CAM_SOURCES") or os.getenv("JARVIS_CAM") or ""
    for part in raw.split(","):
        s = part.strip()
        if s and not s.isdigit():
            return s
    return "http://192.168.0.106:8080/video"


CAMERA_URL  = os.getenv("JARVIS_CAMERA_URL") or _default_camera_url()
CAMERA_BASE = os.getenv("JARVIS_CAMERA_BASE", CAMERA_URL.rsplit("/", 1)[0])

# --- SHARED CACHE ---
# Readers (`brain`, `background_monitor`, `context_state`, /api/vision/state) hold
# THIS dict object (`from ambient_vision import shared_optical_cache`), so it is
# never rebound: the daemon builds a complete new content dict and swaps it in
# with one `dict.update` (see `_swap_cache`).
shared_optical_cache = {
    "objects_in_view": set(),
    "people_in_view": set(),
    "dominant_emotion": "neutral",
    "last_updated": 0,
    "camera_active": False,
    "last_person_seen_time": 0,
    "user_absent": False,
    "intruder_detected": False,
    "last_known_user": None,
    # --- HUD optical-feed overlay (the browser pulls the raw MJPEG itself; these
    #     let it draw JARVIS's detection boxes on top, scaled to the displayed video).
    "detections": [],   # list of {label, box:[x1,y1,x2,y2], conf, identity?}
    "frame_w": 0,       # native width of the analysed frame (box coords are in this space)
    "frame_h": 0,
    "camera_url": CAMERA_URL,  # where the HUD should pull the live stream from
    # Set when the daemon loop has given up. Readers use `vision_is_fresh()`
    # rather than this directly — a thread that DIED cannot set anything.
    "daemon_error": None,
}
_CACHE_LOCK = threading.Lock()


def _swap_cache(new: dict) -> None:
    """Replace the cache content in ONE step. `new` is a full dict (every key),
    so a single `dict.update` — atomic under the GIL — leaves readers holding the
    module object seeing either the old reading or the new one, never a mix.
    The lock only serialises writers."""
    with _CACHE_LOCK:
        shared_optical_cache.update(new)


#: How old a reading may be and still be treated as "what JARVIS can see".
#: Three times the base interval: one missed cycle is a hiccup, three is a
#: stopped daemon. Review batch 5 — see `vision_is_fresh`.
MAX_CACHE_AGE_S = 20.0

#: Consecutive failed ticks before the daemon declares itself dead.
MAX_PASS_FAILURES = 5

#: A person box with no detectable face. Present, but no evidence of who: it
#: never counts toward the intruder flag (WP-4.8 run 214046).
FACE_NOT_VISIBLE = "Face Not Visible"


def vision_is_fresh(max_age: float = MAX_CACHE_AGE_S) -> bool:
    """Is the optical cache CURRENT, rather than merely populated?

    Review batch 5, 2026-08-16. `camera_active` is a flag the daemon sets when
    it last managed to reach the camera — and nothing ever un-sets it, because
    the code that would is inside the loop that stopped running. So a daemon
    that died left `camera_active: True` and a frozen `people_in_view` behind
    it, and `brain.build_dynamic_prompt` went on injecting

        AMBIENT VISUAL CONTEXT ... People detected: KAUSTAV

    into every prompt from a frame taken hours earlier, with the instruction
    "if asked 'what do you see?' — use this data directly". JARVIS describing a
    room he cannot see is the F-16 class of failure arriving through the
    sensors instead of through the model.

    A timestamp cannot lie the same way: `last_updated` only moves when a frame
    was actually analysed.
    """
    if not shared_optical_cache.get("camera_active"):
        return False
    last = shared_optical_cache.get("last_updated") or 0
    if not last:
        return False
    return (time.time() - last) <= max_age


def _noop_publish(_evt) -> None:
    return None


class AmbientVisionDaemon(SensorDaemon):
    name = "ambient_vision"

    def __init__(self, camera_url=CAMERA_URL, interval=6.0, publish=None, *,
                 detector=None, identifier=None, has_identities=None,
                 grab=None, check_camera=None, clock=None, wall=None):
        kwargs = {"clock": clock} if clock is not None else {}
        super().__init__(publish or _noop_publish, **kwargs)
        self.camera_url = camera_url
        self.interval = interval
        self.base_interval = interval
        self.idle_interval = 10.0
        # While he is away (user_absent) the empty room is watched for his
        # return every 2 s, not every 10 s. WP-4.8 run 000541, Step 10: the
        # return greeting came ~10 s after he sat down.
        self.away_interval = _env_float("JARVIS_AWAY_POLL_S", 2.0)
        self.no_person_streak = 0
        self.intruder_streak = 0
        # §2.6 presence row: IDLE 15 s, WATCH 6 s (today's cadence), ACTIVE 2 s.
        # WATCH follows `interval` so the old constructor argument still paces it.
        self.TIER_FPS = {
            DemandTier.OFF: 0.0,
            DemandTier.IDLE: 1.0 / 15.0,
            DemandTier.WATCH: 1.0 / max(interval, 0.001),
            DemandTier.ACTIVE: 1.0 / 2.0,
        }
        self._tier = DemandTier.WATCH      # intruder detection was always-on
        self.model = None                  # lazy YOLO
        self._yolo_failed = False
        self._detector = detector          # callable(frame) -> [(label, (x1,y1,x2,y2), conf)]
        self._identifier = identifier      # callable(frame) -> [(name|None, (x,y,w,h), score)]
        self._has_identities = has_identities
        self._grab_override = grab
        self._check_override = check_camera
        self._wall = wall or time.time
        self._consecutive_failures = 0
        # presence transition state (events fire on change only)
        self._present = None               # None = nothing seen yet
        self._left_t = None
        self._last_identity = None
        self._return_away = None           # away_s of a return not yet named
        self._cam_ok = True
        self._intruder_pub = False

    # ── lifecycle ──────────────────────────────────────────────────────────
    @property
    def thread(self):
        """main.py's supervisor asks `ambient_vision_daemon.thread.is_alive()`."""
        return self._thread

    def set_publish(self, publish) -> None:
        """Wire the event bus after construction (the singleton is built at import)."""
        self._publish = publish or _noop_publish

    def start(self) -> None:
        """Idempotent; restarts the thread if a previous one died (the base owns
        that — a dead thread is judged by the thread, never by a flag)."""
        _swap_cache({**shared_optical_cache, "daemon_error": None})
        self._consecutive_failures = 0
        super().start()
        print("[AMBIENT VISION] Daemon started in background.", flush=True)

    def _setup(self) -> None:
        pass            # everything heavy loads lazily inside the tick

    def _teardown(self) -> None:
        pass

    def _target_fps(self) -> float:
        fps = super()._target_fps()
        if fps > 0 and self._tier == DemandTier.WATCH and self.no_person_streak >= 3:
            if shared_optical_cache.get("user_absent") and self.away_interval > 0:
                # He is away: watch for his return every away_interval s.
                return self._throttle / self.away_interval
            # An empty room is polled more slowly, as before.
            if self.idle_interval > self.base_interval:
                fps = min(fps, self._throttle / self.idle_interval)
        return fps

    # ── frame + model access ───────────────────────────────────────────────
    def _ensure_yolo(self):
        if self._yolo_failed:
            return None
        if self.model is None:
            try:
                from modules import boot_disk
                with boot_disk.turn("room camera"):
                    from ultralytics import YOLO

                    print("[AMBIENT VISION] Loading YOLOv8n...", flush=True)
                    self.model = YOLO("yolov8n.pt")
            except Exception as e:
                print(f"[AMBIENT VISION] Error loading YOLO: {e}")
                self._yolo_failed = True
                self.model = False
                return None
        return self.model if self.model is not False else None

    def _yolo_detect(self, frame):
        model = self._ensure_yolo()
        out = []
        if not model:
            return out
        results = model.predict(source=frame, imgsz=320, conf=0.4, verbose=False)
        if len(results) > 0:
            for box in results[0].boxes:
                label = model.names[int(box.cls[0])]
                x1, y1, x2, y2 = map(int, box.xyxy[0])
                out.append((label, (x1, y1, x2, y2), float(box.conf[0])))
        return out

    def _identify(self, frame):
        if self._identifier is not None:
            return self._identifier(frame)
        from modules import face_gate
        return face_gate.identify(frame)

    def _identities_exist(self) -> bool:
        if self._has_identities is not None:
            return bool(self._has_identities())
        if self._identifier is not None:
            return True
        from modules import face_gate
        return face_gate.has_identities()

    def _check_camera(self):
        if self._check_override is not None:
            return self._check_override()
        # If the gesture daemon is publishing, the camera is provably alive and
        # this HTTP ping is both redundant and a second connection to the phone.
        from modules import frame_bus

        if frame_bus.active():
            return True
        try:
            import urllib.request

            urllib.request.urlopen(CAMERA_BASE, timeout=1.0)
            return True
        except Exception:
            return False

    def _grab_frame(self):
        """One frame, preferring the shared bus over opening our own capture.

        This used to build a fresh VideoCapture every interval — a third reader
        on a phone MJPEG stream that only reliably serves one, which is what
        killed the gesture daemon mid-session. Falls back to its own capture only
        when no owner is publishing (gesture daemon off / JARVIS_GESTURE=0).
        """
        if self._grab_override is not None:
            return self._grab_override()
        from modules import frame_bus

        got = frame_bus.latest()
        if got is not None:
            return got[0]
        from modules import camera_owner

        if camera_owner.holder() is not None:
            return None             # someone has it open; their frames come via the bus
        import cv2

        # One opener at a time (review 2026-12-19): this momentary capture used to
        # take no lock, so it raced the gesture daemon, the login scan and the HUD
        # owner. A short wait only - it is a 6 s background tick, and skipping one
        # costs nothing.
        with camera_owner.open_lock(timeout_s=0.5) as acquired:
            if not acquired:
                return None
            got = frame_bus.latest()            # someone published while we waited
            if got is not None:
                return got[0]
            if camera_owner.holder() is not None:       # ...or opened it
                return None
            cap = cv2.VideoCapture(self.camera_url)
            try:
                if not cap.isOpened():
                    return None
                ret, frame = cap.read()
                if not ret or frame is None:
                    return None
                # We just became the (momentary) camera owner, so publish what we
                # took - BEFORE letting go of the lock: a reader that arrives in the
                # next 1.5 s gets this frame instead of opening yet another capture.
                # The HUD panel reads the bus too, so this is also what keeps a
                # picture on screen when the gesture daemon is off.
                frame_bus.publish(frame, source=self.camera_url)
                return frame
            finally:
                cap.release()

    # ── one tick ───────────────────────────────────────────────────────────
    def _tick(self) -> None:
        """One analysis cycle. Raises freely — the SensorDaemon base owns pacing,
        backoff and the stand-down; this wrapper only keeps the cache honest."""
        try:
            self._analyse()
        except Exception as exc:  # noqa: BLE001 — re-raised for the base
            self._consecutive_failures += 1
            print(f"[AMBIENT VISION] pass failed ({self._consecutive_failures}): {exc}",
                  flush=True)
            # Nothing was analysed, so nothing in the cache is current.
            # Saying "I see nobody" is wrong too — say "I cannot see".
            new = dict(shared_optical_cache)
            new["camera_active"] = False
            new["detections"] = []
            if self._consecutive_failures >= MAX_PASS_FAILURES:
                new["daemon_error"] = str(exc)
                print("[AMBIENT VISION] five consecutive failures — standing down. "
                      "Optical context is now reported as OFFLINE rather than stale.",
                      flush=True)
            _swap_cache(new)
            raise
        else:
            self._consecutive_failures = 0

    def _emit(self, ev, payload, priority=Priority.AMBIENT) -> None:
        try:
            self._publish(make_event(ev, Source.VISION, payload, priority=priority))
        except Exception as exc:  # noqa: BLE001 — a dead bus must not blind the sensor
            print(f"[AMBIENT VISION] publish failed: {exc}", flush=True)

    def _analyse(self) -> None:
        now_c = self._clock()
        cur = dict(shared_optical_cache)

        if not self._check_camera():
            cur.update(camera_active=False, objects_in_view=set(),
                       people_in_view=set(), detections=[])
            _swap_cache(cur)
            if self._cam_ok:
                self._cam_ok = False
                self._emit(Ev.VISION_PRESENCE, VisionPresencePayload(event="lost_camera"))
            return
        self._cam_ok = True

        frame = self._grab_frame()
        if frame is None:
            cur["camera_active"] = True
            _swap_cache(cur)
            return

        fh, fw = frame.shape[:2]
        raw = (self._detector or self._yolo_detect)(frame)
        detected_objects = set()
        detections = []
        person_dets = []
        for label, (x1, y1, x2, y2), conf in raw:
            detected_objects.add(label)
            det = {"label": label, "box": [int(x1), int(y1), int(x2), int(y2)],
                   "conf": round(float(conf), 2)}
            detections.append(det)
            if label == "person":
                person_dets.append(det)

        detected_people = set()
        faceless_people = 0
        best_score = 0.0
        if self._identities_exist():
            faces = self._identify(frame) or []
            assigned = {}                      # id(person det) -> (name|None, score)
            for name, (fx, fy, fw_, fh_), score in faces:
                cx, cy = fx + fw_ / 2.0, fy + fh_ / 2.0
                host = next((d for d in person_dets
                             if d["box"][0] <= cx <= d["box"][2]
                             and d["box"][1] <= cy <= d["box"][3]), None)
                if host is None:
                    if name is None:
                        continue               # a face with no body and no name: not evidence
                    host = {"label": "person",
                            "box": [int(fx), int(fy), int(fx + fw_), int(fy + fh_)],
                            "conf": round(max(0.0, min(1.0, float(score))), 2)}
                    detections.append(host)
                    detected_objects.add("person")
                    person_dets.append(host)
                prev = assigned.get(id(host))
                if prev is None or (name is not None and (prev[0] is None or score > prev[1])):
                    assigned[id(host)] = (name, score)
            for det in person_dets:
                got = assigned.get(id(det))
                if got is None:
                    # A body with no detectable face: head turned to the
                    # monitor, looking down at the keyboard, a face YuNet missed.
                    # That is no evidence about WHO it is, so it is neither a
                    # stranger nor a known person, only someone present. It used
                    # to be "Unknown Person", and two such reads raised the
                    # intruder flag on the owner at his own desk (WP-4.8 run
                    # 214046, D:209 and D:348).
                    det["identity"] = FACE_NOT_VISIBLE
                    faceless_people += 1
                    continue
                name, score = got
                if name:
                    det["identity"] = name
                    detected_people.add(name)
                    best_score = max(best_score, float(score))
                else:
                    # a face was found and scored below the SFace threshold
                    det["identity"] = "Unknown Person"
                    detected_people.add("Unknown Person")

        cur["objects_in_view"] = detected_objects
        cur["frame_w"] = fw
        cur["frame_h"] = fh
        cur["dominant_emotion"] = "neutral"
        was_intruder = bool(cur.get("intruder_detected"))
        wall = self._wall()

        if detected_people or faceless_people:
            # Someone is here, recognised or not, so the 30 s absence clock
            # below restarts. (Only a KNOWN face clears an absence already
            # declared; that is unchanged.)
            cur["last_person_seen_time"] = wall
            self.no_person_streak = 0
            self.interval = self.base_interval

        if detected_people:
            known_people = [p for p in detected_people if p != "Unknown Person"]
            unknown_people = [p for p in detected_people if p == "Unknown Person"]

            if known_people:
                cur["last_known_user"] = known_people[0]
                cur["user_absent"] = False
                cur["intruder_detected"] = False
                self.intruder_streak = 0

            if unknown_people and not known_people:
                self.intruder_streak += 1
                if self.intruder_streak >= 2:
                    cur["intruder_detected"] = True
            else:
                self.intruder_streak = 0
                cur["intruder_detected"] = False
        elif faceless_people:
            # Only faces that could not be seen: no evidence either way, so the
            # intruder streak and flag are left exactly as they were. A real
            # stranger who turns away stays flagged; the owner looking at his
            # screen is never counted.
            pass
        else:
            self.no_person_streak += 1

            # ── An empty room lowers the flag ─────────────────────────────
            # Live-gate session 4 (F-63). `intruder_detected` was set and cleared
            # ONLY inside the `if detected_people:` branch above, so it was
            # armed by an unknown face and cleared only by a KNOWN one. The room
            # emptying — the most likely way an intruder situation actually
            # ends — was the one transition that could not lower it. Measured:
            #
            #   camera_active=True  people_in_view=0  intruder_detected=True
            #
            # for 30 seconds straight. The HUD and the phone's SecurityScreen
            # both read that field. Three consecutive empty reads is the same
            # threshold this branch already trusts to drop to the idle interval,
            # and clearing the flag does not unsend an alert that already went
            # out — the flag answers "is there an intruder in view NOW", so it
            # has to follow the view.
            if (self.no_person_streak >= 3
                    and cur.get("intruder_detected")):
                cur["intruder_detected"] = False
                self.intruder_streak = 0
                print(f"[AMBIENT VISION] intruder flag cleared — "
                      f"{self.no_person_streak} consecutive reads with nobody "
                      f"in view.", flush=True)

            if self.no_person_streak >= 3:
                self.interval = self.idle_interval

            last_seen = cur.get("last_person_seen_time", 0)
            if last_seen > 0 and (wall - last_seen) > 30:
                if cur.get("last_known_user"):
                    cur["user_absent"] = True

        cur["camera_active"] = True
        cur["people_in_view"] = detected_people
        cur["detections"] = detections
        cur["last_updated"] = wall
        _swap_cache(cur)                      # ONE step: readers never see a mix

        self._publish_detections(detections, fw, fh)
        self._presence_transitions(detected_people, len(person_dets), best_score,
                                   bool(cur["intruder_detected"]), was_intruder, now_c)

    # ── events ─────────────────────────────────────────────────────────────
    def _publish_detections(self, detections, fw, fh) -> None:
        out = []
        for d in detections:
            x1, y1, x2, y2 = d["box"]
            x, y = max(0.0, min(1.0, x1 / fw)), max(0.0, min(1.0, y1 / fh))
            w = max(0.0, min(1.0 - x, (x2 - x1) / fw))
            h = max(0.0, min(1.0 - y, (y2 - y1) / fh))
            ident = d.get("identity")
            out.append(Detection(
                label=d["label"], box=(round(x, 4), round(y, 4), round(w, 4), round(h, 4)),
                conf=max(0.0, min(1.0, d["conf"])),
                identity=None if ident in (None, "Unknown Person", FACE_NOT_VISIBLE)
                else ident))
        self._emit(Ev.VISION_DETECTIONS, VisionDetectionsPayload(
            detections=out, frame_w=int(fw), frame_h=int(fh), camera=self.camera_url))

    def _presence_transitions(self, people, n_persons, score, intruder, was_intruder, now) -> None:
        """Publish on CHANGE only: arrived / left / identified / unknown.
        `left` fires on the same 3-empty-reads debounce that clears the intruder
        flag; `arrived` carries how long the desk was empty."""
        if people:
            known = sorted(p for p in people if p != "Unknown Person")
            identity = known[0] if known else None
            conf = max(0.0, min(1.0, score))
            if not self._present:
                returning = self._left_t is not None
                away = (now - self._left_t) if returning else 0.0
                self._present, self._left_t, self._last_identity = True, None, identity
                self._emit(Ev.VISION_PRESENCE, VisionPresencePayload(
                    event="arrived", identity=identity, people=n_persons,
                    away_s=round(max(0.0, away), 2), confidence=conf))
                if returning and identity:
                    self._log_return(identity, "arrived", away)
                self._return_away = away if (returning and not identity) else None
            elif identity and identity != self._last_identity:
                self._last_identity = identity
                self._emit(Ev.VISION_PRESENCE, VisionPresencePayload(
                    event="identified", identity=identity, people=n_persons, confidence=conf))
                if self._return_away is not None:
                    self._log_return(identity, "identified", self._return_away)
                    self._return_away = None
            if intruder and not was_intruder:
                self._emit(Ev.VISION_PRESENCE, VisionPresencePayload(
                    event="unknown", people=n_persons), priority=Priority.SAFETY)
        elif self.no_person_streak >= 3 and self._present:
            self._present, self._left_t, self._last_identity = False, now, None
            self._return_away = None
            self._emit(Ev.VISION_PRESENCE, VisionPresencePayload(event="left", people=0))

    def _log_return(self, identity, via, away) -> None:
        """One line per return, so return-to-greeting latency can be read off
        the log: this line, then the monitor's `[PRESENCE] return greeting`."""
        at = datetime.datetime.fromtimestamp(self._wall()).strftime("%H:%M:%S.%f")[:-3]
        print(f"[PRESENCE] {identity} returned (via {via}) after {max(0.0, away):.1f} s "
              f"away at {at}", flush=True)


ambient_vision_daemon = AmbientVisionDaemon(interval=6.0)
