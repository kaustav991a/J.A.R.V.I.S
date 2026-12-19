"""test_camera_owner.py -- the HUD feed's on-demand camera owner. No cv2, no camera.

Run: venv\\Scripts\\python.exe test_camera_owner.py
"""
import modules.utf8_stdout  # noqa: F401  -- must be first
import ast
import pathlib
import sys
import threading
import time
import types

from modules import camera_owner, frame_bus

passed = 0
total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


class FakeCap:
    opened = 0

    def __init__(self):
        FakeCap.opened += 1
        self.released = False
        self.reads = 0

    def read(self):
        self.reads += 1
        return True, f"frame-{self.reads}"

    def release(self):
        self.released = True


def wait_until(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def t_starts_only_when_the_bus_is_cold():
    frame_bus.clear()
    FakeCap.opened = 0
    caps = []

    def open_fn():
        caps.append(FakeCap())
        return caps[-1], 0

    check("cold bus: nobody is publishing", not frame_bus.active())
    ok = camera_owner.ensure(wait_s=3.0, open_fn=open_fn)
    check("ensure() opens the camera and frames flow", ok and frame_bus.active())
    check("it is the owner, on the resolved source",
          camera_owner.owning() and frame_bus.source() == "0", str(frame_bus.source()))
    again = camera_owner.ensure(wait_s=1.0, open_fn=open_fn)
    check("a second viewer does NOT open a second capture",
          again and FakeCap.opened == 1, str(FakeCap.opened))
    camera_owner.release()
    check("release hands the device back", wait_until(lambda: caps[0].released))
    check("...and clears the bus so no reader thinks a camera is live",
          wait_until(lambda: not frame_bus.active()) and not camera_owner.owning())


def t_never_competes_with_another_owner():
    frame_bus.clear()
    FakeCap.opened = 0
    frame_bus.publish("their-frame", source="gesture-daemon")

    def open_fn():
        return FakeCap(), 0

    ok = camera_owner.ensure(wait_s=1.0, open_fn=open_fn)
    check("another owner is publishing: ensure() is satisfied without opening anything",
          ok and FakeCap.opened == 0 and not camera_owner.owning(), str(FakeCap.opened))
    frame_bus.clear()


def t_releases_when_the_viewer_leaves():
    frame_bus.clear()
    caps = []
    saved = camera_owner.IDLE_RELEASE_S
    camera_owner.IDLE_RELEASE_S = 0.3
    try:
        def open_fn():
            caps.append(FakeCap())
            return caps[-1], 0

        camera_owner.ensure(wait_s=3.0, open_fn=open_fn)
        for _ in range(8):                      # a viewer keeps touching: stays up
            camera_owner.touch()
            time.sleep(0.05)
        check("held while a viewer is watching", camera_owner.owning() and not caps[0].released)
        check("released a moment after the last viewer goes away",
              wait_until(lambda: caps[0].released, 3.0) and not camera_owner.owning())
    finally:
        camera_owner.IDLE_RELEASE_S = saved
        camera_owner.release()


def t_no_camera_is_an_honest_failure():
    frame_bus.clear()

    def open_fn():
        raise RuntimeError("no camera source answered")

    ok = camera_owner.ensure(wait_s=2.0, open_fn=open_fn)
    check("no camera: ensure() is False rather than hanging", ok is False)
    check("...and says why", "no camera source answered" in (camera_owner.last_error() or ""),
          str(camera_owner.last_error()))
    check("...and does not claim the bus", not frame_bus.active() and not camera_owner.owning())


# -- OPEN_LOCK (92e26fe) --------------------------------------------------------
# Desk 2026-11-15 12:19: the HUD feed's owner and the login scan opened the same
# USB webcam at the same instant, both were told "no device present", and the
# scan was skipped. Each test below fails if OPEN_LOCK stops serialising opens.

class SingleOpenDevice:
    """A webcam that serves ONE open at a time, like the desk's USB camera.

    An open that overlaps another open (or an open device) is refused the way the
    real one refused: CameraError("busy", "no device present")."""

    def __init__(self, open_s=0.2):
        self._open_s = open_s
        self._guard = threading.Lock()
        self.busy = False
        self.opens = 0
        self.refusals = 0

    def open(self):
        from modules.gesture_camera import CameraError
        with self._guard:
            if self.busy:
                self.refusals += 1
                raise CameraError("busy", "no device present")
            self.busy = True
        time.sleep(self._open_s)            # a real open takes a while
        self.opens += 1
        device = self

        class Cap(FakeCap):
            def release(self):
                self.released = True
                device.busy = False
        return Cap(), 0


def _cleanup():
    camera_owner.release()
    wait_until(lambda: not camera_owner.owning(), 3.0)
    frame_bus.clear()


def t_owner_waits_for_an_opener_holding_the_lock():
    _cleanup()
    opened = []

    def open_fn():
        opened.append(1)
        return FakeCap(), 0

    camera_owner.OPEN_LOCK.acquire()       # another opener (the scan) is mid-open
    result = {}
    t = threading.Thread(target=lambda: result.setdefault(
        "ok", camera_owner.ensure(wait_s=2.0, open_fn=open_fn)), daemon=True)
    try:
        t.start()
        time.sleep(0.4)
        check("OPEN_LOCK held elsewhere: the owner does not open the device",
              len(opened) == 0, f"opened {len(opened)}x")
        frame_bus.publish("scan-frame", source="scan")   # the other opener publishes...
    finally:
        camera_owner.OPEN_LOCK.release()                 # ...then lets go
    t.join(3.0)
    check("...then reads that opener's frames instead of opening its own",
          result.get("ok") is True and len(opened) == 0,
          f"ok={result.get('ok')} opened={len(opened)}")
    _cleanup()


def t_publish_happens_before_the_lock_is_released():
    _cleanup()
    opening = threading.Event()

    def open_fn():
        opening.set()
        time.sleep(0.2)
        return FakeCap(), 0

    seen = {}

    def second_opener():
        opening.wait(2.0)
        with camera_owner.OPEN_LOCK:
            seen["active"] = frame_bus.active()

    t = threading.Thread(target=second_opener, daemon=True)
    t.start()
    camera_owner.ensure(wait_s=3.0, open_fn=open_fn)
    t.join(3.0)
    check("whoever takes OPEN_LOCK next finds a frame already on the bus",
          seen.get("active") is True, str(seen))
    _cleanup()


def t_single_open_device_is_opened_once():
    """The 12:19 race, on the real paths: camera_owner.ensure() and the real
    vision.scan_for_faces opener, started together on a one-open device. Only
    the face detector and the device are fake."""
    _cleanup()
    import vision
    from modules import gesture_camera

    device = SingleOpenDevice()
    saved = (gesture_camera.open_first_available, vision._get_login_identifier,
             vision._accept_threshold, vision._largest_face_verdict, vision.cv2,
             vision.get_known_identities)

    class Gate:
        def has_identities(self):
            return True

    gesture_camera.open_first_available = lambda sources, probe_timeout=1.5: device.open()
    vision._get_login_identifier = lambda known: Gate()
    vision._accept_threshold = lambda gate: 0.5
    vision._largest_face_verdict = lambda gate, frame, threshold: (None, "KAUSTAV")
    vision.cv2 = types.SimpleNamespace(destroyAllWindows=lambda: None)
    vision.get_known_identities = lambda *a, **k: {"KAUSTAV": "fake.jpg"}
    out = {}
    start = threading.Barrier(2)

    def hud():
        start.wait()
        out["hud"] = camera_owner.ensure(wait_s=3.0, open_fn=device.open)

    def scan():
        start.wait()
        out["scan"] = vision.scan_for_faces(timeout=2.0)

    try:
        threads = [threading.Thread(target=f, daemon=True) for f in (hud, scan)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(8.0)
        check("two openers at once: the device is opened exactly once, never refused",
              device.opens == 1 and device.refusals == 0,
              f"opens={device.opens} refusals={device.refusals}")
        check("...the scan still identifies him", out.get("scan") == "KAUSTAV", str(out))
        check("...and the HUD feed still gets frames", out.get("hud") is True, str(out))
    finally:
        (gesture_camera.open_first_available, vision._get_login_identifier,
         vision._accept_threshold, vision._largest_face_verdict, vision.cv2,
         vision.get_known_identities) = saved
        _cleanup()


def _with_lock_owner(tree, func_name, call_name):
    """True when every call to `call_name` inside `func_name` sits under a
    `with camera_owner.OPEN_LOCK` / `with OPEN_LOCK` block."""
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == func_name), None)
    if fn is None:
        return False
    found = []

    def is_lock(expr):
        # Only the BOUNDED form counts: `with open_lock() as ...` or
        # `with camera_owner.open_lock() as ...`. A bare `with OPEN_LOCK:` waits
        # without limit behind a wedged opener (review 2026-12-19).
        if not isinstance(expr, ast.Call):
            return False
        f = expr.func
        return ((isinstance(f, ast.Name) and f.id == "open_lock")
                or (isinstance(f, ast.Attribute) and f.attr == "open_lock"))

    def walk(node, under):
        if isinstance(node, ast.With):
            under = under or any(is_lock(i.context_expr) for i in node.items)
        if isinstance(node, ast.Call):
            f = node.func
            name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
            if name == call_name:
                found.append(under)
        for child in ast.iter_child_nodes(node):
            walk(child, under)

    walk(fn, False)
    return bool(found) and all(found)


