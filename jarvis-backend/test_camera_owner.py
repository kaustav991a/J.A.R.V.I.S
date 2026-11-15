"""test_camera_owner.py -- the HUD feed's on-demand camera owner. No cv2, no camera.

Run: venv\\Scripts\\python.exe test_camera_owner.py
"""
import modules.utf8_stdout  # noqa: F401  -- must be first
import sys
import time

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


if __name__ == "__main__":
    print("camera owner harness")
    for fn in (t_starts_only_when_the_bus_is_cold, t_never_competes_with_another_owner,
               t_releases_when_the_viewer_leaves, t_no_camera_is_an_honest_failure):
        fn()
    print("-" * 60)
    print(f"{passed} passed, {total - passed} failed")
    sys.exit(0 if passed == total else 1)
