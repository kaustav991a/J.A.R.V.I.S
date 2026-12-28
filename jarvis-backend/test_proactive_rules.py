import modules.utf8_stdout  # noqa: F401
import ast
import asyncio
import pathlib
import sys
import time
import traceback
import types

import background_monitor as bm
from background_monitor import GREETING_LINES, ProactiveAgent
from modules.config import BACKEND_DIR, get_settings
from modules.contracts import Ev, Priority, Source, VoiceState, make_event
from modules.orchestrator import Orchestrator

passed = 0
total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
    else:
        print(f"FAILED: {name} {detail}")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeBus:
    def __init__(self):
        self.events = []
        self.handlers = {}

    def publish(self, e):
        self.events.append(e)
        return e

    def subscribe(self, pattern, handler, *, name, **kw):
        self.handlers[pattern] = handler
        return lambda: self.handlers.pop(pattern, None)

    async def fire(self, evt):
        await self.handlers[evt.type](evt)

    def of(self, ev):
        return [e for e in self.events if e.type == ev]


class FakeOrch:
    def __init__(self, state=VoiceState.STANDBY):
        self.state = state

    def voice_state(self):
        return self.state


SETTINGS = types.SimpleNamespace(jarvis_greet_after_s=600.0, jarvis_greet_cooldown_s=1800.0)


def presence(identity, away_s=700.0, event="arrived"):
    return make_event(Ev.VISION_PRESENCE, Source.VISION,
                      {"event": event, "identity": identity, "people": 1, "away_s": away_s})


def telemetry(cpu=10.0, ram=10.0, status="NOMINAL"):
    return make_event(Ev.SYS_TELEMETRY, Source.SYSTEM,
                      {"cpu_percent": cpu, "ram_percent": ram, "status": status})


def tool_result(**p):
    base = {"tool": "worker", "ok": True}
    base.update(p)
    return make_event(Ev.TOOL_RESULT, Source.TOOL, base)


def mk(state=VoiceState.STANDBY, queue=None, top=("chrome.exe", 80.0)):
    clock = Clock()
    bus = FakeBus()
    orch = FakeOrch(state)
    spoken = []
    phone = []

    async def speak(text):
        spoken.append(text)

    async def broadcast(payload):
        pass

    agent = ProactiveAgent(broadcast, speak, None, clock=clock, settings_fn=lambda: SETTINGS,
                           queue_results_fn=lambda: list(queue or []),
                           top_process_fn=lambda kind: top)

    async def alert_phone(msg):
        phone.append(msg)

    agent._alert_phone = alert_phone
    agent.attach(bus, orch)
    return agent, bus, orch, clock, spoken, phone


async def t_greeting():
    agent, bus, orch, clock, spoken, _ = mk()
    await bus.fire(presence("KAUSTAV"))
    st = bus.of(Ev.STIMULUS)
    check("one greeting on arrival", len(st) == 1, str(len(st)))
    g = st[0] if st else None
    check("greeting kind", g is not None and g.payload["kind"] == "greeting")
    check("greeting text from fixed list",
          g is not None and any(g.payload["say"] == line for line in GREETING_LINES), str(g and g.payload["say"]))
    check("fixed list contains the canonical line", "Welcome back, Sir." in GREETING_LINES)
    check("greeting ttl is 20 s", g is not None and g.ttl_s == 20.0)
    check("greeting priority is PROACTIVE", g is not None and g.priority == Priority.PROACTIVE)
    check("greeting cooldown_s carried", g is not None and g.payload["cooldown_s"] == 1800.0)
    check("no 'completed while away' line with an empty queue",
          g is not None and "While you were away" not in g.payload["say"])
    check("greeting did not call speak_callback", spoken == [])
    clock.t += 120
    await bus.fire(presence("KAUSTAV"))
    check("none inside the cooldown", len(bus.of(Ev.STIMULUS)) == 1)
    clock.t += 1800
    await bus.fire(presence("KAUSTAV"))
    check("again after the cooldown", len(bus.of(Ev.STIMULUS)) == 2)
    check("real settings defaults are 600/1800",
          get_settings().jarvis_greet_after_s == 600.0 and get_settings().jarvis_greet_cooldown_s == 1800.0)


