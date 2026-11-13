import modules.utf8_stdout  # noqa: F401
import asyncio
import pathlib
import sys
import types

import sensors
from modules.contracts import Ev
from modules.governor import Governor

passed = 0
total = 0


def check(name, cond):
    global passed, total
    total += 1
    if cond:
        passed += 1
    else:
        print(f"FAILED: {name}")


class Bus:
    def __init__(self):
        self.events = []

    def publish(self, e):
        self.events.append(e)

    def of(self, t):
        return [e for e in self.events if e.type == t]


class D:
    def __init__(self, name, boom=False):
        self.name, self.boom, self.calls = name, boom, []

    def throttle(self, f):
        self.calls.append(f)
        if self.boom:
            raise RuntimeError("x")

    def health(self):
        return {"name": self.name}


class Cfg:
    jarvis_cpu_high = 85.0
    jarvis_loop_lag_high_ms = 100.0


def mk(**kw):
    bus = Bus()
    g = Governor(bus, sample=lambda: {}, settings=Cfg(), **kw)
    return bus, g


def hot(c=90.0):
    return {"cpu_percent": c, "ram_percent": 10.0, "status": "NOMINAL"}


async def t_throttle_restore():
    bus, g = mk()
    a, b = D("a"), D("b")
    g.register(a)
    g.register(b)
    await g.step(hot(), 5)
    await g.step(hot(), 5)
    check("2 hot nothing", a.calls == [] and not g.throttled and not bus.of(Ev.SYS_ALERT))
    await g.step(hot(), 5)
    check("3 hot throttles", a.calls == [0.5] and b.calls == [0.5] and g.throttled)
    al = bus.of(Ev.SYS_ALERT)
    check("one warn alert", len(al) == 1 and al[0].payload["level"] == "warn")
    await g.step(hot(), 5)
    check("no re-throttle", a.calls == [0.5] and len(bus.of(Ev.SYS_ALERT)) == 1)
    for _ in range(9):
        await g.step(hot(10), 5)
    check("9 clean no restore", a.calls == [0.5] and g.throttled)
    await g.step(hot(90), 5)
    for _ in range(9):
        await g.step(hot(10), 5)
    check("hot resets clean count", a.calls == [0.5] and g.throttled)
    await g.step(hot(10), 5)
    check("10th clean restores", a.calls == [0.5, 1.0] and b.calls == [0.5, 1.0] and not g.throttled)
    al = bus.of(Ev.SYS_ALERT)
    check("info alert", len(al) == 2 and al[1].payload["level"] == "info")
    check("alerts are ambient", all(int(e.priority) == 5 for e in al))


async def t_lag():
    bus, g = mk()
    d = D("a")
    g.register(d)
    for _ in range(3):
        await g.step(hot(10), 150)
    check("lag counts hot", d.calls == [0.5])


async def t_telemetry():
    bus, g = mk()
    g.register(D("a"))
    await g.step({"cpu_percent": 1.0, "ram_percent": 2.0, "ram_used_gb": 1, "ram_total_gb": 2,
                  "disk_percent": 3, "disk_free_gb": 4, "uptime_hours": 5, "status": "NOMINAL"}, 7.0)
    ev = bus.of(Ev.SYS_TELEMETRY)
    p = ev[0].payload if ev else {}
    check("one telemetry", len(ev) == 1)
    check("payload keys", all(k in p for k in ("cpu_percent", "ram_percent", "ram_used_gb", "ram_total_gb",
          "disk_percent", "disk_free_gb", "uptime_hours", "status", "loop_lag_ms", "daemons")))
    check("daemons/lag", "a" in p["daemons"] and p["loop_lag_ms"] == 7.0 and g.loop_lag_ms == 7.0)
    check("latest", g.latest().get("cpu_percent") == 1.0)


async def t_boom():
    bus, g = mk()
    bad, ok = D("bad", boom=True), D("ok")
    g.register(bad)
    g.register(ok)
    for _ in range(3):
        await g.step(hot(), 5)
    check("throttle raise isolated", ok.calls == [0.5] and g.throttled)


