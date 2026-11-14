import modules.utf8_stdout  # noqa: F401  -- must be first
"""WP-3.4 harness: ambient presence on ONNX (no camera, no model, no network).

Detector, identifier, frame source and camera ping are injected fakes; the
SensorDaemon base is driven by calling `_tick()` directly with a fake clock.
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

from modules.config import BACKEND_DIR
from modules.contracts import COALESCED, DemandTier, Ev

import ambient_vision as av

passed = 0
total = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        print(f"  FAIL {name} {detail}".rstrip())


class Frame:
    shape = (480, 640, 3)


FRAME = Frame()
PERSON = ("person", (100, 100, 300, 400), 0.9)          # px x1,y1,x2,y2
FACE_IN_PERSON = (150, 110, 80, 90)                     # x,y,w,h px, centre inside PERSON


class Rig:
    """One daemon wired to fakes. `scene` is what the 'camera' shows next tick."""

    def __init__(self):
        self.events = []
        self.t = 1000.0
        self.scene = {"persons": [], "faces": []}
        self.cam_ok = True
        self.identities = True
        self.d = av.AmbientVisionDaemon(
            interval=0.001, publish=self.events.append,
            detector=lambda f: list(self.scene["persons"]),
            identifier=lambda f: list(self.scene["faces"]),
            has_identities=lambda: self.identities,
            grab=lambda: FRAME, check_camera=lambda: self.cam_ok,
            clock=lambda: self.t, wall=lambda: self.t)
        reset_cache()

    def tick(self, dt=6.0):
        self.t += dt
        self.d._tick()

    def owner(self):
        self.scene = {"persons": [PERSON], "faces": [("KAUSTAV", FACE_IN_PERSON, 0.8)]}

    def stranger(self):
        self.scene = {"persons": [PERSON], "faces": [(None, FACE_IN_PERSON, 0.1)]}

    def empty(self):
        self.scene = {"persons": [], "faces": []}

    def presence(self, kind=None):
        out = [e for e in self.events if e.type == Ev.VISION_PRESENCE]
        return [e for e in out if kind is None or e.payload["event"] == kind]

    def flag(self):
        return av.shared_optical_cache["intruder_detected"]


def reset_cache():
    av.shared_optical_cache.update({
        "objects_in_view": set(), "people_in_view": set(), "dominant_emotion": "neutral",
        "last_updated": 0, "camera_active": False, "last_person_seen_time": 0,
        "user_absent": False, "intruder_detected": False, "last_known_user": None,
        "detections": [], "frame_w": 0, "frame_h": 0, "daemon_error": None})


# ── tests ───────────────────────────────────────────────────────────────────

def test_cache_swap_keeps_every_key_and_type():
    r = Rig()
    r.d._wall = time.time            # vision_is_fresh compares against the real clock
    obj = av.shared_optical_cache
    before = {k: type(v) for k, v in obj.items()}
    r.owner()
    r.tick()
    after = {k: type(v) for k, v in av.shared_optical_cache.items()}
    check("same dict object (readers holding it stay correct)", av.shared_optical_cache is obj)
    check("no pre-existing key lost", set(before) <= set(after), str(set(before) - set(after)))
    check("no key changed type",
          all(after[k] is before[k] or {after[k], before[k]} <= {int, float}
              for k in before if k != "last_known_user"),
          str({k: (before[k], after[k]) for k in before if after[k] is not before[k]}))
    c = av.shared_optical_cache
    check("owner reading populated", c["people_in_view"] == {"KAUSTAV"}
          and c["last_known_user"] == "KAUSTAV" and c["camera_active"] is True
          and c["frame_w"] == 640 and c["frame_h"] == 480 and c["last_updated"] > 0)
    check("detections keep px box + identity", c["detections"][0]["box"] == [100, 100, 300, 400]
          and c["detections"][0]["identity"] == "KAUSTAV")
    check("vision_is_fresh still works", av.vision_is_fresh() is True)
    check("emotion key stays, neutral", c["dominant_emotion"] == "neutral")
    reset_cache()


def test_cache_swap_is_atomic_for_concurrent_readers():
    r = Rig()
    stop = threading.Event()
    bad = []

    def reader():
        while not stop.is_set():
            snap = dict(av.shared_optical_cache)
            people, objs = snap["people_in_view"], snap["objects_in_view"]
            if bool(people) != ("person" in objs) or bool(people) != bool(snap["detections"]):
                bad.append(snap)

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    for i in range(400):
        r.owner() if i % 2 == 0 else r.empty()
        r.tick(0.01)
    stop.set()
    th.join(timeout=5)
    check("readers never see a half-written reading", not bad, f"{len(bad)} torn reads")
    reset_cache()


def test_presence_left_and_arrived_fire_once_with_away_s():
    r = Rig()
    r.owner()
    r.tick()
    check("first sighting -> exactly one arrived, away 0",
          len(r.presence("arrived")) == 1 and r.presence("arrived")[0].payload["away_s"] == 0.0)
    for _ in range(4):
        r.tick()
    check("steady presence emits nothing more", len(r.presence()) == 1)
    r.empty()
    r.tick()
    r.tick()
    check("two empty reads: not left yet", not r.presence("left"))
    r.tick()
    check("third empty read -> one left", len(r.presence("left")) == 1)
    for _ in range(5):
        r.tick()
    check("still empty -> no second left", len(r.presence("left")) == 1)
    r.owner()
    r.tick(40.0)
    arr = r.presence("arrived")
    check("return -> second arrived", len(arr) == 2)
    check("away_s measured from the left transition",
          abs(arr[1].payload["away_s"] - 70.0) < 0.01 and arr[1].payload["identity"] == "KAUSTAV",
          str(arr[1].payload))
    r.tick()
    check("one left + two arrived overall", len(r.presence("left")) == 1 and len(r.presence("arrived")) == 2)
    reset_cache()


def test_intruder_needs_streak_of_two_and_three_empties_clear():
    r = Rig()
    r.stranger()
    r.tick()
    check("one unknown read raises nothing", r.flag() is False and not r.presence("unknown"))
    r.tick()
    check("second unknown read raises the flag", r.flag() is True)
    check("and publishes exactly one unknown", len(r.presence("unknown")) == 1)
    r.tick()
    r.tick()
    check("flag stays up with no repeat event", r.flag() is True and len(r.presence("unknown")) == 1)
    r.empty()
    r.tick()
    r.tick()
    check("two empty reads do not clear it", r.flag() is True)
    r.tick()
    check("third empty read clears it", r.flag() is False)
    check("clearing resets the streak", r.d.intruder_streak == 0)
    r.stranger()
    r.tick()
    check("a fresh stranger needs the streak again", r.flag() is False)
    reset_cache()


def test_owner_never_produces_an_intruder_alert():
    r = Rig()
    r.owner()
    for _ in range(12):
        r.tick()
    check("12 owner reads: flag never raised", r.flag() is False)
    check("no unknown event", not r.presence("unknown"))
    # F-19 shape: one flapped read of the seated owner must not accumulate
    r.stranger()
    r.tick()
    check("one flap: streak 1, no flag", r.d.intruder_streak == 1 and r.flag() is False)
    r.owner()
    r.tick()
    check("owner read resets the streak (grace)", r.d.intruder_streak == 0)
    r.stranger()
    r.tick()
    check("so the next flap starts from 1 again", r.flag() is False and not r.presence("unknown"))
    # owner and a stranger together: known wins, no flag
    r.scene = {"persons": [PERSON, ("person", (400, 100, 600, 400), 0.8)],
               "faces": [("KAUSTAV", FACE_IN_PERSON, 0.8), (None, (450, 110, 60, 70), 0.1)]}
    for _ in range(4):
        r.tick()
    check("known + unknown in one frame never alerts", r.flag() is False and not r.presence("unknown"))
    reset_cache()


def test_identified_fires_when_a_stranger_resolves_to_a_name():
    r = Rig()
    r.stranger()
    r.tick()
    arr = r.presence("arrived")
    check("arrived with no identity for an unresolved face", len(arr) == 1 and arr[0].payload["identity"] is None)
    r.owner()
    r.tick()
    check("resolving to a name fires one identified", len(r.presence("identified")) == 1)
    r.tick()
    check("and not again", len(r.presence("identified")) == 1)
    reset_cache()


def test_lost_camera_transition_once():
    r = Rig()
    r.owner()
    r.tick()
    r.cam_ok = False
    r.tick()
    r.tick()
    check("one lost_camera event, camera reported off",
          len(r.presence("lost_camera")) == 1 and av.shared_optical_cache["camera_active"] is False)
    check("no left event from a blind camera", not r.presence("left"))
    reset_cache()


def test_detections_are_normalised_and_coalesced():
    r = Rig()
    r.scene = {"persons": [PERSON, ("chair", (600, 400, 700, 500), 0.7)],
               "faces": [("KAUSTAV", FACE_IN_PERSON, 0.8)]}
    r.tick()
    evs = [e for e in r.events if e.type == Ev.VISION_DETECTIONS]
    check("one detections event per analysed tick", len(evs) == 1)
    check("VISION_DETECTIONS is a coalesced type", Ev.VISION_DETECTIONS in COALESCED)
    p = evs[0].payload
    check("frame size carried", p["frame_w"] == 640 and p["frame_h"] == 480)
    boxes_ok = all(0.0 <= v <= 1.0 for d in p["detections"] for v in d["box"])
    check("every box component within 0..1 (chair spills past the frame, clipped)", boxes_ok)
    d0 = p["detections"][0]
    check("box is normalised x,y,w,h", d0["box"] == [round(100 / 640, 4), round(100 / 480, 4),
                                                      round(200 / 640, 4), round(300 / 480, 4)], str(d0))
    check("identity carried for the named person", d0["identity"] == "KAUSTAV")
    r.stranger()
    r.tick()
    last = [e for e in r.events if e.type == Ev.VISION_DETECTIONS][-1].payload["detections"][0]
    check("unknown person publishes identity None", last["identity"] is None)
    reset_cache()


def test_no_identities_enrolled_counts_nobody_like_before():
    r = Rig()
    r.identities = False
    r.stranger()
    for _ in range(4):
        r.tick()
    check("without a gallery nobody is flagged", r.flag() is False
          and av.shared_optical_cache["people_in_view"] == set())
    reset_cache()


def test_bad_pass_reports_blind_and_reraises():
    r = Rig()
    r.owner()
    r.tick()

    def boom():
        raise RuntimeError("frame source exploded")

    r.d._grab = boom
    r.d._grab_override = boom
    raised = False
    try:
        r.tick()
    except RuntimeError:
        raised = True
    check("tick re-raises for the SensorDaemon base", raised)
    check("cache says OFFLINE not empty",
          av.shared_optical_cache["camera_active"] is False and av.shared_optical_cache["detections"] == []
          and av.vision_is_fresh() is False)
    reset_cache()


def test_tiers_and_singleton_surface():
    d = av.AmbientVisionDaemon(interval=6.0)
    check("is a SensorDaemon named ambient_vision",
          d.name == "ambient_vision" and type(d).__mro__[1].__name__ == "SensorDaemon")
    check("WATCH = every 6 s, IDLE = every 15 s, ACTIVE = every 2 s",
          abs(d.TIER_FPS[DemandTier.WATCH] - 1 / 6) < 1e-9
          and abs(d.TIER_FPS[DemandTier.IDLE] - 1 / 15) < 1e-9
          and abs(d.TIER_FPS[DemandTier.ACTIVE] - 0.5) < 1e-9 and d.TIER_FPS[DemandTier.OFF] == 0.0)
    d.no_person_streak = 3
    check("an empty room polls at the idle interval", abs(d._target_fps() - 0.1) < 1e-9)
    check("module singleton + start/stop/thread names kept",
          isinstance(av.ambient_vision_daemon, av.AmbientVisionDaemon)
          and callable(av.ambient_vision_daemon.start) and callable(av.ambient_vision_daemon.stop)
          and av.ambient_vision_daemon.thread is None)
    sent = []
    av.ambient_vision_daemon.set_publish(sent.append)
    av.ambient_vision_daemon.set_publish(None)
    check("set_publish(None) falls back to a no-op", av.ambient_vision_daemon._publish is av._noop_publish)


def test_frame_comes_from_the_bus_and_never_opens_the_camera():
    from modules import frame_bus

    class Boom:
        def VideoCapture(self, *a, **k):
            raise AssertionError("opened its own camera while a frame owner was feeding the bus")

    saved = sys.modules.get("cv2")
    sys.modules["cv2"] = Boom()
    try:
        frame_bus.clear()
        marker = Frame()
        frame_bus.publish(marker, source="test")
        d = av.AmbientVisionDaemon(interval=0.001)
        check("bus frame returned as-is", d._grab_frame() is marker)
        check("camera ping skipped while the bus is live", d._check_camera() is True)
    except AssertionError as e:
        check("never opens the camera", False, str(e))
    finally:
        frame_bus.clear()
        if saved is None:
            sys.modules.pop("cv2", None)
        else:
            sys.modules["cv2"] = saved


def test_source_is_clean_of_the_old_stack():
    src = (BACKEND_DIR / "ambient_vision.py").read_text(encoding="utf-8")
    for needle in ("DeepFace", "deepface", "emotion_detector", "tempfile", "imwrite", "temp_ambient"):
        check(f"no {needle!r} left in ambient_vision.py", needle not in src)
    check("YOLO stays lazily imported inside a method",
          "from ultralytics import YOLO" in src
          and not any(l.startswith(("import ultralytics", "from ultralytics")) for l in src.splitlines()))


def test_import_purity_in_a_fresh_process():
    code = ("import modules.utf8_stdout, sys, ambient_vision;"
            "heavy=[m for m in ('cv2','torch','onnxruntime','ultralytics','deepface','tensorflow','numpy')"
            " if m in sys.modules];"
            "print('HEAVY=' + ','.join(heavy))")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND_DIR), capture_output=True,
                         text=True, timeout=50, env={**os.environ, "PYTHONUTF8": "1"})
    line = [l for l in out.stdout.splitlines() if l.startswith("HEAVY=")]
    check("importing ambient_vision pulls no heavy module", line == ["HEAVY="], out.stdout + out.stderr)


def test_zero_files_written():
    def listing(root):
        return {str(p.relative_to(root)) for p in Path(root).rglob("*")
                if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts
                and "venv" not in p.parts and "logs" not in p.parts and "chroma" not in str(p)}

    with tempfile.TemporaryDirectory() as tmp:
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            before_backend = {p.name for p in Path(BACKEND_DIR).iterdir() if p.is_file()}
            r = Rig()
            for scene in (r.owner, r.stranger, r.stranger, r.empty, r.empty, r.empty, r.owner):
                scene()
                r.tick()
            after_backend = {p.name for p in Path(BACKEND_DIR).iterdir() if p.is_file()}
            check("nothing written to the working directory", listing(tmp) == set(), str(listing(tmp)))
            check("nothing new in the backend directory", after_backend <= before_backend,
                  str(after_backend - before_backend))
        finally:
            os.chdir(cwd)
    reset_cache()


def main() -> int:
    global total
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        print(fn.__name__)
        try:
            fn()
        except Exception:  # noqa: BLE001 — one group failing is one FAILED check, never a crash

            total += 1
            print(f"  FAIL {fn.__name__} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"{passed}/{total} passed.")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