def t_every_open_sits_inside_open_lock():
    here = pathlib.Path(__file__).resolve().parent
    vision_tree = ast.parse((here / "vision.py").read_text(encoding="utf-8"))
    owner_tree = ast.parse((here / "modules" / "camera_owner.py").read_text(encoding="utf-8"))
    check("vision.scan_for_faces opens the camera only inside open_lock()",
          _with_lock_owner(vision_tree, "scan_for_faces", "open_first_available"))
    check("camera_owner._run opens the camera only inside open_lock()",
          _with_lock_owner(owner_tree, "_run", "open_fn"))


def t_bus_reader_keeps_the_owner_alive():
    import vision
    camera_owner._last_viewer_t = 0.0
    vision._BusFrames(poll_s=0.0).read()
    check("a scan reading the bus counts as a viewer, so the owner does not idle out",
          camera_owner._last_viewer_t > 0.0, str(camera_owner._last_viewer_t))


# -- bounded wait + guaranteed release (review 2026-12-19) ---------------------

class _VisionStubs:
    """Stub the face detector and the device opener around the REAL scan."""

    def __init__(self, open_first, verdict=lambda gate, frame, threshold: (None, None)):
        import vision
        from modules import gesture_camera
        self.v, self.gc = vision, gesture_camera
        self.open_first, self.verdict = open_first, verdict

    def __enter__(self):
        v, gc = self.v, self.gc

        class Gate:
            def has_identities(self):
                return True
        self.saved = (gc.open_first_available, v._get_login_identifier, v._accept_threshold,
                      v._largest_face_verdict, v.cv2, v.get_known_identities)
        gc.open_first_available = self.open_first
        v._get_login_identifier = lambda known: Gate()
        v._accept_threshold = lambda gate: 0.5
        v._largest_face_verdict = self.verdict
        v.cv2 = types.SimpleNamespace(destroyAllWindows=lambda: None)
        v.get_known_identities = lambda *a, **k: {"KAUSTAV": "fake.jpg"}
        return v

    def __exit__(self, *exc):
        (self.gc.open_first_available, self.v._get_login_identifier, self.v._accept_threshold,
         self.v._largest_face_verdict, self.v.cv2, self.v.get_known_identities) = self.saved
        return False