async def t_run():
    bus = Bus()
    n = {"c": 0}

    def smp():
        n["c"] += 1
        if n["c"] == 1:
            raise RuntimeError("boom")
        return hot(10)

    g = Governor(bus, sample=smp, period_s=0.05, settings=Cfg())
    task = g.start()
    await asyncio.sleep(0.6)
    check("run survives error and publishes", n["c"] >= 2 and len(bus.of(Ev.SYS_TELEMETRY)) >= 1)
    await g.stop()
    check("stopped cleanly", task.done())


class Fake:
    def __init__(self):
        self.seen = []
        self.battery = None
        self.sent = 0
        self.fail = False

    def cpu_percent(self, interval=None, percpu=False):
        self.seen.append(interval)
        if self.fail:
            raise RuntimeError("psutil down")
        return [10.0, 20.0] if percpu else 15.0

    def virtual_memory(self):
        return types.SimpleNamespace(percent=40.0, used=4 * 1024**3, total=16 * 1024**3)

    def disk_usage(self, p):
        return types.SimpleNamespace(percent=50.0, free=100 * 1024**3)

    def boot_time(self):
        return 0.0

    def net_io_counters(self):
        return types.SimpleNamespace(bytes_sent=self.sent, bytes_recv=self.sent * 2)

    def sensors_battery(self):
        return self.battery

    def Process(self):
        return types.SimpleNamespace(memory_info=lambda: types.SimpleNamespace(rss=100 * 1024**2))


def t_sensors():
    import time as _t
    fake = Fake()
    orig_ps, orig_mono = sensors._psutil, _t.monotonic
    clock = {"t": 100.0}
    _t.monotonic = lambda: clock["t"]
    sensors._psutil = lambda: fake
    sensors._prev_net = None
    try:
        r1 = sensors.get_system_telemetry()
        legacy = ("cpu_percent", "ram_percent", "ram_used_gb", "ram_total_gb", "disk_percent",
                  "disk_free_gb", "uptime_hours", "status")
        extra = ("cpu_per_core", "net_up_kbps", "net_down_kbps", "battery_percent", "proc_rss_mb")
        check("legacy keys", all(k in r1 for k in legacy))
        check("extra keys", all(k in r1 for k in extra))
        check("interval None only", bool(fake.seen) and all(i is None for i in fake.seen))
        check("first net 0", r1["net_up_kbps"] == 0.0 and r1["net_down_kbps"] == 0.0)
        check("battery None", r1["battery_percent"] is None)
        check("rss/cores", r1["proc_rss_mb"] == 100.0 and r1["cpu_per_core"] == [10.0, 20.0])
        fake.sent = 10 * 1024
        clock["t"] = 102.0
        r2 = sensors.get_system_telemetry()
        check("net kbps", r2["net_up_kbps"] == 5.0 and r2["net_down_kbps"] == 10.0)
        fake.battery = types.SimpleNamespace(percent=77)
        check("battery value", sensors.get_system_telemetry()["battery_percent"] == 77.0)
        fake.fail = True
        r3 = sensors.get_system_telemetry()
        check("offline", r3["status"] == "OFFLINE" and r3["cpu_percent"] == 0)
    finally:
        sensors._psutil = orig_ps
        _t.monotonic = orig_mono
        sensors._prev_net = None


def t_pins():
    g = pathlib.Path("modules/governor.py").read_text(encoding="utf-8")
    s = pathlib.Path("sensors.py").read_text(encoding="utf-8")
    check("governor pins", "time.sleep" not in g and "os.getenv" not in g and "requests" not in g)
    check("sensors pins", "timeout=5" in s and "interval=0.1" not in s)


def run_group(name, fn):
    global total
    try:
        r = fn()
        if asyncio.iscoroutine(r):
            asyncio.run(r)
    except Exception:
        import traceback
        total += 1
        print(f"FAILED: {name} raised")
        traceback.print_exc(file=sys.stdout)


if __name__ == "__main__":
    for n, f in [("throttle", t_throttle_restore), ("lag", t_lag), ("telemetry", t_telemetry),
                 ("boom", t_boom), ("run", t_run), ("sensors", t_sensors), ("pins", t_pins)]:
        run_group(n, f)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
