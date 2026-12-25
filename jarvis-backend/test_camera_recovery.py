"""test_camera_recovery.py -- one webcam owner, and a camera that stops is noticed.

WP-4.8 run 011449 (2026-12-26). The gesture daemon opened the webcam at boot, put one
frame on the bus and loaded models for two and a half minutes. The HUD feed found a
cold bus, opened a SECOND capture on the same webcam, and the daemon's own capture
starved. Its reader then reopened the camera for eighteen minutes without a frame and
without a log line, the thread stayed alive, so the supervisor saw nothing, and face
checks, the absence lock and the cursor overlay were gone for the rest of the run.

What is real here: camera_owner, frame_bus, FrameSource, GestureDaemon (its session
loop too), vision.scan_for_faces, DaemonSupervisor. What is fake: the webcam, the face
model and the mouse. No cv2 capture, no network, no .env, no live log.

Run: venv\\Scripts\\python.exe test_camera_recovery.py
"""
import modules.utf8_stdout  # noqa: F401  -- must be first

import ast
import asyncio
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

os.environ["JARVIS_LOG_DIR"] = tempfile.mkdtemp(prefix="jarvis-cam-")
os.environ["JARVIS_GESTURE_OVERLAY"] = "0"
os.environ["JARVIS_CAM_SOURCES"] = "0"
os.environ.pop("JARVIS_UNLOCK_CODE", None)

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()

import numpy as np  # noqa: E402

import gesture_daemon as gd  # noqa: E402
from modules import camera_owner, frame_bus  # noqa: E402
from modules import gesture_camera as gc  # noqa: E402

HERE = Path(__file__).resolve().parent
passed = total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