class _RecordingCap(FakeCap):
    def __init__(self, read_fault=False):
        super().__init__()
        self.read_fault = read_fault
        self.released_while_locked = None

    def read(self):
        if self.read_fault:
            raise RuntimeError("cv2 read fault")
        return super().read()

    def release(self):
        self.released = True
        self.released_while_locked = camera_owner.OPEN_LOCK.locked()


def t_first_read_fault_releases_inside_the_lock():
    _cleanup()
    cap = _RecordingCap(read_fault=True)
    raised = None
    with _VisionStubs(lambda sources, probe_timeout=1.5: (cap, 0)) as vision:
        try:
            vision.scan_for_faces(timeout=1.0)
        except RuntimeError as e:
            raised = e
    check("a fault on the first read is not swallowed", raised is not None)
    check("...the capture is handed back", cap.released is True)
    check("...BEFORE the open lock is let go, so the next opener finds the device free",
          cap.released_while_locked is True, str(cap.released_while_locked))
    check("...and the lock itself is free afterwards", not camera_owner.OPEN_LOCK.locked())
    _cleanup()


def t_a_fault_mid_scan_still_releases():
    _cleanup()
    cap = _RecordingCap()
    calls = []

    def verdict(gate, frame, threshold):
        calls.append(1)
        raise ValueError("face model fault")

    raised = None
    with _VisionStubs(lambda sources, probe_timeout=1.5: (cap, 0), verdict) as vision:
        try:
            vision.scan_for_faces(timeout=1.0)
        except ValueError as e:
            raised = e
    check("a fault inside recognition propagates", raised is not None and calls == [1])
    check("...and the capture is still handed back", cap.released is True)
    check("...and no reader is left believing a camera is live", not frame_bus.active())
    _cleanup()


