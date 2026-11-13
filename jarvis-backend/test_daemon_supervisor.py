"""test_daemon_supervisor.py -- WP-1.7 harness (zero live I/O, fake clock, fake daemons)."""
import modules.utf8_stdout  # noqa: F401

import ast
import asyncio
import sys
import time
import traceback
from pathlib import Path

from modules.contracts import DaemonHealth, Ev
from modules.daemon_supervisor import DaemonSupervisor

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


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeThread:
    def __init__(self, alive=True):
        self.alive = alive

    def is_alive(self):
        return self.alive


class FakeSensor:
    name = "fakecam"
    BEAT_EVERY_S = 2.0

    def __init__(self, clock):
        self.clock = clock
        self._thread = FakeThread(True)
        self.last_beat = clock()
        self.starts = 0
        self.stops = 0

    def start(self):
        self.starts += 1
        self._thread = FakeThread(True)
        self.last_beat = self.clock()

    def stop(self, timeout=3.0):
        self.stops += 1

    def health(self):
        return DaemonHealth(name=self.name, state="running",
                            last_beat_age_s=self.clock() - self.last_beat)


def make_sup(clock, events, **kw):
    sup = DaemonSupervisor(publish=events.append, clock=clock, **kw)
    sup.alerts = []

    async def _alert(name):
        sup.alerts.append(name)
    sup._alert_owner = _alert
    return sup


def daemon_events(events, name=None):
    return [e for e in events if e.type == Ev.SYS_DAEMON
            and (name is None or e.payload.get("name") == name)]


async def t_sensor():
    clk, ev = Clock(), []
    sup = make_sup(clk, ev)
    s = FakeSensor(clk)
    sup.adopt_sensor(s)
    await sup.check_once()
    check("healthy sensor: no restart, no event", s.starts == 0 and not daemon_events(ev))
    clk.t += 10.0  # > 3 * BEAT_EVERY_S
    await sup.check_once()
    check("stalled sensor restarted once", s.starts == 1 and s.stops == 1, f"{s.starts}/{s.stops}")
    check("transition published once", len(daemon_events(ev, "fakecam")) == 1)
    clk.t += 1.0
    await sup.check_once()
    check("next healthy poll publishes nothing", len(daemon_events(ev, "fakecam")) == 1 and s.starts == 1)
    s._thread.alive = False
    await sup.check_once()
    check("dead sensor thread restarted", s.starts == 2)


async def t_thread():
    clk, ev = Clock(), []
    sup = make_sup(clk, ev)
    state = {"alive": False, "restarts": 0}

    def restart():
        state["restarts"] += 1
        state["alive"] = True
    sup.adopt_thread("thr", lambda: state["alive"], restart)
    await sup.check_once()
    check("dead thread daemon restarted once", state["restarts"] == 1)
    await sup.check_once()
    check("revived thread not restarted again", state["restarts"] == 1)
    check("thread transition published once", len(daemon_events(ev, "thr")) == 1)


async def t_tasks():
    clk, ev = Clock(), []
    sup = make_sup(clk, ev)
    spawned = {"crash": 0, "cancel": 0}

    async def crash():
        spawned["crash"] += 1
        raise RuntimeError("boom")

    async def forever():
        spawned["cancel"] += 1
        await asyncio.sleep(3600)

    tc = asyncio.create_task(crash())
    tx = asyncio.create_task(forever())
    sup.adopt("crashy", crash, tc)
    sup.adopt("cancelled", forever, tx)
    await asyncio.sleep(0.01)
    tx.cancel()
    await asyncio.gather(tc, tx, return_exceptions=True)
    await sup.check_once()
    await asyncio.sleep(0.02)
    check("crashed task restarted", spawned["crash"] == 2, str(spawned))
    check("cancelled task NOT restarted", spawned["cancel"] == 1)
    for d in sup._daemons.values():
        t = d["task"]
        if t is not None and not t.done():
            t.cancel()
        if t is not None:
            await asyncio.gather(t, return_exceptions=True)


async def t_cap():
    clk, ev = Clock(), []
    sup = make_sup(clk, ev, max_restarts=2)

    async def crash():
        raise RuntimeError("boom")

    sup.adopt("flaky", crash, asyncio.create_task(crash()))
    for _ in range(12):
        await asyncio.sleep(0.01)
        await sup.check_once()
    check("exactly one owner alert after cap", sup.alerts == ["flaky"], str(sup.alerts))
    failed = [e for e in daemon_events(ev, "flaky") if e.payload.get("state") == "failed"]
    check("exactly one failed SYS_DAEMON", len(failed) == 1, str(len(failed)))


async def t_decay():
    clk, ev = Clock(), []
    sup = make_sup(clk, ev)

    async def forever():
        await asyncio.sleep(3600)

    task = asyncio.create_task(forever())
    sup.adopt("steady", forever, task)
    d = sup._daemons["steady"]
    d["restarts"], d["last_restart"] = 2, clk()
    clk.t += sup.RESTART_DECAY_SECS + 1
    await sup.check_once()
    check("restart credit decays on fake clock", d["restarts"] == 1, str(d["restarts"]))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def t_stop_all():
    clk, ev = Clock(), []
    sup = make_sup(clk, ev)
    s = FakeSensor(clk)
    sup.adopt_sensor(s)
    stopped = {"thr": 0}
    sup.adopt_thread("thr", lambda: True, lambda: None,
                     stop=lambda: stopped.__setitem__("thr", stopped["thr"] + 1))

    async def stubborn():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            await asyncio.sleep(0.8)  # ignores cancellation for a while

    task = asyncio.create_task(stubborn())
    sup.adopt("stubborn", stubborn, task)
    await asyncio.sleep(0.01)
    t0 = time.monotonic()
    await sup.stop_all(timeout_s=0.3)
    dt = time.monotonic() - t0
    check("stop_all bounded despite stubborn task", dt < 0.75, f"{dt:.2f}s")
    check("stop_all stopped sensor and thread", s.stops == 1 and stopped["thr"] == 1)
    check("stop_all halts monitoring", sup.is_running is False)
    await asyncio.gather(task, return_exceptions=True)


def t_ast():
    tree = ast.parse(Path(__file__).with_name("main.py").read_text(encoding="utf-8"))
    life = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")

    def is_engine_ctor(n):
        return (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "ActionEngine")

    in_life = [n for n in ast.walk(life) if is_engine_ctor(n)]
    check("lifespan builds no ActionEngine", not in_life)
    module_level = [n for n in ast.walk(tree) if is_engine_ctor(n)]
    check("exactly one ActionEngine() in main.py", len(module_level) == 1, str(len(module_level)))
    bare = []
    for n in ast.walk(life):
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call):
            f = n.value.func
            if isinstance(f, ast.Attribute) and f.attr == "create_task":
                bare.append(n.lineno)
    check("no bare create_task expression in lifespan", not bare, str(bare))
    src = ast.unparse(life)
    for needle in ("set_bus", "attach_bus", "Governor", "stop_all", "_BUS.close"):
        check(f"lifespan references {needle}", needle in src)


async def main():
    for fn in (t_sensor, t_thread, t_tasks, t_cap, t_decay, t_stop_all):
        try:
            await fn()
        except Exception:
            check(f"{fn.__name__} raised", False)
            traceback.print_exc(file=sys.stdout)
    try:
        t_ast()
    except Exception:
        check("t_ast raised", False)
        traceback.print_exc(file=sys.stdout)


if __name__ == "__main__":
    asyncio.run(main())
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
