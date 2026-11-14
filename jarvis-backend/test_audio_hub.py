import modules.utf8_stdout  # noqa: F401  -- must be first
import ast
import os
import sys
import threading
import time
import traceback
from pathlib import Path

os.environ["JARVIS_LOG_JSONL"] = "false"

import numpy as np  # noqa: E402

from modules.config import get_settings  # noqa: E402

get_settings.cache_clear()

from modules.audio_hub import FRAME_SAMPLES, SAMPLE_RATE, AudioHub  # noqa: E402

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


def group(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        global total
        total += 1
        print(f"  FAIL {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)
    return fn


class FakeStream:
    def __init__(self, cb, fail_start=None):
        self.cb, self.fail_start = cb, fail_start
        self.started = self.closed = False

    def start(self):
        if self.fail_start:
            raise self.fail_start
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


class FakeBackend:
    def __init__(self, fail_times=0):
        self.fail_times, self.opens, self.streams, self.devices = fail_times, 0, [], []

    def __call__(self, cb, device):
        self.opens += 1
        self.devices.append(device)
        err = None
        if self.fail_times > 0:
            self.fail_times -= 1
            err = OSError("PortAudioError: device unavailable")
        s = FakeStream(cb, err)
        self.streams.append(s)
        return s

    @property
    def cur(self):
        return self.streams[-1]


def frame(value, n=FRAME_SAMPLES):
    return np.full((n, 1), value, dtype=np.int16)


def ramp_frame(i):
    return (np.arange(FRAME_SAMPLES, dtype=np.int32).reshape(-1, 1) * 0 + i).astype(np.int16)


def make(**kw):
    be = kw.pop("backend", None) or FakeBackend()
    events = []
    hub = AudioHub(be, publish=events.append, backoff_initial_s=0.05, backoff_max_s=0.2,
                   stale_after_s=5.0, **kw)
    return hub, be, events


def wait_for(pred, t=3.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


@group
def test_import_and_format():
    hub, be, _ = make()
    check("constructing opens no device", be.opens == 0)
    check("format constants", SAMPLE_RATE == 16000 and FRAME_SAMPLES == 320)
    hub.start()
    check("start opens one stream", be.opens == 1 and hub.state == "running")
    q = hub.tap("a")
    be.cur.cb(frame(100), FRAME_SAMPLES, None, None)
    f = q.get(timeout=1)
    check("tap frame is 320 int16 mono", f.dtype == np.int16 and f.shape == (FRAME_SAMPLES,))
    check("tap frame content copied", int(f[0]) == 100)
    hub.stop()


@group
def test_ordering_and_ring():
    hub, be, _ = make(publish_levels=False)
    hub.start()
    q = hub.tap("a", maxframes=2000)
    t0 = time.perf_counter()
    for i in range(1, 301):
        be.cur.cb(ramp_frame(i), FRAME_SAMPLES, None, None)
    check("callback fast", (time.perf_counter() - t0) / 300 < 0.001)
    got = [int(q.get_nowait()[0]) for _ in range(300)]
    check("taps get every frame in order", got == list(range(1, 301)))
    r = hub.recent(2.0)
    check("recent(2.0) exact length once full", len(r) == 32000 or len(r) == 300 * FRAME_SAMPLES)
    for i in range(301, 701):
        be.cur.cb(ramp_frame(i % 30000), FRAME_SAMPLES, None, None)
    r = hub.recent(2.0)
    check("recent(2.0) == 32000 samples", r.shape == (32000,) and r.dtype == np.int16)
    check("recent ordered, newest last", int(r[-1]) == 700 and int(r[0]) == 700 - 99)
    for i in range(701, 2000):
        be.cur.cb(ramp_frame(i), FRAME_SAMPLES, None, None)   # wraps the ring
    r = hub.recent(1.0)
    vals = [int(v) for v in r[::FRAME_SAMPLES]]
    check("ring capped at 30 s", len(hub.recent(60.0)) == 30 * SAMPLE_RATE)
    check("ordering survives ring wrap", vals == list(range(1999 - 49, 2000)), str(vals[:3]))
    check("recent(0) empty", len(hub.recent(0)) == 0)
    hub.stop()


@group
def test_drop_oldest_and_isolation():
    hub, be, _ = make(publish_levels=False)
    hub.start()
    slow = hub.tap("slow", maxframes=5)
    live = hub.tap("live", maxframes=1000)
    worst = 0.0
    for i in range(1, 201):
        t = time.perf_counter()
        be.cur.cb(ramp_frame(i), FRAME_SAMPLES, None, None)
        worst = max(worst, time.perf_counter() - t)
    check("stalled tap bounded at maxframes", slow.qsize() == 5)
    kept = [int(slow.get_nowait()[0]) for _ in range(5)]
    check("drop-oldest keeps the newest", kept == [196, 197, 198, 199, 200], str(kept))
    check("live tap got all 200 in order",
          [int(live.get_nowait()[0]) for _ in range(200)] == list(range(1, 201)))
    check("callback never blocked (<10 ms worst)", worst < 0.010, f"{worst:.4f}")
    hub.stop()


@group
def test_untap():
    hub, be, _ = make(publish_levels=False)
    hub.start()
    q = hub.tap("x")
    be.cur.cb(frame(1), FRAME_SAMPLES, None, None)
    hub.untap("x")
    be.cur.cb(frame(2), FRAME_SAMPLES, None, None)
    check("untapped queue stops receiving", q.qsize() == 1)
    hub.untap("x")
    hub.untap("never")
    check("untap idempotent / unknown name ok", True)
    hub.stop()


@group
def test_noise_floor():
    hub, be, _ = make(publish_levels=False)
    hub.start()
    rng = np.random.default_rng(1)
    for _ in range(200):
        be.cur.cb((rng.normal(0, 30, (FRAME_SAMPLES, 1))).astype(np.int16), FRAME_SAMPLES, None, None)
    quiet = hub.noise_floor()
    check("quiet floor is small and positive", 0 < quiet < 0.005, str(quiet))
    for _ in range(100):
        be.cur.cb((rng.normal(0, 8000, (FRAME_SAMPLES, 1))).astype(np.int16), FRAME_SAMPLES, None, None)
    check("loud speech does not drag floor up", hub.noise_floor() < quiet * 2, str(hub.noise_floor()))
    for _ in range(300):
        be.cur.cb((rng.normal(0, 60, (FRAME_SAMPLES, 1))).astype(np.int16), FRAME_SAMPLES, None, None)
    check("floor tracks a higher quiet level", hub.noise_floor() > quiet * 1.3, str(hub.noise_floor()))
    hub.stop()


@group
def test_start_stop_idempotent():
    hub, be, _ = make(publish_levels=False)
    hub.stop()
    check("stop before start is safe", hub.state == "stopped")
    hub.start()
    hub.start()
    check("double start opens once", be.opens == 1)
    hub.stop()
    hub.stop()
    check("stopped and stream closed", hub.state == "stopped" and be.cur.closed)
    hub.start()
    check("restart after stop reopens", be.opens == 2 and hub.state == "running")
    hub.stop()
    check("no supervisor thread left", not any(t.name == "audio-hub" and t.is_alive()
                                               for t in threading.enumerate()))


@group
def test_device_error_recovery():
    be = FakeBackend(fail_times=2)
    hub, _, events = make(backend=be)
    try:
        hub.start()
        check("start with failing device does not raise; state lost", hub.state == "lost")
        check("health reports error", "unavailable" in hub.health()["last_error"])
        check("hub retries and recovers", wait_for(lambda: hub.state == "running"))
        check("took 3 opens (2 failures)", be.opens == 3)
        q = hub.tap("a")
        be.cur.cb(frame(7), FRAME_SAMPLES, None, None)
        check("frames flow after recovery", q.get(timeout=1)[0] == 7)
        # an input overflow is NOT device loss: counted, no reopen
        n = be.opens
        be.cur.cb(frame(7), FRAME_SAMPLES, None, "input overflow")
        time.sleep(0.3)
        check("overflow does not reopen the stream", be.opens == n and hub.state == "running")
        check("overflow is counted", getattr(hub, "_overflows", 0) == 1)
        # mid-stream loss via any other callback status
        be.cur.cb(frame(7), FRAME_SAMPLES, None, "device unavailable")
        check("status error -> lost then reopened", wait_for(lambda: be.opens > n and hub.state == "running"))
        # explicit backend error
        n = be.opens
        hub.report_error(OSError("device unplugged"))
        check("report_error triggers reopen", wait_for(lambda: be.opens > n and hub.state == "running"))
        titles = [e.payload.get("title") if isinstance(e.payload, dict) else getattr(e.payload, "title", "")
                  for e in events if e.type.value == "sys.alert"]
        check("SYS_ALERT lost + restored published",
              "Microphone lost" in titles and "Microphone restored" in titles, str(titles))
        check("restores counted", hub.health()["restores"] >= 3)
    finally:
        hub.stop()


@group
def test_stale_stream_detected():
    be = FakeBackend()
    events = []
    hub = AudioHub(be, publish=events.append, backoff_initial_s=0.05, backoff_max_s=0.2,
                   stale_after_s=0.3, publish_levels=False)
    try:
        hub.start()
        n = be.opens
        check("silent stream (no frames) is treated as lost and reopened",
              wait_for(lambda: be.opens > n, 3.0))
    finally:
        hub.stop()


@group
def test_levels_published():
    hub, be, events = make()
    try:
        hub.start()
        for _ in range(10):
            be.cur.cb(frame(3000), FRAME_SAMPLES, None, None)
        check("VOICE_LEVEL published with 8 bands", wait_for(lambda: any(
            e.type.value == "voice.level" and len(e.payload["bands"] if isinstance(e.payload, dict)
                                                  else e.payload.bands) == 8 for e in events)))
    finally:
        hub.stop()


@group
def test_device_setting_and_odd_blocks():
    be = FakeBackend()
    hub = AudioHub(be, publish=lambda e: None, device="3", publish_levels=False)
    hub.start()
    check("device override passed to factory", be.devices[-1] == "3")
    q = hub.tap("a")
    be.cur.cb(np.zeros((500, 1), dtype=np.int16), 500, None, None)
    be.cur.cb(np.zeros((140, 1), dtype=np.int16), 140, None, None)
    check("odd block sizes re-chunked to 20 ms frames", q.qsize() == 2)
    hub.stop()
    hub2 = AudioHub(FakeBackend(), publish=lambda e: None, publish_levels=False)
    check("default device from settings is None", hub2._device() is None)


@group
def test_no_async_blocking():
    src = Path(__file__).with_name("modules").joinpath("audio_hub.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    asyncs = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)]
    check("audio_hub defines no async def (nothing can block the loop)", not asyncs)
    check("no sounddevice import at module level",
          not any(isinstance(n, (ast.Import, ast.ImportFrom)) and
                  any("sounddevice" in (getattr(a, "name", "") or "") or
                      "sounddevice" in (getattr(n, "module", "") or "") for a in n.names)
                  for n in tree.body))


if __name__ == "__main__":
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