def wait_until(pred, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class Webcam:
    """One USB webcam. It counts how many captures are open on it at once.

    `frozen`: it opens, hands over the frame that proves it opened, and then gives
    nothing more. That is what the desk's webcam did."""

    def __init__(self):
        self.guard = threading.Lock()
        self.open_now = self.most_open = self.opens = 0
        self.frozen = False
        self.stuck = threading.Event()        # set = a read hangs until it is cleared

    def capture(self):
        cam = self
        with cam.guard:
            cam.opens += 1
            cam.open_now += 1
            cam.most_open = max(cam.most_open, cam.open_now)

        class Cap:
            closed = False
            released_in_read = False
            reading = hanging = False

            def read(self):
                self.reading = True
                try:
                    while cam.stuck.is_set():
                        self.hanging = True
                        time.sleep(0.01)
                    self.hanging = False
                    time.sleep(0.005)
                    if self.closed or cam.frozen:
                        return False, None
                    return True, np.zeros((48, 64, 3), dtype=np.uint8)
                finally:
                    self.reading = False

            def release(self):
                self.released_in_read |= self.reading
                with cam.guard:
                    if not self.closed:
                        self.closed = True
                        cam.open_now -= 1
        self.last = Cap()
        return self.last

    def source(self, stall=5.0, max_reopen=3):
        return gc.FrameSource(0, cap=self.capture(), reopen=self.capture,
                              stall_seconds=stall, max_reopen=max_reopen)


def clean():
    camera_owner.release()
    camera_owner.set_external_owner(None)
    if hasattr(camera_owner, "_held"):
        camera_owner._held = None
    frame_bus.clear()
    if hasattr(gc, "_reader_log"):
        gc._reader_log.__init__()


def gesture_opens(cam, **kw):
    return gd.open_gesture_camera([0], 640, 480, None,
                                  make=lambda *a, **k: cam.source(**kw))[0]


@contextlib.contextmanager
def scan_with(cam, in_frame):
    """The REAL login scan. `in_frame()` says whether Kaustav is before the camera."""
    import vision

    class Gate:
        def has_identities(self):
            return True
    new = {"_get_login_identifier": lambda known: Gate(),
           "_accept_threshold": lambda gate: 0.5,
           "_largest_face_verdict": lambda g, f, t:
               ((1, 1, 9, 9), "KAUSTAV") if in_frame() else (None, None),
           "cv2": types.SimpleNamespace(destroyAllWindows=lambda: None),
           "get_known_identities": lambda *a, **k: {"KAUSTAV": "x.jpg"}}
    old = {k: getattr(vision, k) for k in new}
    old_open = gc.open_first_available
    for k, v in new.items():
        setattr(vision, k, v)
    gc.open_first_available = lambda sources, probe_timeout=1.5: (cam.capture(), 0)
    try:
        yield vision
    finally:
        gc.open_first_available = old_open
        for k, v in old.items():
            setattr(vision, k, v)


# ── 1. one owner, from the moment the device opens ───────────────────────────

def t_one_capture_while_the_models_load():
    """The live sequence: the gesture daemon has the webcam and is still loading
    models. The HUD asks for its feed, the login scan finds nobody, he sits down,
    and the next scan finds him."""
    clean()
    cam = Webcam()
    fs = gesture_opens(cam)
    time.sleep(frame_bus.DEFAULT_MAX_AGE_S + 0.3)       # models are loading; nobody reads fs
    check("the bus stays live while the gesture daemon loads its models", frame_bus.active())
    hud = camera_owner.ensure(wait_s=1.0, open_fn=lambda: (cam.capture(), 0))
    check("the HUD feed gets a picture", hud is True)
    check("...from the gesture daemon's capture, not from one of its own",
          cam.opens == 1 and not camera_owner.owning(), f"opens={cam.opens}")
    there = {"he": False}
    with scan_with(cam, lambda: there["he"]) as vision:
        nobody = vision.scan_for_faces(timeout=0.6)
        hud2 = camera_owner.ensure(wait_s=1.0, open_fn=lambda: (cam.capture(), 0))
        there["he"] = True
        him = vision.scan_for_faces(timeout=2.0)
    check("a scan of the empty chair matches nobody", nobody is None, str(nobody))
    check("he steps into the frame and the next scan finds him", him == "KAUSTAV", str(him))
    check("one capture was opened in all of it, none beside it",
          hud2 and cam.opens == 1 and cam.most_open == 1,
          f"opens={cam.opens} at once={cam.most_open}")
    fs.release()
    clean()


def t_a_cold_bus_is_not_a_free_camera():
    clean()
    cam = Webcam()
    fs = gesture_opens(cam, stall=30.0)
    cam.frozen = True
    wait_until(lambda: not frame_bus.active())
    hud = camera_owner.ensure(wait_s=0.2, open_fn=lambda: (cam.capture(), 0))
    check("the open camera gives no picture: the HUD feed says so",
          hud is False and "gesture daemon" in (camera_owner.last_error() or ""),
          f"{hud} {camera_owner.last_error()}")
    with scan_with(cam, lambda: True) as vision:
        t = threading.Thread(target=lambda: (time.sleep(0.5), setattr(cam, "frozen", False)),
                             daemon=True)
        t.start()
        him = vision.scan_for_faces(timeout=2.0)
    check("a login scan waits for that picture and uses it when it comes back",
          him == "KAUSTAV", str(him))
    cam.frozen = True
    wait_until(lambda: not frame_bus.active())
    import ambient_vision
    opened = []
    fake = types.SimpleNamespace(VideoCapture=lambda url: opened.append(url) or cam.capture())
    real = sys.modules.get("cv2")
    sys.modules["cv2"] = fake
    try:
        got = ambient_vision.AmbientVisionDaemon(camera_url="http://x.invalid/v")._grab_frame()
    finally:
        sys.modules["cv2"] = real
    check("ambient vision skips its tick", got is None and not opened, str(opened))
    check("nobody put a second capture on the webcam",
          cam.opens == 1 and cam.most_open == 1, f"opens={cam.opens} at once={cam.most_open}")
    fs.release()
    cam.frozen = False
    hud = camera_owner.ensure(wait_s=1.0, open_fn=lambda: (cam.capture(), 0))
    check("once the daemon lets go, the HUD feed may open the camera",
          hud is True and cam.most_open == 1, f"{hud} at once={cam.most_open}")
    clean()


def t_the_takeover_waits_for_the_hud_owner():
    clean()
    cam = Webcam()
    camera_owner.ensure(wait_s=1.0, open_fn=lambda: (cam.capture(), 0))
    cam.stuck.set()                                       # its read hangs
    wait_until(lambda: not frame_bus.active())
    kind = None
    fs = None
    try:
        fs = gesture_opens(cam)
    except gc.CameraError as e:
        kind = e.kind
    check("the HUD owner is stuck in a read: the gesture daemon reports busy",
          kind == "busy" and cam.most_open == 1, f"kind={kind} at once={cam.most_open}")
    cam.stuck.clear()
    if fs is not None:
        fs.release()
    wait_until(lambda: not camera_owner.owning())
    fs = gesture_opens(cam)
    check("...and takes over once that read has returned", cam.most_open == 1 and frame_bus.active())
    fs.release()
    clean()


# ── 2. a reopen that brings no picture ───────────────────────────────────────

def t_a_reopen_hands_the_old_capture_back_first():
    clean()
    cam = Webcam()
    fs = cam.source(stall=0.05, max_reopen=50)
    cam.frozen = True
    wait_until(lambda: fs.reopens >= 3)
    check("reopening never holds two captures at once", cam.most_open == 1, str(cam.most_open))
    fs.release()
    check("release() hands the last one back", cam.open_now == 0, str(cam.open_now))


def t_a_reopen_without_a_frame_is_a_failure():
    clean()
    cam = Webcam()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fs = cam.source(stall=0.06, max_reopen=3)
        cam.frozen = True
        dead = wait_until(lambda: fs._dead is not None, 3.0)
    lines = [ln for ln in out.getvalue().splitlines() if "reopen" in ln]
    check("three reopens that open and then give nothing: the camera is declared dead",
          dead and fs.reopens == 3, f"dead={fs._dead} reopens={fs.reopens}")
    check("each of them is in the log", len(lines) == 3 and "reopen 1 of 3" in lines[0]
          and "reopen 3 of 3" in lines[2], str(lines))
    check("a dead reader has handed the webcam back", wait_until(lambda: cam.open_now == 0))
    fs.release()

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        for _ in range(5):                               # opened again and again, still dead
            again = cam.source(stall=0.02, max_reopen=3)
            wait_until(lambda: again._dead is not None, 2.0)
            again.release()
    check("a camera that stays dead does not fill the log", out.getvalue().count("reopen") == 0,
          str(out.getvalue().count("reopen")))
    now = [0.0]
    lim = gc.LogLimiter(burst=2, window_s=10.0, clock=lambda: now[0])
    first = [lim.take() for _ in range(5)]
    now[0] = 11.0
    check("...and the next line says how many were held back",
          first == [0, 0, None, None, None] and lim.take() == 3, str(first))


def t_a_camera_that_comes_back():
    clean()
    cam = Webcam()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fs = cam.source(stall=0.1, max_reopen=3)
        cam.frozen = True
        wait_until(lambda: fs.reopens >= 1)
        grew = fs.frame_age()
        cam.frozen = False
        back = wait_until(lambda: fs.frame_age() < 0.05)
        time.sleep(0.25)                                 # steady for longer than a stall
        cam.frozen = True
        before = fs.reopens
        wait_until(lambda: fs.reopens >= before + 2)
        alive = fs._dead is None
        fs.release()
    check("frame_age() grows while there is no picture", grew >= 0.1, f"{grew:.2f}")
    check("...falls back when it returns, and the log says so",
          back and "the picture is back" in out.getvalue())
    check("a steady picture gives the camera its three tries back", alive)


def t_a_stuck_read_keeps_the_device():
    clean()
    cam = Webcam()
    fs = gesture_opens(cam)
    cap = cam.last
    cam.stuck.set()
    wait_until(lambda: cap.hanging)
    with contextlib.redirect_stdout(io.StringIO()):
        fs.release()
    check("a capture is never released under a thread that is reading it",
          cap.closed is False and fs.holds_device() is True)
    check("...so the webcam still counts as taken", camera_owner.holder() == "the gesture daemon",
          str(camera_owner.holder()))
    cam.stuck.clear()
    check("...until that read returns", wait_until(lambda: camera_owner.holder() is None)
          and cap.closed and not cap.released_in_read)
    clean()


# ── 3. the session loop, the supervisor and the HUD state ────────────────────

class FakeGate:
    checks = 0

    def __init__(self):
        from modules.face_gate import GateResult
        self.available, self.checks_ok, self.last = True, 0, GateResult()

    def _ensure(self):
        return True

    def check(self, frame):
        FakeGate.checks += 1
        self.checks_ok += 1
        self.last.owner_present = self.last.any_face = True
        return self.last


class FakePointer:
    releases = 0
    glide = 0.0

    def release_all(self):
        FakePointer.releases += 1


@contextlib.contextmanager
def desk(cam, stall=5.0, max_reopen=3):
    """A real GestureDaemon over the fake webcam. Yields (daemon, sent HUD frames)."""
    from modules import face_gate, gesture_pointer
    sent = []
    patches = [(face_gate, "FaceGate", FakeGate), (gesture_pointer, "PointerBackend", FakePointer),
               (gc, "make_frame_source", lambda *a, **k: cam.source(stall, max_reopen)),
               (gd, "pointer_config_line", lambda *a: "[GESTURE] pointer (fake)")]
    old = [(o, n, getattr(o, n)) for o, n, _ in patches]
    mp = sys.modules.get("mediapipe")
    for o, n, v in patches:
        setattr(o, n, v)
    sys.modules["mediapipe"] = None                      # presence-only mode
    FakeGate.checks = FakePointer.releases = 0
    state = dict(gd.gesture_state)
    d = gd.GestureDaemon(emit=lambda e: sent.append(e))
    d.fed = []
    d._feed_cursor_overlay = lambda f: d.fed.append(f)
    try:
        yield d, sent
    finally:
        cam.stuck.clear()
        d.stop()
        for o, n, v in old:
            setattr(o, n, v)
        if mp is None:
            sys.modules.pop("mediapipe", None)
        else:
            sys.modules["mediapipe"] = mp
        gd.gesture_state.clear()
        gd.gesture_state.update(state)


def states(sent):
    return [e["p"].get("state") for e in sent if e["ev"] == gd.EV_GESTURE_STATE]


def supervise(d, stale_s):
    """The supervisor, told what main.py tells it (see t_main_wiring)."""
    from modules.daemon_supervisor import DaemonSupervisor
    sup = DaemonSupervisor(publish=lambda e: None)
    sup.adopt_thread("gesture", is_alive=lambda: d.thread is not None and d.thread.is_alive(),
                     restart=d.restart, beat_age=d.frame_age, beat_every_s=stale_s / 3)
    return sup


def t_a_frozen_camera_is_seen_and_restarted():
    clean()
    cam = Webcam()
    out = io.StringIO()
    with contextlib.redirect_stdout(out), desk(cam, stall=0.3, max_reopen=50) as (d, sent):
        d.NO_PICTURE_S = 0.5
        sup = supervise(d, stale_s=1.5)
        d.start()
        ran = wait_until(lambda: FakeGate.checks >= 1 and "idle" in states(sent))
        asyncio.run(sup.check_once())
        calm = sup.health_summary()["gesture"]["restarts"]

        cam.frozen = True
        told = wait_until(lambda: "no_signal" in states(sent))
        wait_until(lambda: (d.frame_age() or 0) > 1.6)
        first, order = d.thread, []
        halt, start = d._halt, d.start
        d._halt = lambda: (order.append("stop"), halt())[1]
        d.start = lambda: (order.append("start"), start())[1]
        overlay = types.SimpleNamespace(terminate=lambda: order.append("overlay killed"))
        d._overlay = overlay
        cam.frozen = False                                # a fresh open cures it
        frozen_checks, n = FakeGate.checks, len(d.fed)
        asyncio.run(sup.check_once())
        restarts = sup.health_summary()["gesture"]["restarts"]
        again = wait_until(lambda: FakeGate.checks > frozen_checks)
        fed = wait_until(lambda: len(d.fed) > n and d.fed[-1]["state"] == "idle")
        ended = wait_until(lambda: not first.is_alive())
        asyncio.run(sup.check_once())
        steady = sup.health_summary()["gesture"]["restarts"]
        kept = d._overlay is overlay
        d._overlay = None
    log = out.getvalue()
    check("the session runs: face checks and HUD states", ran)
    check("frames flow: the supervisor leaves the daemon alone", calm == 0, str(calm))
    check("frames stop: the HUD is told `no_signal`", told, str(states(sent)[-3:]))
    check("...the log says what is blind", "no camera picture for" in log and "absence lock" in log)
    check("...and shows the reopens", "reopen 1 of 50" in log)
    check("...a held mouse button is let go", FakePointer.releases >= 1)
    check("the thread was alive all along, and the frame age restarted it anyway",
          restarts == 1, str(restarts))
    check("it is stopped BEFORE it is started", order[:2] == ["stop", "start"], str(order))
    check("the old session thread has ended", ended)
    check("face checks resume", again)
    check("the cursor overlay is fed again", fed)
    check("a soft lock's overlay survives the restart", kept and "overlay killed" not in order)
    check("a healthy daemon is not restarted again", steady == 1, str(steady))
    check("the webcam never had two captures", cam.most_open == 1, str(cam.most_open))
    clean()


def t_a_restart_while_a_read_hangs():
    """The worst case: the capture is stuck inside a read, so the old session cannot
    hand it back. The new one must wait for the webcam, not open a second capture."""
    clean()
    cam = Webcam()
    gd_retry, gd.BUSY_RETRY_S = gd.BUSY_RETRY_S, 0.2
    try:
        with contextlib.redirect_stdout(io.StringIO()), desk(cam) as (d, sent):
            d.start()
            wait_until(lambda: FakeGate.checks >= 1)
            cam.stuck.set()
            wait_until(lambda: (d.frame_age() or 0) > 0.4)
            d.restart()
            second = d.thread
            wait_until(lambda: "camera_error" in states(sent))
            waiting = (cam.opens, d.frame_age())
            cam.stuck.clear()
            before = FakeGate.checks
            back = wait_until(lambda: FakeGate.checks > before, 6.0)
            alive = [t for t in threading.enumerate() if t.name == "gesture-daemon"]
    finally:
        gd.BUSY_RETRY_S = gd_retry
    check("the new session waits for the webcam and opens nothing", waiting[0] == 1, str(waiting))
    check("...with no frame age, so the supervisor does not restart it in a loop",
          waiting[1] is None, str(waiting))
    check("the read returns: the new session gets the camera", back and cam.most_open == 1,
          f"back={back} at once={cam.most_open}")
    check("one session thread is left, the new one", alive == [second], str(alive))
    clean()


def t_a_missing_camera_reaches_the_hud():
    clean()

    def absent(*a, **k):
        raise gc.CameraError("absent", "no working camera among configured sources")
    with contextlib.redirect_stdout(io.StringIO()), desk(Webcam()) as (d, sent):
        gc.make_frame_source = absent
        d.start()
        told = wait_until(lambda: "camera_error" in states(sent), 2.0)
        age = d.frame_age()
        n = len(sent)
        frame_bus.publish("scan-frame", source="scan")   # someone else has a picture
        time.sleep(0.3)
        n, quiet = len(sent), True
        end = time.monotonic() + 1.0
        while time.monotonic() < end:
            frame_bus.publish("scan-frame", source="scan")
            time.sleep(0.05)
        quiet = len(sent) == n
        t0 = time.monotonic()
        d.stop()
        took = time.monotonic() - t0
        ended = not d.thread.is_alive()
    check("no camera at all: the HUD is told `camera_error`", told, str(states(sent)[-3:]))
    check("...which is not a stale frame: no restart for it", age is None, str(age))
    check("...and is not claimed while a face scan has a picture", quiet)
    check("stop() ends a daemon that is waiting for its next try", ended and took < 1.5,
          f"ended={ended} took={took:.1f}s")
    clean()


def t_main_wiring():
    tree = ast.parse((HERE / "main.py").read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "adopt_thread"
             and n.args and getattr(n.args[0], "value", None) == "gesture"]
    kw = {k.arg: ast.unparse(k.value) for k in calls[0].keywords} if calls else {}
    check("main.py restarts the gesture daemon with stop-then-start",
          kw.get("restart") == "gesture_daemon.restart", str(kw))
    check("...and watches the age of its last frame",
          kw.get("beat_age") == "gesture_daemon.frame_age", str(kw))
    stale = 3 * float(kw.get("beat_every_s", 0) or 0)
    own = gc.STALL_SECONDS * (gc.MAX_REOPEN_ATTEMPTS + 1)
    check("...with more patience than the reader's own recovery needs", stale > own,
          f"{stale} <= {own}")
    from modules.contracts import GestureStatePayload
    try:
        ok = GestureStatePayload(state="no_signal").state == "no_signal"
    except Exception:  # noqa: BLE001
        ok = False
    check("`no_signal` is a state the bus accepts", ok)


def t_the_process_variant():
    clean()
    p = gd.PerceptionProxy()
    age = {"v": 7.0}
    p._reader = types.SimpleNamespace(age=lambda: age["v"])
    state = dict(gd.gesture_state)
    try:
        gd.gesture_state["state"] = "idle"
        a = p.frame_age()
        gd.gesture_state["state"] = "camera_error"
        b = p.frame_age()
        log = []
        fb = types.SimpleNamespace(thread=types.SimpleNamespace(is_alive=lambda: True),
                                   restart=lambda: log.append("restart"),
                                   start=lambda: log.append("start"), frame_age=lambda: 3.0)
        p._fallback = fb
        p.restart()
        c = p.frame_age()
    finally:
        gd.gesture_state.clear()
        gd.gesture_state.update(state)
        p._fallback = None
    check("process mode reads the age off the shared frames", a == 7.0, str(a))
    check("...not while the child itself reports a missing camera", b is None, str(b))
    check("a blind fallback daemon is really restarted", log == ["restart"] and c == 3.0, str(log))


if __name__ == "__main__":
    print("camera recovery harness")
    for fn in (t_one_capture_while_the_models_load, t_a_cold_bus_is_not_a_free_camera,
               t_the_takeover_waits_for_the_hud_owner,
               t_a_reopen_hands_the_old_capture_back_first,
               t_a_reopen_without_a_frame_is_a_failure, t_a_camera_that_comes_back,
               t_a_stuck_read_keeps_the_device, t_a_frozen_camera_is_seen_and_restarted,
               t_a_restart_while_a_read_hangs, t_a_missing_camera_reaches_the_hud,
               t_main_wiring, t_the_process_variant):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 -- a crash is one FAILED check
            check(f"{fn.__name__} raised", False, f"{type(exc).__name__}: {exc}")
    clean()
    print("-" * 60)
    print(f"{passed}/{total} passed.")
    sys.stdout.flush()
    os._exit(0 if passed == total else 1)      # a fake read left hanging must not hold us