def t_scan_gives_up_on_a_stuck_opener():
    _cleanup()
    opens = []
    saved = camera_owner.OPEN_LOCK_TIMEOUT_S
    camera_owner.OPEN_LOCK_TIMEOUT_S = 0.05
    camera_owner.OPEN_LOCK.acquire()            # a wedged opener that never lets go
    try:
        with _VisionStubs(lambda sources, probe_timeout=1.5: opens.append(1) or (FakeCap(), 0)) as vision:
            started = time.monotonic()
            result = vision.scan_for_faces(timeout=1.0)
            took = time.monotonic() - started
    finally:
        camera_owner.OPEN_LOCK.release()
        camera_owner.OPEN_LOCK_TIMEOUT_S = saved
    check("a stuck opener: the scan returns None instead of waiting forever",
          result is None and took < 4.0, f"result={result} took={took:.2f}s")
    check("...without opening the device behind the holder's back", opens == [])
    _cleanup()


def t_owner_gives_up_on_a_stuck_opener():
    _cleanup()
    opens = []
    saved = camera_owner.OPEN_LOCK_TIMEOUT_S
    camera_owner.OPEN_LOCK_TIMEOUT_S = 0.05
    camera_owner.OPEN_LOCK.acquire()
    try:
        ok = camera_owner.ensure(wait_s=1.0, open_fn=lambda: opens.append(1) or (FakeCap(), 0))
        gone = wait_until(lambda: camera_owner._thread is None, 1.0)
    finally:
        camera_owner.OPEN_LOCK.release()
        camera_owner.OPEN_LOCK_TIMEOUT_S = saved
    check("a stuck opener: ensure() answers False", ok is False)
    check("...says the camera is busy", "busy" in (camera_owner.last_error() or ""),
          str(camera_owner.last_error()))
    check("...opened nothing", opens == [])
    check("...and its thread has ended rather than queueing on the lock forever", gone)
    _cleanup()


# -- one owner across every door: gesture, ambient, P2 (review 2026-12-19) ------

class _FakeFS:
    """A gesture_camera.FrameSource stand-in over a fake capture."""

    def __init__(self, cap, source="0", read_fault=False):
        self.cap, self.source, self.read_fault = cap, source, read_fault
        self.released = False

    def read_new(self, last_seq=0, timeout=1.0):
        if self.read_fault:
            raise RuntimeError("reader thread died")
        return last_seq + 1, f"g-frame-{last_seq + 1}"

    def release(self):
        self.released = True
        self.cap.release()


def _gd():
    import gesture_daemon
    return gesture_daemon


class _FakeCv2:
    """Stands in for cv2 inside ambient_vision._grab_frame only."""

    def __init__(self, read_fault=False):
        self.opened = 0
        self.caps = []
        self.read_fault = read_fault

    def VideoCapture(self, url):              # noqa: N802 -- cv2's own name
        self.opened += 1
        fake = self

        class Cap:
            released = False
            released_while_locked = None

            def isOpened(self):               # noqa: N802
                return True

            def read(self):
                if fake.read_fault:
                    raise RuntimeError("mjpeg decode fault")
                return True, "ambient-frame"

            def release(self):
                self.released = True
                self.released_while_locked = camera_owner.OPEN_LOCK.locked()
        self.caps.append(Cap())
        return self.caps[-1]


def _ambient_grab(fake_cv2):
    import ambient_vision
    d = ambient_vision.AmbientVisionDaemon(camera_url="http://phone.invalid/video")
    real = sys.modules.get("cv2")
    sys.modules["cv2"] = fake_cv2
    try:
        return d._grab_frame()
    finally:
        if real is not None:
            sys.modules["cv2"] = real
        else:
            sys.modules.pop("cv2", None)


