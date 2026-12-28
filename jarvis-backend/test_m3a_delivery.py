import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m3a_delivery.py - every unprompted line goes through one door, and is true.

Sprint M3A. The real ProactiveAgent, ScheduleDaemon, OverwatchDaemon, RoutineEngine,
OvernightWorker and Orchestrator, in the fake room of test_absence_gate.py (no camera, no
microphone, no speaker, no network, no .env, no row in logs/). `Desk` adds the budget and
what he is doing.

It is written so that it also runs on the code before M3A: there the budget and the sensor
are simply ignored, and each table fails on what was said, not on a missing name.
"""
import ast
import asyncio
import contextlib
import datetime
import inspect
import io
import re
import sys
import threading
import time
import traceback
import types

import test_absence_gate as gate            # sets up the log folder, dotenv and Settings
from test_absence_gate import HERE, Room, at, lifespan

import background_monitor as bm
from modules import event_bus as eb
from modules import overwatch_agent, owner_notify, routines, worker_loop
from modules.contracts import Ev, Priority as P, Source, VoiceState as V, make_event

try:
    from modules.attention import Attention
    from modules.interruption_budget import InterruptionBudget
except ImportError:                          # before M3A
    Attention, InterruptionBudget = types.SimpleNamespace, None

LATER = datetime.timedelta
_checks = 0
_fails: "list[str]" = []
_OUT = sys.stdout                            # a check may run while a test captures the log


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=_OUT)


def build(cls, *args, **kw):
    """`cls`, without the arguments it did not have yet."""
    known = inspect.signature(cls.__init__).parameters
    return cls(*args, **{k: v for k, v in kw.items() if k in known})


class Desk(Room):
    def __init__(self, now, *, quiet="00:30-08:00", **seen):
        super().__init__(now)
        self.quiet, self.seen, self.order, self.composed = quiet, {"idle_s": 2.0, **seen}, [], []

    def __enter__(self):
        super().__enter__()
        room, speaker, brain = self, sys.modules["speaker"], types.ModuleType("brain")

        async def speak_text(text):
            room.said.append(text)
            room.order.append("voice")
            await asyncio.sleep(0)

        def synthesize_info_gen(**kw):
            room.composed.append(kw["raw_data"])
            yield "The model's wording, Sir."

        brain.synthesize_info_gen = synthesize_info_gen
        self._mod("brain", brain)
        speaker.speak_text = self.orch._speak = speak_text
        self.orch._clock = lambda: self.now.timestamp()
        handle = self.orch.handle

        async def handle_in_room_time(evt):          # an event is stamped with the real clock
            if evt.mono < 1e9:
                evt = evt.model_copy(update={"mono": self.now.timestamp()})
            return await handle(evt)

        self.orch.handle = handle_in_room_time
        self.orch._announce, self.orch._on_missed = self._broadcast, self._send_to_phone
        self.orch._attention_fn = lambda: Attention(**self.seen)
        self.budget = InterruptionBudget and InterruptionBudget(
            quiet_hours=self.quiet, clock=self.orch._clock, wall=lambda: self.now)
        self.orch.budget = self.budget
        self._set(bm, "THRESHOLD_COOLDOWN_S", 600.0) if hasattr(bm, "THRESHOLD_COOLDOWN_S") else None
        self._undo.append(lambda old=eb._BUS: setattr(eb, "_BUS", old))
        eb._BUS = self
        return self

    async def _broadcast(self, payload):
        await super()._broadcast(payload)
        self.order.append(payload.get("status"))

    def heard_or_seen(self):
        """Every line that reached him in any way, once each."""
        return self.said + [m for m in self.shown() if m not in self.said]

    async def turn(self, state):
        with contextlib.redirect_stdout(self.log):
            await self.orch.set_voice_state(state)

    async def quietly(self, coro):
        with contextlib.redirect_stdout(self.log):
            out = await coro
        await self.pump()
        return out

    async def reminder(self, title="Standup", online=True):
        """The real schedule daemon meets an event that starts in seven minutes."""
        cal = types.ModuleType("modules.calendar_agent")
        cal.is_calendar_available = lambda: True
        cal.CalendarAgent = lambda: types.SimpleNamespace(get_upcoming=lambda minutes: [
            {"id": title, "summary": title, "minutes_until": 7}])
        self._mod("modules.calendar_agent", cal)
        d = bm.ScheduleDaemon(asyncio.get_running_loop(), "KAUSTAV", is_online_fn=lambda: online)
        with contextlib.redirect_stdout(self.log):
            await asyncio.to_thread(d._check_schedule)
            await asyncio.sleep(0.02)
        await self.pump()

    def overwatch(self, cpu=99.0):
        room = self
        self._set(overwatch_agent, "psutil", types.SimpleNamespace(
            cpu_percent=lambda s: cpu, sensors_battery=lambda: None,
            virtual_memory=lambda: types.SimpleNamespace(percent=10.0, used=1, total=2)))
        self._set(overwatch_agent, "time", types.SimpleNamespace(time=lambda: room.now.timestamp()))
        self._set(overwatch_agent, "asyncio", types.SimpleNamespace(      # no pauses in here
            **{**vars(asyncio), "sleep": bm.asyncio.sleep}))
        if hasattr(overwatch_agent, "datetime"):
            self._set(overwatch_agent, "datetime", bm.datetime)
        return build(overwatch_agent.OverwatchDaemon, self._broadcast, self.main["global_speak"],
                     self.main["owner_engaged"], lambda: "KAUSTAV",
                     may_speak_fn=getattr(self.orch, "may_speak", None), budget=self.budget)

    def scheduler(self, **kw):
        ask = getattr(self.orch, "may_speak", None)
        kw.setdefault("may_speak", lambda kind: self.agent.owner_active() and ask(kind))
        return build(routines.RoutineEngine, None, self.main["global_speak"], budget=self.budget, **kw)

    async def day(self, engine, until, each=None):
        """run_scheduler(), one minute after the other, up to `until`."""
        class Over(BaseException):
            pass

        async def next_minute(_s):
            await self.pump()
            if each is not None:
                await each()
            self.now += LATER(minutes=1)
            if self.now >= until:
                raise Over

        self._set(routines, "asyncio", types.SimpleNamespace(
            sleep=next_minute, create_task=asyncio.create_task, to_thread=asyncio.to_thread))
        with contextlib.redirect_stdout(self.log), contextlib.suppress(Over):
            await engine.run_scheduler()
        await self.pump()


# ── "speaking" is said by whoever speaks ────────────────────────────────────
async def t_speaking_frame():
    with Desk(at(15)) as r:
        with contextlib.redirect_stdout(r.log):
            await r.agent._trigger_event("A calm remark.")
        check("speaking" not in r.order, f"handed over, not judged yet: the HUD is told nothing ({r.order})")
        await r.pump()
        check(r.order == ["speaking", "voice", "online"], f"approved: speaking, the line, standby ({r.order})")
        check(r.frames and r.frames[0].get("message") == "A calm remark.", "...with its words")
    for name, seen, state in (("his turn", {}, V.LISTENING), ("a call", {"in_call": True}, V.STANDBY),
                              ("focus mode", {"focus_mode": True}, V.STANDBY)):
        with Desk(at(15), **seen) as r:
            await r.turn(state)
            await r.quietly(r.agent._trigger_event("A calm remark."))
            check(r.said == [] and "speaking" not in r.order, f"{name}: no line and no phantom ({r.order})")
            check("A calm remark." in r.shown(), f"{name}: it is on the HUD ({r.shown()})")
    with Desk(at(15)) as r:
        for pri, kind in ((P.SAFETY, "intruder"), (P.PROACTIVE, "greeting"), (P.PROACTIVE, "absence")):
            await r.quietly(r.orch.handle(gate.stim(kind, pri)))
        check(len(r.said) == 3 and r.frames == [], f"alarm, greeting and lock keep their own frames ({r.frames})")
    with Desk(at(15)) as r:
        gate_open = asyncio.Event()
        speak = r.orch._speak

        async def slow(text):
            if not r.said:
                r.said.append(text)
                await gate_open.wait()
            else:
                await speak(text)

        r.orch._speak = slow
        first = asyncio.create_task(r.quietly(r.orch.handle(gate.stim("proactive", P.PROACTIVE, "One."))))
        await asyncio.sleep(0.01)
        await r.quietly(r.orch.handle(gate.stim("reminder", P.TASK, "Two.")))
        gate_open.set()
        await first
        await asyncio.sleep(0.02)
        check(r.said == ["One.", "Two."] and r.order == ["speaking", "speaking", "voice", "online"],
              f"a line that waits for another is not covered by the first one's standby ({r.order})")
    with Desk(at(15)) as r:
        rep = await r.quietly(owner_notify.notify_owner("The backup failed.", speak=True, phone=False))
        check(rep["hud"] and rep["tts"] and r.order[:2] == ["speaking", "voice"],
              f"notify_owner says so only when he speaks ({r.order})")
        await r.turn(V.THINKING)
        r.order.clear()
        await r.quietly(owner_notify.notify_owner("The backup failed again.", speak=True, phone=False))
        check("speaking" not in r.order, f"...and not through his turn ({r.order})")


# ── a reminder he could not hear ────────────────────────────────────────────
async def t_reminder_waits():
    for state in (V.LISTENING, V.THINKING, V.FOLLOWUP_LISTENING):
        with Desk(at(15)) as r:
            await r.turn(state)
            await r.reminder()
            check(r.said == [], f"{state.value}: a reminder does not talk over him")
            await r.quietly(r.orch.tick())
            check(r.said == [], "...however often it is looked at")
            await r.turn(V.STANDBY)
            for _ in range(3):
                await r.quietly(r.orch.tick())
            check(len(r.said) == 1 and "Standup" in r.said[0], f"...and is said once, after it ({r.said})")
            check(r.phone == [], "...his phone stays out of it")
    with Desk(at(15)) as r:
        await r.turn(V.LISTENING)
        await r.reminder()
        r.locked()
        await r.turn(V.STANDBY)
        for _ in range(3):
            await r.quietly(r.orch.tick())
        check(r.said == [] and len(r.phone) == 1 and "Standup" in r.phone[0],
              f"he left first: one message on his phone ({r.said}, {r.phone})")
    with Desk(at(15)) as r:
        await r.turn(V.EXECUTING)
        await r.reminder()
        r.now += LATER(minutes=3)                            # a long turn
        for _ in range(3):
            await r.quietly(r.orch.tick())
        check(r.said == [] and len(r.phone) == 1, f"it went stale while he talked: his phone ({r.phone})")
    with Desk(at(15)) as r:
        await r.turn(V.LISTENING)
        await r.quietly(r.orch.handle(gate.stim("proactive", P.PROACTIVE)))
        r.locked()
        await r.turn(V.STANDBY)
        await r.quietly(r.orch.tick())
        check(r.said == [] and r.phone == [], "a nudge neither waits nor follows him")


async def t_reminder_and_guest():
    title = "Oncology follow-up"
    with Desk(at(15), guest_present=True) as r:
        await r.reminder(title)
        check(len(r.said) == 1 and title not in r.said[0] and "appointment" in r.said[0],
              f"a guest hears that there is something, not what ({r.said})")
        check(not any(title in str(f.get("message")) for f in r.frames), "...nor does the speaking frame say it")
        check(any(title in str(e.payload) for e in r.events), "...he can read it")
    with Desk(at(15), guest_present=True) as r:
        await r.quietly(r.agent._on_tool_result(make_event(
            Ev.TOOL_RESULT, Source.TOOL, {"tool": "worker", "ok": True, "kind": "task_done", "title": title})))
        check(len(r.said) == 1 and title not in r.said[0], f"the name of a finished task is his too ({r.said})")
    with Desk(at(15)) as r:
        eb._BUS = None                                       # no bus: the old direct path
        bm.shared_optical_cache.update(people_in_view={"KAUSTAV", "Unknown Person"}, last_updated=time.time())
        await r.reminder(title)
        check(len(r.said) == 1 and title not in r.said[0], f"without a bus just the same ({r.said})")


# ── the sources that called the speaker themselves ──────────────────────────
async def t_direct_speakers():
    for state in (V.LISTENING, V.FOLLOWUP_LISTENING, V.THINKING):
        with Desk(at(22)) as r:
            await r.turn(state)
            await r.day(r.scheduler(), at(22, 2))
            check(r.said == [] and any("10 PM" in s for s in r.shown()),
                  f"22:00 in {state.value}: shown, not spoken over him ({r.said})")
    with Desk(at(22), focus_mode=True) as r:
        await r.day(r.scheduler(), at(22, 2))
        check(r.said == [], f"22:00 in focus mode: silent ({r.said})")
    with Desk(at(22)) as r:
        await r.day(r.scheduler(), at(22, 2))
        check(len(r.said) == 1 and r.order == ["speaking", "voice", "online"], f"22:00 otherwise: said ({r.order})")

    done = []
    item = {"id": "t1", "title": "nightly build", "status": worker_loop.task_queue.DONE}
    queue = types.SimpleNamespace(
        DONE=worker_loop.task_queue.DONE, NEEDS_CONFIRMATION=worker_loop.task_queue.NEEDS_CONFIRMATION,
        get_unreported_finished=lambda user=None: [item], mark_reported=done.append)

    def worker(r):
        r._set(worker_loop, "task_queue", queue)
        wired = {k.arg: ast.unparse(k.value) for n in ast.walk(lifespan()) if isinstance(n, ast.Call)
                 and ast.unparse(n.func) == "OvernightWorker" for k in n.keywords}["speak_fn"]
        ns = gate.lifted({"global_speak": r.main["global_speak"], "_Priority": P}, "report_speak")
        speak = ns.get(wired) or sys.modules["speaker"].speak_text
        return worker_loop.OvernightWorker(None, r._broadcast, speak, lambda: True, lambda: "KAUSTAV",
                                           owner_absent_fn=r.main["owner_absent"])

    with Desk(at(15)) as r:
        await r.turn(V.THINKING)
        await r.quietly(worker(r).report_pending())
        check(r.said == [], f"a report does not land on his turn ({r.said})")
        await r.turn(V.STANDBY)
        await r.quietly(r.orch.tick())
        check(len(r.said) == 1 and "nightly build" in r.said[0], f"...it follows it ({r.said})")
    for name, now, seen in (("quiet hours", at(3), {}), ("a call", at(15), {"in_call": True})):
        done.clear()
        with Desk(now, **seen) as r:
            w = worker(r)
            await r.quietly(w.report_pending())
            await r.quietly(w._announce("t1", "It is done, Sir.", {"status": "task_done"}))
            check(r.said == [] and r.phone == [] and done == [],
                  f"{name}: silent, no phone, and still to be told ({r.said}, {r.phone}, {done})")
    done.clear()
    with Desk(at(15), guest_present=True) as r:
        await r.quietly(worker(r).report_pending())
        check(len(r.said) == 1 and "nightly" not in r.said[0] and done == ["t1"],
              f"with a guest: there is news of a task ({r.said})")


# ── one briefing a day ──────────────────────────────────────────────────────
async def t_one_briefing():
    with Desk(at(7, 58)) as r:
        r.agent.session_start_time = 4e9
        await r.day(r.scheduler(), at(10, 5), each=r.cycle)
        said = [s for s in r.said if "Good morning" in s or "headlines" in s]
        check(len(said) == 1 and "A headline" in said[0], f"07:58 to 10:05, scheduler and agent: one ({said})")
        check(r.searches == 1, f"...and one news search ({r.searches})")
        again = r.scheduler()                                # J.A.R.V.I.S. restarted at nine
        r.now = at(9, 0)
        await r.day(again, at(9, 10))
        check(len([s for s in r.said if "Good morning" in s]) == 1, "a restart does not repeat it")
    with Desk(at(7, 58)) as r:
        r.agent.session_start_time = 4e9

        async def busy():
            r.seen["in_call"] = r.now < at(8, 20)
        await busy()
        await r.day(r.scheduler(), at(8, 40), each=busy)
        check(len(r.said) == 1 and r.searches == 1, f"in a call until 08:20: given after it ({r.said})")
    with Desk(at(7, 58), focus_mode=True) as r:
        await r.day(r.scheduler(), at(10, 5))
        check(r.said == [] and r.searches <= 1 and len([m for m in r.shown() if "Good morning" in m]) == 1,
              f"focus mode all morning: on the HUD, once, without a sound ({r.said}, {len(r.shown())})")
    with Desk(at(8), idle_s=7200.0) as r:
        r.leaves()
        bm.shared_optical_cache.update(user_absent=False)
        await r.day(r.scheduler(), at(8, 30))
        check(r.said == [] and r.searches == 0, f"nobody at the keyboard or in view: it waits ({r.said})")


async def t_honest_news():
    def news(result):
        class Search:
            __enter__ = lambda self: self  # noqa: E731
            __exit__ = lambda self, *exc: False  # noqa: E731

            def text(self, *a, **k):
                where.append(threading.current_thread() is threading.main_thread())
                if isinstance(result, Exception):
                    raise result
                return result
        return Search

    for name, result, want in (("the search fails", RuntimeError("no network"), "could not reach the news"),
                               ("it finds nothing", [], "came back empty"),
                               ("it finds something", [{"title": "Rain"}, {}], "Rain")):
        where = []
        with Desk(at(8)) as r:
            r._set(routines, "DDGS", news(result))
            await r.day(r.scheduler(), at(8, 1))
            text = " ".join(r.said)
            check(want in text, f"{name}: he says so ({text!r})")
            check("No significant" not in text, f"{name}: ...and not that nothing happened in the world")
            check(where == [False], f"{name}: the search does not block the event loop ({where})")


# ── once a night ────────────────────────────────────────────────────────────
async def t_one_late_night():
    late = re.compile(r"\b0?[1-4]:\d\d AM|past 0?[1-4] AM|late|sleep|rest|circadian|horizontal", re.I)

    async def night(**kw):
        r = Desk(at(0, 0), **kw)
        with r:
            r.agent.session_start_time = 4e9
            w = r.overwatch(cpu=5.0)
            while r.now < at(5, 0):
                await r.cycle(r.now + LATER(minutes=5))
                await r.quietly(w._check_cycle())
            lines = [m for m in r.shown() if late.search(m)]
            return [s for s in r.said if late.search(s) or "model" in s], lines, r.composed

    said, shown, composed = await night(quiet="")
    check(len(said) == 1, f"no quiet hours, working until five: told once ({len(said)})")
    check(composed == [], f"...and Overwatch has no second opinion ({len(composed)})")
    said, shown, _ = await night()
    check(said == [] and len(shown) == 1, f"the default quiet hours: one silent toast ({len(said)}, {len(shown)})")
    said, shown, _ = await night(quiet="", idle_s=3600.0)
    check(said == [] and shown == [], f"a machine left on is not a man awake ({said}, {shown})")


# ── CPU, RAM, disk ──────────────────────────────────────────────────────────
def hot(cpu=99.0):
    return make_event(Ev.SYS_TELEMETRY, Source.SYSTEM, {"cpu_percent": cpu, "ram_percent": 10.0, "status": "NOMINAL"})


async def t_one_cpu_alarm():
    for who, seen, pushes in (("at the desk", {}, 0), ("in a call", {"in_call": True}, 0), ("away", {}, 1)):
        with Desk(at(15), **seen) as r:
            if pushes:
                r.locked()
            r.agent.session_start_time = 4e9
            r._set(bm, "sensors", types.SimpleNamespace(
                get_weather_data=bm.sensors.get_weather_data, get_system_telemetry=lambda: {
                    "cpu_percent": 99, "ram_percent": 96, "ram_used_gb": 31, "ram_total_gb": 32,
                    "disk_percent": 5}))
            w = r.overwatch()
            while r.now < at(15, 55):                        # a busy hour, three monitors
                with contextlib.redirect_stdout(r.log):
                    await r.handlers[Ev.SYS_TELEMETRY](hot(40.0 if r.now.minute % 15 == 0 else 99.0))
                await r.cycle()
                if r.now.minute % 5 == 0:
                    await r.quietly(w._check_cycle())
            about = [m for m in r.heard_or_seen() if re.search(r"CPU|memory|model", m)]
            check(len(about) == 1, f"{who}: a busy hour is one alarm ({len(about)}: {about[:3]})")
            check(len(r.phone) == pushes, f"{who}: {pushes} pushes ({len(r.phone)})")
    for away, want in ((False, 0), (True, 2)):
        with Desk(at(9), quiet="") as r:
            r.agent.session_start_time = 4e9
            if away:
                r.locked()
            r._set(bm, "sensors", types.SimpleNamespace(
                get_weather_data=bm.sensors.get_weather_data, get_system_telemetry=lambda: {
                    "cpu_percent": 5, "ram_percent": 5, "disk_percent": 95, "disk_free_gb": 9}))
            while r.now < at(17):
                await r.cycle(r.now + LATER(minutes=10))
            check(len(r.phone) == want, f"a full disk for 8 h, {'away' if away else 'at the desk'}: "
                                        f"{want} pushes ({len(r.phone)})")
    with Desk(at(15), idle_s=5.0) as r:
        r.agent.is_system_online_callback = lambda: False    # standby, and he is typing
        await r.quietly(r.agent._trigger_event("The disk is full.", critical=True, speak=False))
        check(r.phone == [] and r.said == [] and "The disk is full." in r.shown(),
              f"standby, at the keyboard: a toast and no push ({r.phone})")
        r.seen["idle_s"] = 7200.0
        bm.shared_optical_cache.update(people_in_view=set())
        await r.quietly(r.agent._trigger_event("The disk is full.", critical=True, speak=False))
        check(len(r.phone) == 1, f"standby and nobody there: a push ({r.phone})")


async def t_overwatch_asks_first():
    for name, now, seen in (("fullscreen", at(15), {"fullscreen": True}), ("a game", at(15), {"gaming": True}),
                            ("a call", at(15), {"in_call": True}), ("a meeting", at(15), {"in_meeting": True}),
                            ("focus mode", at(15), {"focus_mode": True}), ("quiet hours", at(3), {})):
        with Desk(now, **seen) as r:
            await r.quietly(r.overwatch()._check_cycle())
            check(r.composed == [], f"{name}: no model is asked ({len(r.composed)} calls)")
            check(r.said == [] and any("99%" in m for m in r.shown()), f"{name}: the plain fact is shown ({r.shown()})")
    with Desk(at(15)) as r:
        await r.turn(V.LISTENING)
        await r.quietly(r.overwatch()._check_cycle())
        check(r.composed == [], "his turn: no model is asked")
    with Desk(at(15)) as r:
        await r.quietly(r.agent._trigger_event("Something else."))
        await r.quietly(r.overwatch()._check_cycle())
        check(r.composed == [] and len(r.said) == 1, "a line was just spoken: no model is asked")
    with Desk(at(15)) as r:
        await r.quietly(r.overwatch()._check_cycle())
        check(len(r.composed) == 1 and r.said == ["The model's wording, Sir."], f"otherwise it is ({r.said})")
        check(r.order == ["speaking", "voice", "online"], f"...with one speaking frame ({r.order})")
    with Desk(at(15)) as r:
        sys.modules["brain"].synthesize_info_gen = lambda **k: 1 / 0
        await r.quietly(r.overwatch()._check_cycle())
        check(len(r.said) == 1 and "99%" in r.said[0], f"no model: the fact will do ({r.said})")


# ── he reports what was done ────────────────────────────────────────────────
FALSE_CLAIMS = re.compile(
    r"subnet|ports secure|network sweep|unusual activity|nominal parameters|systems nominal|overnight cache"
    r"|memory banks|system priorities|scheduled background processes|non-essential system polling"
    r"|diagnostics complete|tasks are running efficiently|medical research|no significant tech news", re.I)


async def t_no_false_claims():
    for pick in (0, -1):
        with Desk(at(0), quiet="") as r:
            r.budget and setattr(r.budget, "cap", 999)
            r._set(bm, "random", types.SimpleNamespace(random=lambda: 0.0, choice=lambda xs: xs[pick]))
            r.agent.last_ambient_time = 0
            end = r.now + LATER(hours=24)
            w = r.overwatch(cpu=5.0)
            while r.now < end:
                await r.cycle(r.now + LATER(minutes=10))
                await r.quietly(w._check_cycle())
            text = r.said + r.shown() + [str(f.get("message")) for f in r.frames] + r.composed
            lies = sorted({m for m in text if FALSE_CLAIMS.search(m)})
            check(lies == [], f"a whole day at the desk: nothing invented ({lies[:2]})")
    for name in ("background_monitor.py", "modules/overwatch_agent.py", "modules/routines.py"):
        tree = ast.parse((HERE / name).read_text(encoding="utf-8"))
        found = [n.value[:60] for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                 and FALSE_CLAIMS.search(n.value)]
        check(found == [], f"{name} has no such line left ({found[:2]})")


# ── two hours of what? ──────────────────────────────────────────────────────
async def t_break_timer():
    for name, idle, want in (("he has not stopped", 2.0, 1), ("the machine was left alone", 400.0, 0)):
        with Desk(at(15), idle_s=idle) as r:
            r.agent.session_start_time = r.now.timestamp() - 3 * 3600
            await r.cycle()
            n = len([s for s in r.said if "two hours" in s.lower()])
            check(n == want, f"up for three hours, {name}: {want} ({r.said})")
            r.seen["idle_s"] = 2.0
            await r.cycle()
            check(len(r.said) == want, "...and it does not come up again a minute later")
    with Desk(at(15)) as r:
        sys.modules["modules.context_state"].context_state = types.SimpleNamespace(
            should_offer_proactive=lambda *a, **k: False)
        r.agent.session_start_time = r.now.timestamp() - 3 * 3600
        await r.cycle()
        check(r.said == [], "in the middle of something: the break can wait")


async def t_commands_reach_the_context():
    from modules import context_state as cs
    import ambient_vision
    cache, saved = ambient_vision.shared_optical_cache, dict(ambient_vision.shared_optical_cache)
    cache.update(camera_active=True, user_absent=False)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            m = cs.ContextStateMachine()
            check(m.current() != cs.WORKING, "nothing asked: not working")
            getattr(m, "note_command", lambda: None)()
            check(m.current() == cs.WORKING, f"he has just asked for something: working ({m.state})")
            check(not m.should_offer_proactive("low"), "...and small things wait")
            if hasattr(m, "_last_command"):
                m._last_command -= cs.WORKING_RECENT_CMD_S + 1
            check(m.current() != cs.WORKING, "...until he has been quiet for a while")
    finally:
        cache.clear(), cache.update(saved)
    with Desk(at(15)) as r:
        noted = []
        sys.modules["modules.context_state"].context_state.note_command = lambda: noted.append(1)
        for state in (V.LISTENING, V.THINKING, V.SPEAKING):
            await r.quietly(r.handlers[Ev.VOICE_STATE](make_event(
                Ev.VOICE_STATE, Source.SYSTEM, {"state": state.value, "user": "KAUSTAV"})))
        check(noted == [1], f"one spoken command is one command ({noted})")
    door = next(n for n in ast.walk(ast.parse((HERE / "main.py").read_text(encoding="utf-8")))
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "backdoor_command")
    calls = [ast.unparse(n.func) for n in ast.walk(door) if isinstance(n, ast.Call)]
    check("context_state.note_command" in calls, "a typed one counts as well")


def t_wiring():
    calls = {}
    for n in ast.walk(lifespan()):
        if isinstance(n, ast.Call):
            calls.setdefault(ast.unparse(n.func).split(".")[-1], []).append(
                {k.arg: ast.unparse(k.value) for k in n.keywords})
    o = calls["Orchestrator"][0]
    check((o.get("budget"), o.get("attention_fn"), o.get("announce"), o.get("on_missed"))
          == ("_budget", "_sensor.snapshot", "safe_send_all", "owner_notify.send_to_phone"),
          f"the Orchestrator has the budget, the sensor, the HUD and the phone ({o})")
    w = calls["OverwatchDaemon"][0]
    check((w.get("may_speak_fn"), w.get("budget")) == ("_ORCHESTRATOR.may_speak", "_budget"),
          f"Overwatch asks before it composes ({w})")
    e = calls["RoutineEngine"][0]
    check(e.get("budget") == "_budget" and "may_speak" in e.get("may_speak", ""), f"so does the briefing ({e})")
    check(calls["OvernightWorker"][0].get("speak_fn") == "report_speak", "the worker does not hold the speaker")
    check("AmbientReporter" in calls and calls["AmbientReporter"][0].get("away_fn") == "owner_absent",
          "ambient.state is reported")


def _run(fn):
    global _checks
    try:
        asyncio.run(asyncio.wait_for(fn(), 40)) if asyncio.iscoroutinefunction(fn) else fn()
    except Exception:
        _checks += 1                                 # a raising test is one failed check
        _fails.append(fn.__name__)
        print(f"FAIL  {fn.__name__} raised")
        traceback.print_exc()


if __name__ == "__main__":
    for _fn in (t_speaking_frame, t_reminder_waits, t_reminder_and_guest, t_direct_speakers, t_one_briefing,
                t_honest_news, t_one_late_night, t_one_cpu_alarm, t_overwatch_asks_first, t_no_false_claims,
                t_break_timer, t_commands_reach_the_context, t_wiring):
        _run(_fn)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
