r"""
test_shm_frame.py — shared-memory frame transport (WP-3.1, blueprint §2.7)

Run: venv\Scripts\python.exe test_shm_frame.py

A child process (spawn) writes frames at 60 fps whose every pixel byte encodes
the frame number; the parent reads for ~5 s and any frame whose bytes disagree
with its own header sequence is a torn read. Also pinned: after_seq, staleness
once the writer dies, oversized downscale, stale-segment reclaim, soft failure
of a reader with no writer, and frame_bus.attach_reader precedence.
"""
import modules.utf8_stdout  # noqa: F401

import multiprocessing as mp
import subprocess
import sys
import time
import traceback
import uuid

from modules.config import BACKEND_DIR

_passed = 0
_total = 0


def check(cond, label):
    global _passed, _total
    _total += 1
    if cond:
        _passed += 1
        print(f"  ok   {label}")
    else:
        print(f"  FAIL {label}")


def expected_byte(frame_no):
    return (frame_no * 7 + 3) % 256


def child_writer(name, h, w, fps, ready, stop):
    """Spawned child: writes uniform frames whose byte value encodes frame_no."""
    import modules.utf8_stdout  # noqa: F401
    import numpy as np
    from modules.shm_frame import SharedFrameWriter
    wr = SharedFrameWriter(name=name)
    ready.set()
    period = 1.0 / fps
    nxt = time.monotonic()
    frame_no = 0
    try:
        while not stop.is_set():
            frame_no += 1
            wr.write(np.full((h, w, 3), expected_byte(frame_no), dtype=np.uint8))
            nxt += period
            d = nxt - time.monotonic()
            if d > 0:
                time.sleep(d)
    finally:
        wr.close()