def _with_timeout(seconds):
    saved = camera_owner.OPEN_LOCK_TIMEOUT_S
    camera_owner.OPEN_LOCK_TIMEOUT_S = seconds
    return lambda: setattr(camera_owner, "OPEN_LOCK_TIMEOUT_S", saved)


def t_gesture_waits_for_the_open_lock():
    _cleanup()
    made = []

    def make(sources, w, h, url_res=None):
        made.append(1)
        return _FakeFS(FakeCap())

    restore = _with_timeout(2.0)
    out = {}
    camera_owner.OPEN_LOCK.acquire()
    try:
        t = threading.Thread(target=lambda: out.setdefault(
            "fs", _gd().open_gesture_camera([0], 640, 480, None, make=make)[0]), daemon=True)
        t.start()
        time.sleep(0.2)
        check("gesture: OPEN_LOCK held elsewhere -> it does not open the device", made == [])
    finally:
        camera_owner.OPEN_LOCK.release()
        restore()
    t.join(3.0)
    check("...and opens once the holder lets go", made == [1] and "fs" in out, str(made))
    _cleanup()


def t_gesture_takes_over_from_the_hud_owner():
    _cleanup()
    device = SingleOpenDevice(open_s=0.05)
    camera_owner.ensure(wait_s=2.0, open_fn=device.open)
    hud_was_owner = camera_owner.owning()

    def make(sources, w, h, url_res=None):
        cap, _src = device.open()
        return _FakeFS(cap)

    fs, _seq = _gd().open_gesture_camera([0], 640, 480, None, make=make)
    check("gesture vs the HUD feed's owner: the HUD owner hands the device over",
          hud_was_owner and not camera_owner.owning())
    check("...the one-open device is never refused", device.refusals == 0 and device.opens == 2,
          f"opens={device.opens} refusals={device.refusals}")
    check("...and the bus is fed by the gesture daemon now", frame_bus.active())
    fs.release()
    _cleanup()


def t_gesture_backs_off_from_a_scan():
    _cleanup()
    from modules.gesture_camera import CameraError
    made = []
    frame_bus.publish("scan-frame", source="scan")      # a face scan owns the device
    kind = None
    try:
        _gd().open_gesture_camera([0], 640, 480, None,
                                  make=lambda *a, **k: made.append(1) or _FakeFS(FakeCap()))
    except CameraError as e:
        kind = e.kind
    check("gesture vs a live face scan: it does not open, it reports busy",
          kind == "busy" and made == [], f"kind={kind} made={made}")
    check("...and comes back in seconds, not the 30 s an absent camera gets",
          _gd().BUSY_RETRY_S <= 5.0, str(_gd().BUSY_RETRY_S))
    _cleanup()


def t_gesture_publishes_before_letting_go():
    _cleanup()
    opening = threading.Event()

    def make(sources, w, h, url_res=None):
        opening.set()
        time.sleep(0.2)
        return _FakeFS(FakeCap())

    seen = {}

    def second_opener():
        opening.wait(2.0)
        with camera_owner.OPEN_LOCK:
            seen["active"] = frame_bus.active()

    t = threading.Thread(target=second_opener, daemon=True)
    t.start()
    fs, _seq = _gd().open_gesture_camera([0], 640, 480, None, make=make)
    t.join(3.0)
    check("gesture: the next opener finds a frame on the bus when it gets the lock",
          seen.get("active") is True, str(seen))
    fs.release()
    _cleanup()


def t_gesture_open_fault_releases_the_capture():
    _cleanup()
    cap = _RecordingCap()
    fs = _FakeFS(cap, read_fault=True)
    raised = None
    try:
        _gd().open_gesture_camera([0], 640, 480, None, make=lambda *a, **k: fs)
    except RuntimeError as e:
        raised = e
    check("gesture: a fault after the open propagates", raised is not None)
    check("...and the capture (with its reader) is handed back inside the lock",
          fs.released and cap.released_while_locked is True, str(cap.released_while_locked))
    check("...and the lock is free afterwards", not camera_owner.OPEN_LOCK.locked())
    _cleanup()