async def t_guards():
    for ident in (None, "", "UNKNOWN", "MOUSUMI", "stranger"):
        agent, bus, *_ = mk()
        await bus.fire(presence(ident))
        check(f"no greeting for identity {ident!r}", bus.of(Ev.STIMULUS) == [])
    agent, bus, *_ = mk()
    await bus.fire(presence("KAUSTAV", away_s=599.0))
    check("none when away_s below threshold", bus.of(Ev.STIMULUS) == [])
    await bus.fire(presence("KAUSTAV", away_s=600.0))
    check("fires at exactly the threshold", len(bus.of(Ev.STIMULUS)) == 1)
    agent, bus, *_ = mk()
    await bus.fire(presence("KAUSTAV", event="identified"))
    check("only 'arrived' greets", bus.of(Ev.STIMULUS) == [])
    for st in (VoiceState.LISTENING, VoiceState.THINKING, VoiceState.SPEAKING,
               VoiceState.EXECUTING, VoiceState.LOCKDOWN, VoiceState.AUTH):
        agent, bus, orch, *_ = mk(state=st)
        await bus.fire(presence("KAUSTAV"))
        check(f"no greeting while {st.value}", bus.of(Ev.STIMULUS) == [])
    # a refused greeting must not consume the cooldown
    agent, bus, orch, clock, *_ = mk(state=VoiceState.LISTENING)
    await bus.fire(presence("KAUSTAV"))
    orch.state = VoiceState.STANDBY
    await bus.fire(presence("KAUSTAV"))
    check("blocked greeting does not burn the cooldown", len(bus.of(Ev.STIMULUS)) == 1)


async def t_queue_line():
    agent, bus, *_ = mk(queue=[{"title": "overnight build", "status": "done"}])
    await bus.fire(presence("KAUSTAV", away_s=899.0))
    check("under a quarter of an hour: a greeting and no more",
          "While you were away" not in bus.of(Ev.STIMULUS)[0].payload["say"])
    agent, bus, *_ = mk(queue=[{"title": "overnight build", "status": "done"},
                               {"title": "x", "status": "failed"}])
    await bus.fire(presence("KAUSTAV", away_s=900.0))
    say = bus.of(Ev.STIMULUS)[0].payload["say"]
    check("completed-while-away line with one result", "'overnight build' completed" in say, say)
    agent, bus, *_ = mk(queue=[{"title": "a", "status": "done"}, {"title": "b", "status": "done"}])
    await bus.fire(presence("KAUSTAV", away_s=900.0))
    check("count line with two results", "2 queued tasks completed" in bus.of(Ev.STIMULUS)[0].payload["say"])
    agent, bus, *_ = mk(queue=[{"title": "a", "status": "failed"}])
    await bus.fire(presence("KAUSTAV", away_s=900.0))
    check("failed-only queue adds no line", "While you were away" not in bus.of(Ev.STIMULUS)[0].payload["say"])


async def t_hud_wake():
    agent, bus, orch, clock, spoken, _ = mk(state=VoiceState.OFFLINE)
    await bus.fire(presence("KAUSTAV"))
    hud = bus.of(Ev.HUD_STATE)
    check("HUD wake published on arrival while OFFLINE", len(hud) == 1)
    check("hud_phase attentive", bool(hud) and hud[0].payload == {"hud_phase": "attentive"}, str(hud and hud[0].payload))
    check("OFFLINE wake does not speak or stimulate", bus.of(Ev.STIMULUS) == [] and spoken == [])
    check("nothing but HUD_STATE published (no unlock / auth / voice state)",
          {e.type for e in bus.events} == {Ev.HUD_STATE})
    agent, bus, *_ = mk(state=VoiceState.OFFLINE)
    await bus.fire(presence("UNKNOWN"))
    check("wake-the-HUD needs no identity", len(bus.of(Ev.HUD_STATE)) == 1)
    agent, bus, *_ = mk(state=VoiceState.STANDBY)
    await bus.fire(presence("KAUSTAV"))
    check("no HUD wake outside OFFLINE", bus.of(Ev.HUD_STATE) == [])