def run_group(fn):
    try:
        fn()
    except Exception:
        global _total
        _total += 1
        print(f"  FAIL {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)


def uname():
    return "jv_test_" + uuid.uuid4().hex[:12]


def test_cross_process():
    from modules.shm_frame import SharedFrameReader
    name = uname()
    ctx = mp.get_context("spawn")
    ready, stop = ctx.Event(), ctx.Event()
    p = ctx.Process(target=child_writer, args=(name, 240, 320, 60, ready, stop),
                    daemon=True)
    rd = SharedFrameReader(name)
    try:
        p.start()
        check(ready.wait(30), "child writer ready")
        torn = good = 0
        last = 0
        monotone = True
        after_ok = True
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            got = rd.latest(max_age_s=1.5)
            if got is not None:
                frame, no = got
                b = expected_byte(no)
                if frame.shape != (240, 320, 3) or not (frame == b).all():
                    torn += 1
                else:
                    good += 1
                if no < last:
                    monotone = False
                # after_seq: nothing newer than itself is not returned
                again = rd.latest(max_age_s=1.5, after_seq=no)
                if again is not None and again[1] <= no:
                    after_ok = False
                last = max(last, no)
            time.sleep(0.001)
        check(good > 100, f"read many frames ({good})")
        check(torn == 0, f"zero torn frames ({torn})")
        check(monotone, "frame numbers never go backwards")
        check(after_ok, "after_seq never returns a frame not newer")
        # after_seq returns a newer frame once the writer advances
        cur = rd.latest()
        nxt = None
        t_end = time.monotonic() + 2
        while nxt is None and time.monotonic() < t_end:
            nxt = rd.latest(after_seq=cur[1])
            time.sleep(0.005)
        check(nxt is not None and nxt[1] > cur[1], "after_seq yields a newer frame")
        check(rd.active() and rd.age() < 1.0, "fresh while writer lives")
        p.terminate()
        p.join(10)
        check(not p.is_alive(), "writer terminated")
        time.sleep(1.8)
        check(rd.latest(max_age_s=1.5) is None, "latest() None once stale")
        check(rd.age() is not None and rd.age() > 1.5, "age grows after writer dies")
        check(not rd.active(), "inactive after writer dies")
    finally:
        stop.set()
        rd.close()
        if p.is_alive():
            p.terminate()
            p.join(10)


def test_downscale():
    import numpy as np
    from modules.shm_frame import SharedFrameReader, SharedFrameWriter
    name = uname()
    wr = rd = None
    try:
        wr = SharedFrameWriter(name=name)
        rd = SharedFrameReader(name)
        big = np.full((1440, 2560, 3), 9, dtype=np.uint8)
        wr.write(big)
        got = rd.latest()
        check(got is not None, "oversized frame accepted")
        f = got[0]
        check(f.nbytes <= 1280 * 720 * 3, "downscaled within capacity")
        check(f.shape[0] < 1440 and f.shape[2] == 3 and (f == 9).all(),
              "downscaled shape/pixels sane")
        small = np.full((10, 20, 3), 5, dtype=np.uint8)
        wr.write(small)
        g = rd.latest(after_seq=got[1])
        check(g is not None and g[0].shape == (10, 20, 3), "small frame unchanged")
    finally:
        if rd:
            rd.close()
        if wr:
            wr.close()


def test_reclaim_and_soft_fail():
    import numpy as np
    from modules.shm_frame import SharedFrameReader, SharedFrameWriter
    name = uname()
    r0 = SharedFrameReader(name)
    try:
        check(r0.latest() is None, "reader before writer: latest None")
        check(r0.age() is None and r0.active() is False,
              "reader before writer: age None / inactive")
    except Exception:
        check(False, "reader before writer must not raise")
    # stale segment: first writer is never closed (simulated crash)
    w1 = w2 = None
    rd = None
    try:
        w1 = SharedFrameWriter(name=name)
        w1.write(np.full((4, 4, 3), 1, dtype=np.uint8))
        w2 = SharedFrameWriter(name=name)   # must reclaim, not raise
        check(True, "second writer reclaims existing segment")
        w2.write(np.full((4, 4, 3), 2, dtype=np.uint8))
        rd = SharedFrameReader(name)
        got = rd.latest()
        check(got is not None and (got[0] == 2).all(), "reader sees reclaimed writer")
        # A reader that outlives the writer keeps its `after_seq`. A restarted
        # writer must hand out NEWER frame numbers, or every frame it writes
        # looks "not newer" to that reader until the count catches up.
        held = got[1]
        w3 = SharedFrameWriter(name=name)   # restart while `rd` is still attached
        try:
            n3 = w3.write(np.full((4, 4, 3), 3, dtype=np.uint8))
            check(n3 > held, f"restarted writer continues the sequence ({n3} > {held})")
            nxt = rd.latest(after_seq=held)
            check(nxt is not None and (nxt[0] == 3).all(),
                  "a reader holding after_seq sees the restarted writer's first frame")
        finally:
            w3.close()
    except Exception:
        check(False, "stale segment reclaim raised")
        traceback.print_exc(file=sys.stdout)
    finally:
        for o in (rd, r0):
            if o:
                o.close()
        for w in (w2, w1):
            if w:
                w.close()
    # after unlink, a fresh reader fails soft again
    r1 = SharedFrameReader(name)
    check(r1.latest() is None, "reader after writer unlinked: None")
    r1.close()


def test_frame_bus_precedence():
    import numpy as np
    from modules import frame_bus
    from modules.shm_frame import SharedFrameReader, SharedFrameWriter
    name = uname()
    wr = rd = None
    frame_bus.clear()
    try:
        wr = SharedFrameWriter(name=name)
        rd = SharedFrameReader(name)
        wr.write(np.full((6, 8, 3), 77, dtype=np.uint8))
        check(frame_bus.latest() is None and not frame_bus.active(),
              "no reader attached: bus cold")
        frame_bus.attach_reader(rd)
        got = frame_bus.latest()
        check(got is not None and (got[0] == 77).all(), "shm used when nothing published")
        check(frame_bus.active() and frame_bus.age() is not None, "active/age via shm")
        check(frame_bus.latest(after_seq=got[1]) is None, "after_seq via shm")
        frame_bus.publish(np.full((2, 2, 3), 5, dtype=np.uint8), source="t")
        got2 = frame_bus.latest()
        check(got2 is not None and got2[0].shape == (2, 2, 3) and got2[1] == 1,
              "in-process publish wins over shm")
        frame_bus.clear()
        got3 = frame_bus.latest()
        check(got3 is not None and (got3[0] == 77).all(), "after clear shm is used again")
        frame_bus.attach_reader(None)
        check(frame_bus.latest() is None and not frame_bus.active()
              and frame_bus.age() is None, "detach restores in-process-only")
    finally:
        frame_bus.attach_reader(None)
        frame_bus.clear()
        if rd:
            rd.close()
        if wr:
            wr.close()


def test_stale_publish_cannot_starve_p2():
    """Review 2026-12-19: ambient vision publishes one frame per tick and never
    clears. With the old rule (shm only while `_seq == 0`) one ambient frame
    taken before P2 started hid P2's frames for the life of the process."""
    import numpy as np
    from modules import frame_bus
    from modules.shm_frame import SharedFrameReader, SharedFrameWriter
    name = uname()
    wr = rd = None
    frame_bus.clear()
    try:
        wr = SharedFrameWriter(name=name)
        rd = SharedFrameReader(name)
        # the leftover: an in-process frame well past the freshness window
        frame_bus.publish(np.full((2, 2, 3), 9, dtype=np.uint8), source="ambient",
                          now=time.monotonic() - 5 * frame_bus.DEFAULT_MAX_AGE_S)
        frame_bus.attach_reader(rd)
        wr.write(np.full((6, 8, 3), 44, dtype=np.uint8))
        got = frame_bus.latest()
        check(got is not None and got[0].shape == (6, 8, 3) and (got[0] == 44).all(),
              "stale in-process publish + shm reader -> the shm (P2) frame is served")
        check(frame_bus.active(), "...and the bus reads as live through shm")
        frame_bus.publish(np.full((2, 2, 3), 5, dtype=np.uint8), source="hud")
        got2 = frame_bus.latest()
        check(got2 is not None and got2[0].shape == (2, 2, 3) and (got2[0] == 5).all(),
              "a FRESH in-process publish still wins over shm")
    finally:
        frame_bus.attach_reader(None)
        frame_bus.clear()
        if rd:
            rd.close()
        if wr:
            wr.close()


def test_p2_start_clears_the_bus_before_attaching():
    """PerceptionProxy.start, driven up to the spawn with a fake context: the
    bus is cleared BEFORE the shm reader is attached."""
    import multiprocessing
    import queue
    import gesture_daemon
    from modules import camera_owner, frame_bus, gesture_arbiter, shm_frame

    order = []

    class _Stop(Exception):
        pass

    class Ctx:
        def Queue(self, maxsize=0):          # noqa: N802 -- multiprocessing's name
            return queue.Queue()

        def Value(self, typecode, value):    # noqa: N802
            return multiprocessing.Value(typecode, value)

        def Process(self, *a, **k):          # noqa: N802
            order.append("spawn")
            raise _Stop()

    class FakeReader:
        def close(self):
            pass

    real = (multiprocessing.get_context, shm_frame.SharedFrameReader,
            frame_bus.clear, frame_bus.attach_reader)
    frame_bus.publish("leftover-ambient-frame", source="ambient")
    multiprocessing.get_context = lambda *a, **k: Ctx()
    shm_frame.SharedFrameReader = lambda *a, **k: FakeReader()
    frame_bus.clear = lambda: (order.append("clear"), real[2]())[1]
    frame_bus.attach_reader = lambda r: (order.append("attach" if r else "detach"),
                                         real[3](r))[1]
    proxy = gesture_daemon.PerceptionProxy()
    try:
        try:
            proxy.start()
        except _Stop:
            pass
    finally:
        (multiprocessing.get_context, shm_frame.SharedFrameReader,
         frame_bus.clear, frame_bus.attach_reader) = real
        frame_bus.attach_reader(None)
        frame_bus.clear()
        gesture_arbiter.use_local_backend()
        camera_owner.set_external_owner(None)
    before = order[:order.index("attach")] if "attach" in order else order
    check("attach" in order and "clear" in before,
          f"start() clears the bus before attaching the shm reader ({order})")
    check(order.index("attach") < order.index("spawn") if "spawn" in order else False,
          "...and both happen before P2 is spawned")


def test_import_purity():
    code = ("import sys; import modules.frame_bus; "
            "bad=[m for m in ('numpy','cv2','multiprocessing.shared_memory',"
            "'modules.shm_frame') if m in sys.modules]; print('BAD:'+','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND_DIR),
                         capture_output=True, text=True, timeout=30)
    last = (out.stdout.strip().splitlines() or [""])[-1]
    check(last == "BAD:", f"frame_bus import pulls no heavy module ({last!r})")


if __name__ == "__main__":
    for g in (test_cross_process, test_downscale, test_reclaim_and_soft_fail,
              test_frame_bus_precedence, test_stale_publish_cannot_starve_p2,
              test_p2_start_clears_the_bus_before_attaching, test_import_purity):
        run_group(g)
    print(f"{_passed}/{_total} passed.")
    sys.exit(0 if _passed == _total else 1)