def t_ambient_waits_for_the_lock():
    _cleanup()
    cv2 = _FakeCv2()
    camera_owner.OPEN_LOCK.acquire()
    try:
        got = _ambient_grab(cv2)
    finally:
        camera_owner.OPEN_LOCK.release()
    check("ambient: another opener holds the lock -> this tick is skipped, nothing opened",
          got is None and cv2.opened == 0, f"got={got} opened={cv2.opened}")
    _cleanup()


def t_ambient_publishes_inside_the_lock_and_always_releases():
    _cleanup()
    cv2 = _FakeCv2()
    got = _ambient_grab(cv2)
    cap = cv2.caps[0] if cv2.caps else None
    check("ambient: one frame taken and published", got == "ambient-frame" and frame_bus.active())
    check("...the capture released while the lock was still held (publish-before-release)",
          cap is not None and cap.released and cap.released_while_locked is True,
          str(cap and cap.released_while_locked))
    _cleanup()
    bad = _FakeCv2(read_fault=True)
    raised = None
    try:
        _ambient_grab(bad)
    except RuntimeError as e:
        raised = e
    check("ambient: a read fault still releases the capture",
          raised is not None and bad.caps and bad.caps[0].released)
    check("...and leaves the lock free", not camera_owner.OPEN_LOCK.locked())
    _cleanup()


def t_p2_owner_is_never_opened_against():
    _cleanup()
    opens = []
    stop = threading.Event()

    def p2_frames():                        # frames arriving from P2's shared memory
        time.sleep(0.1)
        while not stop.is_set():
            frame_bus.publish("p2-frame", source="p2")
            time.sleep(0.02)

    camera_owner.set_external_owner(lambda: True)
    feeder = threading.Thread(target=p2_frames, daemon=True)
    try:
        feeder.start()
        ok = camera_owner.ensure(wait_s=1.5, open_fn=lambda: opens.append("hud") or (FakeCap(), 0))
        check("P2 owns the camera: the HUD feed waits for its frames and opens nothing",
              ok is True and opens == [], f"ok={ok} opens={opens}")
        frame_bus.clear()
        with _VisionStubs(lambda sources, probe_timeout=1.5: opens.append("scan") or (FakeCap(), 0),
                          lambda gate, frame, threshold: (None, "KAUSTAV")) as vision:
            name = vision.scan_for_faces(timeout=2.0)
        check("...the login scan reads P2's frames and opens nothing",
              name == "KAUSTAV" and opens == [], f"name={name} opens={opens}")
        stop.set()
        feeder.join(1.0)
        frame_bus.clear()
        cv2 = _FakeCv2()
        check("...and ambient vision skips the tick rather than open",
              _ambient_grab(cv2) is None and cv2.opened == 0)
    finally:
        stop.set()
        camera_owner.set_external_owner(None)
        _cleanup()


def t_a_dead_p2_stops_counting():
    _cleanup()
    camera_owner.set_external_owner(lambda: False)        # P2 crashed
    check("a P2 that is not alive is not an owner", camera_owner.external_owner() is False)
    check("...and its registration is dropped", camera_owner._external_alive is None)
    opens = []
    ok = camera_owner.ensure(wait_s=2.0, open_fn=lambda: opens.append(1) or (FakeCap(), 0))
    check("...so the HUD feed can open the camera again", ok is True and opens == [1])
    _cleanup()

    def boom():
        raise RuntimeError("probe fault")
    camera_owner.set_external_owner(boom)
    check("a probe that raises counts as dead, not as an owner",
          camera_owner.external_owner() is False and camera_owner._external_alive is None)

    proxy = _gd().PerceptionProxy()

    class Proc:
        def __init__(self, alive):
            self.alive = alive

        def is_alive(self):
            return self.alive
    proxy.running, proxy.process = True, Proc(True)
    live = proxy._owns_camera()
    proxy.process.alive = False
    dead = proxy._owns_camera()
    proxy.running, proxy.process = False, None
    check("PerceptionProxy's probe follows the child process (alive -> owner, dead -> not)",
          live is True and dead is False, f"live={live} dead={dead}")