async def t_threshold():
    agent, bus, orch, clock, spoken, phone = mk(top=("chrome.exe", 77.0))
    for dt, want in ((0, 0), (10, 0), (59, 0), (60, 1), (75, 1), (150, 1)):
        clock.t = 1000.0 + dt
        await bus.fire(telemetry(cpu=99.0))
        n = len(bus.of(Ev.STIMULUS))
        check(f"critical t+{dt}s -> {want} alerts", n == want, str(n))
    st = bus.of(Ev.STIMULUS)[0]
    check("alert names the top process", "chrome.exe" in st.payload["say"], st.payload["say"])
    check("alert is a threshold stimulus at PROACTIVE", st.payload["kind"] == "threshold"
          and st.priority == Priority.PROACTIVE)
    check("threshold alert did not call speak_callback", spoken == [])
    check("he is at the desk: his phone stays out of it", phone == [], str(phone))
    clock.t = 1100.0
    await bus.fire(telemetry(cpu=40.0))
    clock.t = 1110.0
    await bus.fire(telemetry(cpu=99.0))
    clock.t = 1169.0
    await bus.fire(telemetry(cpu=99.0))
    check("re-armed: not before 60 s sustained", len(bus.of(Ev.STIMULUS)) == 1)
    clock.t = 1170.0
    await bus.fire(telemetry(cpu=99.0))
    check("re-armed after recovery, but the same news within the hour is not news",
          len(bus.of(Ev.STIMULUS)) == 1)
    agent.was_absent = True
    for t, cpu in ((4700.0, 40.0), (4710.0, 99.0), (4770.0, 99.0)):
        clock.t = t
        await bus.fire(telemetry(cpu=cpu))
    check("an hour later it fires again", len(bus.of(Ev.STIMULUS)) == 2)
    check("...and he is away now: pushed to the phone once", len(phone) == 1, str(phone))
    # a dip below critical mid-way resets the 60 s window
    agent, bus, orch, clock, *_ = mk()
    clock.t = 0.0
    await bus.fire(telemetry(ram=97.0))
    clock.t = 20.0
    await bus.fire(telemetry(ram=10.0))
    clock.t = 40.0
    await bus.fire(telemetry(ram=97.0))
    clock.t = 70.0
    await bus.fire(telemetry(ram=97.0))
    check("a dip resets the sustain window", bus.of(Ev.STIMULUS) == [])
    clock.t = 100.0
    await bus.fire(telemetry(ram=97.0))
    check("RAM critical sustained fires and says memory",
          len(bus.of(Ev.STIMULUS)) == 1 and "memory" in bus.of(Ev.STIMULUS)[0].payload["say"])
    agent, bus, orch, clock, *_ = mk()
    clock.t = 0.0
    await bus.fire(telemetry(status="CRITICAL"))
    clock.t = 61.0
    await bus.fire(telemetry(status="CRITICAL"))
    check("status CRITICAL alone counts", len(bus.of(Ev.STIMULUS)) == 1)
    agent, bus, orch, clock, *_ = mk(top=None)
    clock.t = 0.0
    await bus.fire(telemetry(cpu=99.0))
    clock.t = 61.0
    await bus.fire(telemetry(cpu=99.0))
    check("no process found still alerts", len(bus.of(Ev.STIMULUS)) == 1)


async def t_task_done():
    agent, bus, orch, clock, spoken, _ = mk()
    await bus.fire(tool_result(task_id="t1", title="overnight build", kind="task_done"))
    st = bus.of(Ev.STIMULUS)
    check("task done -> one stimulus", len(st) == 1)
    check("task done at priority TASK", bool(st) and st[0].priority == Priority.TASK)
    check("task done names the task", bool(st) and "overnight build" in st[0].payload["say"])
    check("task done kind", bool(st) and st[0].payload["kind"] == "task_done")
    await bus.fire(tool_result(tool="open_app", ok=True))
    check("an ordinary tool result is not announced", len(bus.of(Ev.STIMULUS)) == 1)
    await bus.fire(tool_result(task_id="t2", kind="task_done", ok=False))
    check("a failed completion is not announced as done", len(bus.of(Ev.STIMULUS)) == 1)
    check("task done did not call speak_callback", spoken == [])


class ThreadsafeBus:
    """Bus stand-in for the producers (worker / ScheduleDaemon): publish_threadsafe only."""

    def __init__(self, boom=False):
        self.events = []
        self.boom = boom

    def publish_threadsafe(self, e):
        if self.boom:
            raise RuntimeError("loop closed")
        self.events.append(e)


async def t_threshold_voice_suppression():
    # CPU 99% while THINKING / EXECUTING never alerts, however long
    for st in (VoiceState.THINKING, VoiceState.EXECUTING):
        agent, bus, orch, clock, *_ = mk(state=st)
        for dt in range(0, 121, 10):
            clock.t = 1000.0 + dt
            await bus.fire(telemetry(cpu=99.0))
        check(f"CPU 99% for 120 s while {st.value} -> no alert", bus.of(Ev.STIMULUS) == [])
    # ...and the sustain clock restarts when the state returns: a full 60 s outside
    agent, bus, orch, clock, *_ = mk(state=VoiceState.THINKING)
    for dt in range(0, 120, 10):
        clock.t = 1000.0 + dt
        await bus.fire(telemetry(cpu=99.0))
    orch.state = VoiceState.STANDBY
    clock.t = 1120.0
    await bus.fire(telemetry(cpu=99.0))
    check("no alert the instant the state returns to STANDBY", bus.of(Ev.STIMULUS) == [])
    clock.t = 1179.0
    await bus.fire(telemetry(cpu=99.0))
    check("still none 59 s after leaving THINKING", bus.of(Ev.STIMULUS) == [])
    clock.t = 1180.0
    await bus.fire(telemetry(cpu=99.0))
    st_ = bus.of(Ev.STIMULUS)
    check("one alert after 60 s sustained outside the suppressed states", len(st_) == 1)
    check("alert text states the real sustain time (60 seconds)",
          bool(st_) and "60 seconds" in st_[0].payload["say"] and "CPU" in st_[0].payload["say"],
          str(st_ and st_[0].payload["say"]))
    # entering THINKING mid-window resets the CPU clock too
    agent, bus, orch, clock, *_ = mk(state=VoiceState.STANDBY)
    clock.t = 0.0
    await bus.fire(telemetry(cpu=99.0))
    orch.state = VoiceState.THINKING
    clock.t = 50.0
    await bus.fire(telemetry(cpu=99.0))
    orch.state = VoiceState.STANDBY
    clock.t = 65.0
    await bus.fire(telemetry(cpu=99.0))
    check("a THINKING interlude does not bank earlier CPU time", bus.of(Ev.STIMULUS) == [])
    # RAM is NOT suppressed by voice state
    agent, bus, orch, clock, *_ = mk(state=VoiceState.THINKING)
    clock.t = 0.0
    await bus.fire(telemetry(ram=97.0))
    clock.t = 59.0
    await bus.fire(telemetry(ram=97.0))
    check("RAM 97% for 59 s while THINKING -> no alert yet", bus.of(Ev.STIMULUS) == [])
    clock.t = 60.0
    await bus.fire(telemetry(ram=97.0))
    st_ = bus.of(Ev.STIMULUS)
    check("RAM 97% for 60 s while THINKING -> one alert", len(st_) == 1)
    check("RAM alert says memory and 60 seconds",
          bool(st_) and "memory" in st_[0].payload["say"] and "60 seconds" in st_[0].payload["say"])
    # RAM + CPU hot under THINKING names RAM
    agent, bus, orch, clock, *_ = mk(state=VoiceState.EXECUTING)
    clock.t = 0.0
    await bus.fire(telemetry(cpu=99.0, ram=96.0))
    clock.t = 60.0
    await bus.fire(telemetry(cpu=99.0, ram=96.0))
    check("hot RAM during suppressed CPU is reported as memory",
          len(bus.of(Ev.STIMULUS)) == 1 and "memory" in bus.of(Ev.STIMULUS)[0].payload["say"])
    check("sustain constant is 60 s, and one alert an hour",
          bm.CRITICAL_SUSTAIN_S == 60.0 and bm.HEALTH_COOLDOWN_S == 3600.0)