def t_release_never_stalls_behind_the_open_lock():
    """The deadlock shape: someone HOLDING OPEN_LOCK (the gesture daemon taking
    over) calls release() while the HUD owner's thread is waiting for that lock.
    The owner's wait must end on release, not run out its full timeout."""
    _cleanup()
    opens = []
    restore = _with_timeout(5.0)
    camera_owner.OPEN_LOCK.acquire()
    try:
        camera_owner.ensure(wait_s=0.1, open_fn=lambda: opens.append(1) or (FakeCap(), 0))
        waiting = camera_owner._thread
        started = time.monotonic()
        camera_owner.release(join_s=2.0)
        took = time.monotonic() - started
    finally:
        camera_owner.OPEN_LOCK.release()
        restore()
    check("release() under the lock returns promptly instead of riding out the join",
          took < 0.5, f"{took:.2f}s")
    check("...the waiting owner thread has ended", waiting is not None and not waiting.is_alive())
    check("...and it never opened the device", opens == [])
    _cleanup()


def t_every_camera_door_is_under_open_lock():
    here = pathlib.Path(__file__).resolve().parent
    trees = {name: ast.parse((here / name).read_text(encoding="utf-8"))
             for name in ("vision.py", "modules/camera_owner.py", "gesture_daemon.py",
                          "ambient_vision.py")}
    doors = (("vision.py", "scan_for_faces", "open_first_available"),
             ("modules/camera_owner.py", "_run", "open_fn"),
             ("gesture_daemon.py", "open_gesture_camera", "make"),
             ("ambient_vision.py", "_grab_frame", "VideoCapture"))
    for path, func, call in doors:
        check(f"{path}:{func} opens the camera only inside open_lock()",
              _with_lock_owner(trees[path], func, call))
    session = next(n for n in ast.walk(trees["gesture_daemon.py"])
                   if isinstance(n, ast.FunctionDef) and n.name == "_session")
    raw = [n for n in ast.walk(session) if isinstance(n, ast.Call)
           and getattr(n.func, "id", getattr(n.func, "attr", "")) == "make_frame_source"]
    check("gesture_daemon._session no longer opens the camera itself", not raw)
    gd_src = (here / "gesture_daemon.py").read_text(encoding="utf-8")
    start = gd_src[gd_src.index("    def start(self) -> None:\n        with self._lock:\n"
                                "            if self._fallback"):]
    start = start[:start.index("    def stop(self)")]
    check("PerceptionProxy.start hands the camera back, then registers P2 as its owner",
          start.index("camera_owner.release()") < start.index("self.process.start()")
          < start.index("camera_owner.set_external_owner(self._owns_camera)"))
    teardown = gd_src[gd_src.index("    def _teardown(self, graceful: bool)"):]
    teardown = teardown[:teardown.index("    def _unlink_segment")]
    check("PerceptionProxy teardown clears the registration",
          "camera_owner.set_external_owner(None)" in teardown)


if __name__ == "__main__":
    print("camera owner harness")
    for fn in (t_starts_only_when_the_bus_is_cold, t_never_competes_with_another_owner,
               t_releases_when_the_viewer_leaves, t_no_camera_is_an_honest_failure,
               t_owner_waits_for_an_opener_holding_the_lock,
               t_publish_happens_before_the_lock_is_released,
               t_single_open_device_is_opened_once,
               t_every_open_sits_inside_open_lock,
               t_bus_reader_keeps_the_owner_alive,
               t_first_read_fault_releases_inside_the_lock,
               t_a_fault_mid_scan_still_releases,
               t_scan_gives_up_on_a_stuck_opener,
               t_owner_gives_up_on_a_stuck_opener,
               t_gesture_waits_for_the_open_lock,
               t_gesture_takes_over_from_the_hud_owner,
               t_gesture_backs_off_from_a_scan,
               t_gesture_publishes_before_letting_go,
               t_gesture_open_fault_releases_the_capture,
               t_ambient_waits_for_the_lock,
               t_ambient_publishes_inside_the_lock_and_always_releases,
               t_p2_owner_is_never_opened_against,
               t_a_dead_p2_stops_counting,
               t_release_never_stalls_behind_the_open_lock,
               t_every_camera_door_is_under_open_lock):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 -- a crash is one FAILED check
            check(f"{fn.__name__} raised", False, f"{type(exc).__name__}: {exc}")
    camera_owner.set_external_owner(None)
    camera_owner.release()
    print("-" * 60)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