async def t_task_done_source():
    from modules import event_bus as eb
    from modules import worker_loop
    saved = eb._BUS
    try:
        fb = ThreadsafeBus()
        eb.set_bus(fb)
        check("publish helper reports True with a bus", worker_loop.publish_task_done("t9", "nightly", True) is True)
        evts = fb.events
        check("one TOOL_RESULT published", len(evts) == 1 and evts[0].type == Ev.TOOL_RESULT)
        p = evts[0].payload if evts else {}
        check("payload kind/title/ok/task_id",
              p.get("kind") == "task_done" and p.get("title") == "nightly" and p.get("ok") is True
              and p.get("task_id") == "t9", str(p))
        agent, bus, orch, clock, spoken, _ = mk()
        await bus.fire(evts[0])
        st = bus.of(Ev.STIMULUS)
        check("worker event reaches the rule: one TASK stimulus",
              len(st) == 1 and st[0].priority == Priority.TASK and "nightly" in st[0].payload["say"])
        check("stimulus dedups on the task id", bool(st) and st[0].dedup_key == "task_done:t9")
        fb.events.clear()
        worker_loop.publish_task_done("t10", "broken", False)
        await bus.fire(fb.events[0])
        check("a FAILED task publishes ok=False and yields no stimulus",
              fb.events[0].payload["ok"] is False and len(bus.of(Ev.STIMULUS)) == 1)
        # no bus / dead bus: never raises
        eb.set_bus(None)
        try:
            r = worker_loop.publish_task_done("t11", "x", True)
            ok = r is False
        except Exception:  # noqa: BLE001
            ok = False
        check("no bus -> silent no-op, no raise", ok)
        eb.set_bus(ThreadsafeBus(boom=True))
        try:
            ok = worker_loop.publish_task_done("t12", "x", True) is False
        except Exception:  # noqa: BLE001
            ok = False
        check("a dead bus never raises into the worker", ok)
        # the real worker: exactly one event per completed task, one desk line at most
        for use_bus in (True, False):
            fb = ThreadsafeBus()
            eb.set_bus(fb if use_bus else None)
            said, executed = [], []

            async def execute_fn(action, *a, **kw):
                executed.append(action)
                return {"result": "ok", "state": "COMPLETED"}

            async def speak(line):
                said.append(line)

            async def broadcast(payload):
                pass

            w = worker_loop.OvernightWorker(execute_fn, broadcast, speak, lambda: True, lambda: "KAUSTAV")
            real_q, real_g = worker_loop.task_queue, worker_loop.governance_manager

            class Q:
                def __getattr__(self, name):
                    return lambda *a, **k: None

            class G:
                def get_tier(self, atype):
                    return "BLOCK" if atype == "nope" else "AUTO"

            worker_loop.task_queue, worker_loop.governance_manager = Q(), G()
            try:
                await w._run_task({"id": "tid1", "title": "do a thing",
                                   "actions": [{"action_type": "x", "target": ""}]})
                about = lambda: [e for e in fb.events if e.payload.get("kind") == "task_done"]  # noqa: E731
                n_done = len(about())
                await w._run_task({"id": "tid2", "title": "blocked thing",
                                   "actions": [{"action_type": "nope", "target": ""}]})
            finally:
                worker_loop.task_queue, worker_loop.governance_manager = real_q, real_g
            tag = "bus" if use_bus else "no bus"
            if use_bus:
                check("bus: exactly one event for the completed task", n_done == 1, str(n_done))
                check("bus: the blocked/failed task adds one ok=False event",
                      len(about()) == 2 and about()[1].payload["ok"] is False
                      and about()[1].payload["task_id"] == "tid2")
                check("bus: completion is not spoken a second time at the desk",
                      not any("completed the task" in s for s in said), str(said))
            else:
                check("no bus: old path still speaks the completion once",
                      len([s for s in said if "completed the task" in s]) == 1, str(said))
            check(f"{tag}: failure line unchanged ('blocked by policy')",
                  any("blocked by policy" in s for s in said))
    finally:
        eb.set_bus(saved)


async def t_schedule_reminders():
    from modules import event_bus as eb
    from modules import owner_notify
    loop = asyncio.get_running_loop()
    spoke, phoned = [], []
    upcoming = [{"id": "ev1", "summary": "Standup", "minutes_until": 7}]

    class FakeCal:
        def get_upcoming(self, minutes=15):
            return list(upcoming)

    fake_speaker = _FakeSpeaker("speaker")

    async def speak_text(m):
        spoke.append(m)

    fake_speaker.speak_text = speak_text
    fake_cal = types.ModuleType("modules.calendar_agent")
    fake_cal.CalendarAgent = FakeCal
    fake_cal.is_calendar_available = lambda: True

    async def send_to_phone(m):
        phoned.append(m)
        return True

    saved_mods = {k: sys.modules.get(k) for k in ("speaker", "modules.calendar_agent")}
    saved_phone, saved_bus = owner_notify.send_to_phone, eb._BUS
    sys.modules["speaker"], sys.modules["modules.calendar_agent"] = fake_speaker, fake_cal
    owner_notify.send_to_phone = send_to_phone
    try:
        online = {"v": True}
        d = bm.ScheduleDaemon(loop, "KAUSTAV", is_online_fn=lambda: online["v"])
        fb = ThreadsafeBus()
        eb.set_bus(fb)
        await asyncio.to_thread(d._check_schedule)
        await asyncio.sleep(0.05)
        st = [e for e in fb.events if e.type == Ev.STIMULUS]
        check("reminder publishes ONE stimulus", len(st) == 1, str(len(st)))
        s = st[0] if st else None
        check("reminder is TASK-class with a ttl and a per-reminder dedup key",
              s is not None and s.priority == Priority.TASK and s.ttl_s and s.ttl_s > 0
              and s.dedup_key == "reminder:ev1", str(s and (s.priority, s.ttl_s, s.dedup_key)))
        check("reminder says the meeting and is kind 'reminder' with a hud",
              s is not None and "Standup" in s.payload["say"] and s.payload["kind"] == "reminder"
              and s.payload["hud"] is not None)
        check("with a bus the desk speaker is not called", spoke == [])
        check("online reminder sends no phone push", phoned == [])
        await asyncio.to_thread(d._check_schedule)
        check("the same reminder is not published twice", len([e for e in fb.events]) == 1)
        # one stimulus -> one spoken line even if re-delivered (orchestrator dedup)
        out = []

        async def say(t):
            out.append(t)

        ob = Orchestrator(FakeBus(), speak=say)
        await ob.handle(s)
        await ob.handle(s.model_copy(update={"id": "dup"}))
        check("orchestrator speaks the reminder once", len(out) == 1, str(out))
        # offline: stimulus + phone leg kept
        upcoming[:] = [{"id": "ev2", "summary": "Dentist", "minutes_until": 6}]
        online["v"] = False
        await asyncio.to_thread(d._check_schedule)
        await asyncio.sleep(0.05)
        check("offline: still one stimulus for the new reminder", len(fb.events) == 2)
        check("offline: phone leg kept", len(phoned) == 1 and "Dentist" in phoned[0], str(phoned))
        # no bus: speak_callback-style fallback to the speaker only
        eb.set_bus(None)
        online["v"] = True
        upcoming[:] = [{"id": "ev3", "summary": "Lunch", "minutes_until": 8}]
        await asyncio.to_thread(d._check_schedule)
        await asyncio.sleep(0.05)
        check("no bus: falls back to the speaker once", len(spoke) == 1 and "Lunch" in spoke[0], str(spoke))
        check("no bus: nothing published", len(fb.events) == 2)
        # a dead bus also falls back
        eb.set_bus(ThreadsafeBus(boom=True))
        upcoming[:] = [{"id": "ev4", "summary": "Gym", "minutes_until": 9}]
        await asyncio.to_thread(d._check_schedule)
        await asyncio.sleep(0.05)
        check("dead bus: falls back, reminder not lost", len(spoke) == 2 and "Gym" in spoke[1], str(spoke))
    finally:
        eb.set_bus(saved_bus)
        owner_notify.send_to_phone = saved_phone
        for k, v in saved_mods.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def t_reminder_source_pins():
    root = pathlib.Path(BACKEND_DIR)
    src = (root / "background_monitor.py").read_text(encoding="utf-8")
    daemon = src.split("class ScheduleDaemon")[1]
    check("ScheduleDaemon resolves the bus lazily and publishes via publish_threadsafe",
          "get_bus" in daemon and "publish_threadsafe" in daemon)
    check("ScheduleDaemon reminder is a STIMULUS with a per-reminder dedup key",
          "Ev.STIMULUS" in daemon and 'f"reminder:{evt_id}"' in daemon)
    routines = (root / "modules" / "routines.py").read_text(encoding="utf-8")
    check("Morning Briefing (RoutineEngine) still speaks via speak_callback, off the bus",
          "STIMULUS" not in routines and "get_bus" not in routines and "speak" in routines)
    main_src = (root / "main.py").read_text(encoding="utf-8")
    check("main.py builds RoutineEngine with global_speak and the shared budget",
          "engine.execute, global_speak, budget=_budget" in main_src)
    wl = (root / "modules" / "worker_loop.py").read_text(encoding="utf-8")
    check("worker publishes through publish_threadsafe", "publish_threadsafe" in wl and "task_done" in wl)


class _FakeSpeaker(types.ModuleType):
    is_system_speaking = False


def quiet(agent):
    """Park every non-security branch so a full _check_cycle touches nothing live."""
    agent.is_focus_mode_active = True
    agent.last_health_alert_time = time.time()
    agent.last_weather = None
    return agent


async def t_security_and_f19():
    saved_speaker = sys.modules.get("speaker")
    saved_sensors = bm.sensors

    async def no_weather():
        return None

    bm.sensors = types.SimpleNamespace(get_weather_data=no_weather,
                                       get_system_telemetry=lambda: {})
    sys.modules["speaker"] = _FakeSpeaker("speaker")
    cache = bm.shared_optical_cache
    keys = ("camera_active", "intruder_detected", "people_in_view", "user_absent", "last_known_user")
    saved = {k: cache.get(k, "<unset>") for k in keys}
    try:
        cache["camera_active"] = True
        cache["intruder_detected"] = True
        cache["people_in_view"] = set()
        cache["user_absent"] = False
        cache["last_known_user"] = None
        agent, bus, orch, clock, spoken, phone = mk()
        quiet(agent)
        # greeting cooldown active: greet first, then the intruder must still fire
        await bus.fire(presence("KAUSTAV"))
        check("setup: greeting cooldown is running", agent._last_greet_t is not None)
        agent._last_known_person_t = 0.0      # owner long gone (outside grace)
        await agent._check_cycle()
        check("first intruder reading is held (streak)", bus.of(Ev.STIMULUS)[1:] == [])
        await agent._check_cycle()
        sec = [e for e in bus.of(Ev.STIMULUS) if e.payload["kind"] == "intruder"]
        check("confirmed intruder fires during a greeting cooldown", len(sec) == 1)
        check("intruder at SAFETY priority", bool(sec) and sec[0].priority == Priority.SAFETY)
        check("intruder never shares the greeting dedup key",
              bool(sec) and sec[0].dedup_key == "intruder" and sec[0].dedup_key != bus.of(Ev.STIMULUS)[0].dedup_key)
        check("intruder says what it did not do", bool(sec) and "network setting" in sec[0].payload["say"])
        check("intruder alerts the phone", len(phone) == 1)
        check("intruder did not call speak_callback", spoken == [])
        await agent._check_cycle()
        check("intruder alerted once, not every cycle",
              len([e for e in bus.of(Ev.STIMULUS) if e.payload["kind"] == "intruder"]) == 1)
        # F-19 grace: a known person identified recently suppresses the alarm
        agent2, bus2, *_ = mk()
        quiet(agent2)
        agent2._last_known_person_t = time.time()
        for _ in range(4):
            await agent2._check_cycle()
        check("F-19 grace still holds (owner seen recently)", bus2.of(Ev.STIMULUS) == [])
        # ...and a presence event stamps that grace (move, not re-derive)
        agent3, bus3, *_ = mk()
        quiet(agent3)
        await bus3.fire(presence("KAUSTAV", away_s=0.0))
        check("a known arrival stamps the F-19 grace", time.time() - agent3._last_known_person_t < 5)
        for _ in range(4):
            await agent3._check_cycle()
        check("...so the following intruder readings are held", [
            e for e in bus3.of(Ev.STIMULUS) if e.payload["kind"] == "intruder"] == [])
        # F-19 streak: a single reading never alarms
        agent4, bus4, *_ = mk()
        quiet(agent4)
        await agent4._check_cycle()
        check("F-19 streak: one reading is not a verdict", bus4.of(Ev.STIMULUS) == [])
    finally:
        for k, v in saved.items():
            if v == "<unset>":
                cache.pop(k, None)
            else:
                cache[k] = v
        bm.sensors = saved_sensors
        if saved_speaker is None:
            sys.modules.pop("speaker", None)
        else:
            sys.modules["speaker"] = saved_speaker


async def t_no_speak_callback_and_fallback():
    agent, bus, orch, clock, spoken, phone = mk()
    real_sleep = asyncio.sleep

    async def fast_sleep(_s, *a, **k):
        await real_sleep(0)

    bm.asyncio.sleep = fast_sleep
    try:
        await agent._trigger_event("Sir, CPU is high.", critical=True, dedup_key="threshold:cpu")
        await agent._trigger_event("A calm remark.")
    finally:
        bm.asyncio.sleep = real_sleep
    st = bus.of(Ev.STIMULUS)
    check("_trigger_event publishes stimuli", len(st) == 2)
    check("_trigger_event never called speak_callback with a bus", spoken == [])
    check("critical trigger keeps its threshold dedup key", st[0].dedup_key == "threshold:cpu")
    # no bus: not attached -> the legacy path still speaks (nothing is lost)
    loose = ProactiveAgent(lambda p: asyncio.sleep(0), lambda t: asyncio.sleep(0))
    check("attach(None) is safe and reports False", loose.attach(None) is False)
    said = []

    async def speak(t):
        said.append(t)

    async def bc(p):
        pass

    loose2 = ProactiveAgent(bc, speak)
    await loose2._say("hello", kind="proactive")
    check("with no bus the line falls back to speak_callback", said == ["hello"])
    check("detach is safe", agent.detach() is None and agent._bus is None)


async def t_orchestrator_integration():
    agent, bus, orch, clock, spoken, phone = mk()
    await bus.fire(presence("KAUSTAV"))
    greeting = bus.of(Ev.STIMULUS)[0]
    out = []

    async def say(text):
        out.append(text)

    ob = Orchestrator(FakeBus(), speak=say)
    v = await ob.handle(greeting)
    check("orchestrator speaks the greeting in STANDBY", v == "SPEAK" and out == [greeting.payload["say"]], f"{v} {out}")
    v = await ob.handle(greeting.model_copy(update={"id": "again", "seq": 99}))
    check("orchestrator dedups a second greeting inside the cooldown", v == "DROP")
    agent._last_known_person_t = 0.0
    sec = make_event(Ev.STIMULUS, Source.SYSTEM,
                     {"kind": "intruder", "say": "Security alert.", "cooldown_s": 60.0},
                     priority=Priority.SAFETY, ttl_s=30.0, dedup_key="intruder")
    v = await ob.handle(sec)
    check("intruder still spoken inside the greeting cooldown", v == "SPEAK" and out[-1] == "Security alert.", v)
    ob2 = Orchestrator(FakeBus(), speak=say)
    await ob2.set_voice_state(VoiceState.OFFLINE)
    v = await ob2.handle(greeting)
    check("a greeting while OFFLINE is HUD-only (SHOW)", v == "SHOW", v)
    v = await ob2.handle(sec.model_copy(update={"id": "s2"}))
    check("a SAFETY stimulus is still spoken while OFFLINE", v == "SPEAK", v)


async def t_real_bus():
    from modules.event_bus import EventBus
    bus = EventBus(asyncio.get_running_loop())
    got = []

    async def collect(e):
        got.append(e)

    bus.subscribe(Ev.STIMULUS, collect, name="test.collect")
    agent = ProactiveAgent(lambda p: asyncio.sleep(0), lambda t: asyncio.sleep(0),
                           settings_fn=lambda: SETTINGS, queue_results_fn=lambda: [])
    try:
        check("attach to a real bus", agent.attach(bus) is True)
        check("attach is idempotent", agent.attach(bus) is True and len(agent._unsubs) == 4)
        bus.publish(presence("KAUSTAV"))
        for _ in range(50):
            if got:
                break
            await asyncio.sleep(0.02)
        check("real bus: presence -> greeting stimulus", len(got) == 1 and got[0].payload["kind"] == "greeting")
        bus.publish(make_event(Ev.VOICE_STATE, Source.SYSTEM, {"state": "LISTENING"}))
        await asyncio.sleep(0.15)
        check("voice state tracked from the bus when no orchestrator", agent.voice_state() == VoiceState.LISTENING)
    finally:
        agent.detach()
        await bus.close()


def t_no_blocking_in_async():
    banned_attr = {("time", "sleep"), ("requests", "get"), ("requests", "post"), ("cv2", "VideoCapture"),
                   ("pyautogui", "click")}
    for rel in ("background_monitor.py", "modules/overwatch_agent.py"):
        tree = ast.parse((pathlib.Path(BACKEND_DIR) / rel).read_text(encoding="utf-8"))
        bad = []
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    base = node.func.value
                    if isinstance(base, ast.Name) and (base.id, node.func.attr) in banned_attr:
                        bad.append((fn.name, base.id, node.func.attr))
                    if node.func.attr == "join" and isinstance(base, ast.Name) and base.id in ("t", "thread"):
                        bad.append((fn.name, base.id, "join"))
                    if isinstance(base, ast.Name) and base.id == "psutil" and node.func.attr in (
                            "cpu_percent", "process_iter"):
                        bad.append((fn.name, "psutil", node.func.attr))
        check(f"no blocking call directly inside async def in {rel}", not bad, str(bad))


def t_source_pins():
    src = (pathlib.Path(BACKEND_DIR) / "background_monitor.py").read_text(encoding="utf-8")
    agent_src = src.split("class ScheduleDaemon")[0]
    check("speak_callback is only called by the no-bus fallback in _say",
          agent_src.count("await self.speak_callback(") == 1
          and "await self.speak_callback(message)" in agent_src.split("async def _say")[1].split("# rules:")[0])
    check("settings via get_settings, not os.getenv, in the new code",
          "get_settings" in src)


async def run_async():
    for name, fn in (("greeting", t_greeting), ("guards", t_guards), ("queue line", t_queue_line),
                     ("hud wake", t_hud_wake), ("threshold", t_threshold), ("task done", t_task_done),
                     ("threshold voice suppression", t_threshold_voice_suppression),
                     ("task done source", t_task_done_source),
                     ("schedule reminders", t_schedule_reminders),
                     ("security and F-19", t_security_and_f19),
                     ("speak_callback / fallback", t_no_speak_callback_and_fallback),
                     ("orchestrator", t_orchestrator_integration), ("real bus", t_real_bus)):
        try:
            await asyncio.wait_for(fn(), 20)
        except Exception:
            check(f"group {name} raised", False)
            print(traceback.format_exc())


if __name__ == "__main__":
    for name, fn in (("no blocking", t_no_blocking_in_async), ("source pins", t_source_pins),
                     ("reminder source pins", t_reminder_source_pins)):
        try:
            fn()
        except Exception:
            check(f"group {name} raised", False)
            print(traceback.format_exc())
    try:
        asyncio.run(run_async())
    except Exception:
        check("async runner raised", False)
        print(traceback.format_exc())
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
