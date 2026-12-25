import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_absence_gate.py - with nobody at the desk, no routine line is spoken.

WHY THIS EXISTS
---------------
WP-4.8 run 004205 (desk-20261225-004205.log), 2026-12-25. The desk locked at
00:59:41 ("I notice you've stepped away, sir", H:729-730). One minute later, and
again at 01:15:48, J.A.R.V.I.S. told the empty room "It's past 01 AM, sir ...
Shall I begin shutdown protocols?" (H:749-751, H:985-987). Kaustav came back at
01:18:42 (H:1036-1039).

Every source had its own idea of when he is away, and most had none.

Now there is one gate:
  * ProactiveAgent.owner_absent() is the only answer: a lock is up, or the
    sensors agree that he has left.
  * Orchestrator.decide() turns every TASK / PROACTIVE line into HUD-only while
    that is true, except the lock announcement and the return greeting. An alarm
    and anything he asked for are not routine lines and are still spoken.
  * The sources that speak without the bus (routine scheduler, morning briefing,
    overnight worker) ask the same question.
  * A reminder or a finished task goes to his phone, the path it already had for
    "he is away".

The agent, the Orchestrator and main.py's own global_speak / owner_engaged are
real; the camera, the clock and the speaker are not. No microphone, no network,
no .env, and no row in logs/.
"""
import ast
import asyncio
import contextlib
import datetime
import io
import os
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-absence-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

import background_monitor as bm  # noqa: E402
from modules import absence_lock  # noqa: E402
from modules import event_bus as eb  # noqa: E402
from modules import overwatch_agent, owner_notify, routines, soft_lock, worker_loop  # noqa: E402
from modules.contracts import Ev, Priority, Source, VoiceState, make_event  # noqa: E402
from modules.orchestrator import Orchestrator  # noqa: E402

P, V = Priority, VoiceState
SETTINGS = types.SimpleNamespace(jarvis_greet_after_s=600.0, jarvis_greet_cooldown_s=1800.0)
STEPPED_AWAY = "I notice you've stepped away, sir. Securing the interface until your return."
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def at(hour, minute=0, second=0):
    return datetime.datetime(2026, 12, 25, hour, minute, second)


def stim(kind, pri, say="A line.", **kw):
    return make_event(Ev.STIMULUS, Source.SYSTEM, {"kind": kind, "say": say}, priority=pri, **kw)


def lifespan():
    tree = ast.parse((HERE / "main.py").read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")


def lifted(ns, *names):
    """main.py's own nested functions, run against `ns`."""
    found = [n for n in lifespan().body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    exec(compile(ast.Module(body=found, type_ignores=[]), "main.py", "exec"), ns)
    return ns


class Room:
    """The real agent and the real Orchestrator, joined by a small bus. The room
    is fake: the camera cache, the wall clock and the speaker."""

    def __init__(self, now):
        self.now = now
        self.said, self.frames, self.events, self.todo, self.phone = [], [], [], [], []
        self.handlers = {}
        self.at_desk = False                     # the gesture camera's verdict
        self.searches = 0                        # morning-briefing news lookups
        self.log = io.StringIO()

    # -- the bus ---------------------------------------------------------------
    def publish(self, evt):
        self.events.append(evt)
        if evt.type == Ev.STIMULUS:
            self.todo.append(evt)
        return evt

    publish_threadsafe = publish

    def subscribe(self, pattern, handler, *, name, **kw):
        self.handlers[pattern] = handler
        return lambda: self.handlers.pop(pattern, None)

    def shown(self):
        return [e.payload["message"] for e in self.events if e.type == Ev.SYS_ALERT]

    # -- the room --------------------------------------------------------------
    def __enter__(self):
        room = self

        class Now(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return room.now

        async def speak_text(text):
            room.said.append(text)

        async def no_wait(_s=0, *a, **k):
            await asyncio.sleep(0)

        async def weather():
            return room.weather

        class News:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def text(self, *a, **k):
                room.searches += 1
                return [{"title": "A headline"}]

        self.weather = None
        clock = types.SimpleNamespace(datetime=Now)
        speaker = types.ModuleType("speaker")
        speaker.is_system_speaking, speaker.speak_text = False, speak_text
        context = types.ModuleType("modules.context_state")
        context.context_state = types.SimpleNamespace(should_offer_proactive=lambda *a, **k: True)
        self._undo = []
        self._set(bm, "time", types.SimpleNamespace(
            time=lambda: room.now.timestamp(), monotonic=time.monotonic, sleep=time.sleep))
        self._set(bm, "datetime", clock)
        self._set(bm, "asyncio", types.SimpleNamespace(sleep=no_wait, to_thread=asyncio.to_thread))
        self._set(bm, "sensors", types.SimpleNamespace(
            get_weather_data=weather,
            get_system_telemetry=lambda: {"cpu_percent": 5, "ram_percent": 5, "disk_percent": 5}))
        self._set(routines, "datetime", clock)
        self._set(routines, "DDGS", News)
        self._set(owner_notify, "send_to_phone", self._send_to_phone)
        self._mod("speaker", speaker)
        self._mod("modules.context_state", context)
        self._mod("gesture_daemon", None)
        cache, saved = bm.shared_optical_cache, dict(bm.shared_optical_cache)
        self._undo.append(lambda: (cache.clear(), cache.update(saved)))
        cache.update(camera_active=True, intruder_detected=False, last_known_user="KAUSTAV")
        self.sits_down()

        self.orch = Orchestrator(self, speak=speak_text)
        self.main = lifted({"_ORCHESTRATOR": self.orch, "SYSTEM_ONLINE": True, "asyncio": asyncio,
                            "speaker": speaker, "_BG_TASKS": set(), "_log_bg_task_exc": lambda t: None},
                           "global_speak", "owner_absent", "owner_engaged")
        self.agent = bm.ProactiveAgent(
            self._broadcast, self.main["global_speak"], lambda: True,
            clock=lambda: room.now.timestamp(), settings_fn=lambda: SETTINGS,
            queue_results_fn=lambda: [], top_process_fn=lambda kind: None,
            owner_at_desk_fn=lambda: room.at_desk,
            lock=absence_lock.AbsenceLock(code_fn=lambda: "a code", never_fn=lambda: False))
        self.agent._alert_phone = self._send_to_phone
        self.agent.last_ambient_time = self.now.timestamp()      # no small talk unless asked
        self.agent.attach(self, self.orch)
        return self

    def __exit__(self, *exc):
        for undo in reversed(self._undo):
            undo()

    def _set(self, obj, name, value):
        old = getattr(obj, name)
        self._undo.append(lambda: setattr(obj, name, old))
        setattr(obj, name, value)

    def _mod(self, name, value):
        old = sys.modules.get(name)
        self._undo.append(lambda: sys.modules.pop(name, None) if old is None
                          else sys.modules.__setitem__(name, old))
        if value is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = value

    async def _broadcast(self, payload):
        self.frames.append(dict(payload))

    async def _send_to_phone(self, text):
        self.phone.append(text)
        return True

    def sits_down(self):
        bm.shared_optical_cache.update(people_in_view={"KAUSTAV"}, user_absent=False)

    def leaves(self):
        bm.shared_optical_cache.update(people_in_view=set(), user_absent=True)

    def locked(self):
        """He left earlier: the lock is up and announced."""
        self.leaves()
        self.agent.was_absent = self.agent.absence_notified = True
        with contextlib.redirect_stdout(self.log):
            self.agent._lock.arm()

    async def pump(self):
        with contextlib.redirect_stdout(self.log):
            while self.todo:
                await self.orch.handle(self.todo.pop(0))
            for _ in range(4):
                await asyncio.sleep(0)

    async def cycle(self, now=None):
        """One 60 s poll of the real agent."""
        self.now = now or self.now + datetime.timedelta(seconds=60)
        with contextlib.redirect_stdout(self.log):
            await self.agent._check_cycle()
        await self.pump()

    async def comes_back(self, now=None):
        self.now = now or self.now + datetime.timedelta(seconds=60)
        self.sits_down()
        with contextlib.redirect_stdout(self.log):
            for event, who in (("arrived", None), ("identified", "KAUSTAV")):
                await self.handlers[Ev.VISION_PRESENCE](make_event(
                    Ev.VISION_PRESENCE, Source.VISION,
                    {"event": event, "identity": who, "people": 1, "away_s": 60.0}))
        await self.pump()

    async def remark(self):
        """A generic proactive line through the agent's own door. -> spoken?"""
        before = len(self.said)
        with contextlib.redirect_stdout(self.log):
            await self.agent._trigger_event("A calm remark.")
        await self.pump()
        return self.said[before:] == ["A calm remark."]


# ── the night of run 004205 ─────────────────────────────────────────────────

async def t_the_004205_night():
    with Room(at(0, 57, 41)) as r:
        await r.cycle(at(0, 58, 41))
        check(r.said == [], f"at the desk at 00:58: nothing to say ({r.said})")
        r.leaves()
        await r.cycle(at(0, 59, 41))
        check(r.said == [STEPPED_AWAY], f"00:59:41 the lock is announced aloud ({r.said})")
        check([f.get("status") for f in r.frames] == ["security_locked"], f"...and set ({r.frames})")
        await r.cycle(at(1, 0, 41))
        await r.cycle(at(1, 15, 48))
        check(r.said == [STEPPED_AWAY],
              f"01:00:41 and 01:15:48: the empty room is told nothing ({r.said[1:]})")
        await r.comes_back(at(1, 18, 42))
        check(len(r.said) == 2 and r.said[-1].startswith("Welcome back, sir."),
              f"01:18:42 the return greeting is spoken ({r.said[1:]})")
        check(r.frames[-1].get("unlock") is True, "...with the unlock frame")
        n = len(r.said)
        await r.cycle(at(1, 19, 41))
        late = r.said[n:]
        check(len(late) == 1 and ("01 AM" in late[0] or "01:19 AM" in late[0]),
              f"the late-night line waited for him instead of being used up ({late})")
        await r.cycle(at(1, 20, 41))
        check(len(r.said) == n + 1, "...and is said once")


async def t_a_nudge_does_not_hold_back_the_lock():
    with Room(at(1, 4, 41)) as r:
        r.leaves()                                # the late-night line is also due
        await r.cycle(at(1, 5, 41))
        check(r.said == [STEPPED_AWAY] and [f.get("status") for f in r.frames] == ["security_locked"],
              f"the first poll after he leaves locks the desk, whatever else is due ({r.said})")


async def t_being_away_is_the_break():
    with Room(at(14)) as r:
        r.agent.session_start_time = r.now.timestamp() - 3 * 3600
        r.leaves()
        for _ in range(4):
            await r.cycle()
        check(r.said == [STEPPED_AWAY], f"3 h in, he takes a break: no 'take a break' ({r.said[1:]})")
        await r.comes_back()
        n = len(r.said)
        await r.cycle()
        check(r.said[n:] == [], f"...nor when he is just back from one ({r.said[n:]})")
    with Room(at(14)) as r:
        r.agent.session_start_time = r.now.timestamp() - 3 * 3600
        await r.cycle()
        check(len(r.said) == 1 and "two hours" in r.said[0].lower(),
              f"at the desk for 3 h he is still told ({r.said})")


async def t_weather_and_small_talk_wait():
    with Room(at(14)) as r:
        r.locked()
        r.agent.last_weather = {"temp": 30, "condition": "Clear"}
        r.weather = {"temp": 20, "condition": "Rain"}
        r.agent.last_ambient_time = 0             # "guarantee a message on first boot"
        for _ in range(3):
            await r.cycle()
        check(r.said == [], f"no weather and no small talk in an empty room ({r.said})")
        check(r.agent.last_weather["temp"] == 30 and r.agent.last_ambient_time == 0,
              "...and neither is used up")
        await r.comes_back()
        n = len(r.said)
        for _ in range(3):
            await r.cycle()
        check(any("temperature has dropped" in s for s in r.said[n:]),
              f"he hears about the 10 degrees when he is back ({r.said[n:]})")


async def t_morning_briefing():
    with Room(at(8, 10)) as r:
        r.locked()
        bm.shared_optical_cache.update(people_in_view={"Unknown Person"})   # not him
        await r.cycle()
        check(r.said == [] and r.searches == 0,
              f"a locked desk reads no morning briefing to a stranger ({r.said}, {r.searches} searches)")
    with Room(at(8, 10)) as r:
        await r.cycle()
        check(len(r.said) == 2 and r.said[0].startswith("Good morning") and "A headline" in r.said[1],
              f"at the desk he gets it ({r.said})")


async def t_routine_scheduler():
    """The 8 AM and 10 PM lines never touch the bus: they go through global_speak."""
    class Stop(Exception):
        pass

    async def stop(_s):
        raise Stop

    for hour, want in ((22, "it is 10 PM"), (8, "Good morning")):
        for away in (True, False):
            with Room(at(hour)) as r:
                if away:
                    r.locked()
                r._set(routines, "asyncio", types.SimpleNamespace(sleep=stop, create_task=asyncio.create_task))
                engine = routines.RoutineEngine(None, r.main["global_speak"])
                with contextlib.redirect_stdout(r.log):
                    with contextlib.suppress(Stop):
                        await engine.run_scheduler()
                    for _ in range(6):
                        await asyncio.sleep(0)
                if away:
                    check(r.said == [], f"{hour}:00, he is away: not spoken ({r.said})")
                    check(any(want in s for s in r.shown()), f"...it is on the HUD ({r.shown()})")
                    check("[ORCH] decision SHOW why=owner-absent kind=routine" in r.log.getvalue(),
                          "...and the log says why")
                else:
                    check(any(want in s for s in r.said), f"{hour}:00, he is here: spoken ({r.said})")


# ── the one rule ────────────────────────────────────────────────────────────

async def _handled(evt, absent, state=V.STANDBY):
    said, bus = [], Room(at(14))

    async def speak(text):
        said.append(text)

    o = Orchestrator(bus, speak=speak)
    if hasattr(o, "set_absent_fn"):
        o.set_absent_fn(lambda: absent)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        await o.set_voice_state(state)
        verdict = await o.handle(evt)
    return verdict, said, bus.shown(), out.getvalue()


async def t_every_routine_line_is_hud_only():
    for kind, pri in (("proactive", P.PROACTIVE), ("reminder", P.TASK), ("reminder", P.PROACTIVE),
                      ("threshold", P.PROACTIVE), ("task_done", P.TASK), ("notify", P.PROACTIVE)):
        v, said, shown, log = await _handled(stim(kind, pri), True)
        check(v == "SHOW" and said == [] and shown == ["A line."],
              f"away: {kind}/{pri.name} goes to the HUD and not the speaker ({v}, {said}, {shown})")
        check("why=owner-absent" in log, f"...and is logged as owner-absent ({log.strip()!r})")
        v, said, _, _ = await _handled(stim(kind, pri), False)
        check(v == "SPEAK" and said == ["A line."], f"here: {kind}/{pri.name} is spoken ({v})")
    alert = make_event(Ev.SYS_ALERT, Source.SYSTEM,
                       {"level": "warn", "title": "Disk", "message": "Disk is full.", "speak": True},
                       priority=P.PROACTIVE)
    v, said, _, _ = await _handled(alert, True)
    check(v == "SHOW" and said == [], f"away: a speaking alert stays on the HUD ({v}, {said})")


async def t_the_two_exemptions_and_what_is_not_routine():
    for kind in ("absence", "greeting"):
        v, said, _, _ = await _handled(stim(kind, P.PROACTIVE), True)
        check(v == "SPEAK" and said == ["A line."], f"away: the {kind} line is spoken ({v})")
    for kind, pri in (("intruder", P.SAFETY), ("reply", P.USER), ("readback", P.CONFIRM)):
        v, said, _, _ = await _handled(stim(kind, pri), True)
        check(v == "SPEAK" and said == ["A line."],
              f"away: {pri.name} is an alarm or his own request, still spoken ({v})")
    v, _, _, log = await _handled(stim("absence", P.PROACTIVE), True, V.LISTENING)
    check(v == "SHOW" and "why=user-turn" in log,
          f"an exempt line shown for another reason is logged with that reason ({log.strip()!r})")


async def t_a_line_waiting_when_he_leaves():
    away = {"v": False}
    said, bus = [], Room(at(14))

    async def speak(text):
        said.append(text)

    o = Orchestrator(bus, speak=speak)
    if hasattr(o, "set_absent_fn"):
        o.set_absent_fn(lambda: away["v"])
    with contextlib.redirect_stdout(io.StringIO()):
        await o.set_voice_state(V.SPEAKING)
        v = await o.handle(stim("reminder", P.TASK))
        away["v"] = True
        await o.set_voice_state(V.STANDBY)
        await o.tick()
    check(v == "DEFER" and said == [] and bus.shown() == ["A line."],
          f"a line that was waiting for the floor is judged again when it is free ({v}, {said})")


# ── the one answer ──────────────────────────────────────────────────────────

async def t_who_counts_as_away():
    with Room(at(14)) as r:
        check(await r.remark(), "at the desk: spoken")
        r.leaves()
        check(not await r.remark(), "the camera lost him and he is quiet, lock not up yet: not spoken")
        r.at_desk = True
        check(await r.remark(), "...but the gesture camera sees him: spoken")
        r.at_desk = False
        r.agent._last_voice_t = r.now.timestamp() - 10
        check(await r.remark(), "...but he spoke 10 s ago: spoken")
        r.agent._last_voice_t = r.now.timestamp() - 31
        check(not await r.remark(), "...31 s ago: not spoken")
        bm.shared_optical_cache["camera_active"] = False
        check(await r.remark(), "the camera is off, so its last word is stale: spoken")

    with Room(at(14)) as r:
        r.locked()
        bm.shared_optical_cache.update(people_in_view={"Unknown Person"}, user_absent=False)
        check(not await r.remark(), "someone sat down but the lock is still up: not spoken")
        await r.comes_back()
        check(await r.remark(), "he is back and the lock is lifted: spoken")

    with Room(at(14)) as r:
        r._mod("gesture_daemon", types.SimpleNamespace(gesture_state={"locked": True}))
        check(not await r.remark(), "the gesture daemon's soft lock is up: not spoken")
        sys.modules["gesture_daemon"].gesture_state["locked"] = False
        check(await r.remark(), "...and lifted: spoken")
        r._set(soft_lock, "_proc", types.SimpleNamespace(poll=lambda: None))
        check(not await r.remark(), "a lock he asked for by voice is up: not spoken")

    with Room(at(14)) as r:
        def broken():
            raise RuntimeError("sensor")

        if hasattr(r.orch, "set_absent_fn"):
            r.orch.set_absent_fn(broken)
        check(await r.remark(), "a broken absence check does not mute him")
        r.locked()
        r.agent.detach()
        check(getattr(r.orch, "owner_absent", lambda: None)() is False,
              "a detached agent no longer answers for the gate")


async def t_without_a_bus():
    said = []

    async def speak(text):
        said.append(text)

    async def broadcast(payload):
        pass

    agent = bm.ProactiveAgent(broadcast, speak, settings_fn=lambda: SETTINGS)
    agent.was_absent = True
    with contextlib.redirect_stdout(io.StringIO()):
        await agent._say("remark", kind="proactive")
        await agent._say("reminder", kind="reminder", priority=P.TASK)
        routine = list(said)
        await agent._say("away", kind="absence")
        await agent._say("back", kind="greeting")
        await agent._say("alarm", kind="intruder", priority=P.SAFETY)
    check(routine == [], f"the no-bus path keeps the gate ({routine})")
    check(said[len(routine):] == ["away", "back", "alarm"], f"...with the same exemptions ({said})")


# ── lines that have somewhere better to go ──────────────────────────────────

async def t_a_reminder_goes_to_his_phone():
    due = [{"id": "ev1", "summary": "Dentist", "minutes_until": 7}]
    cal = types.ModuleType("modules.calendar_agent")
    cal.is_calendar_available = lambda: True
    cal.CalendarAgent = lambda: types.SimpleNamespace(get_upcoming=lambda minutes=15: list(due))
    for away in (True, False):
        with Room(at(14)) as r:
            r._mod("modules.calendar_agent", cal)
            r._set(eb, "_BUS", r)
            if away:
                r.locked()
            online = r.main.get("owner_engaged", lambda: True)       # HEAD: SYSTEM_ONLINE
            d = bm.ScheduleDaemon(asyncio.get_running_loop(), "KAUSTAV", is_online_fn=online)
            with contextlib.redirect_stdout(r.log):
                await asyncio.to_thread(d._check_schedule)
                await asyncio.sleep(0.05)
            await r.pump()
            if away:
                check(r.said == [], f"away: his calendar is not read to the room ({r.said})")
                check(len(r.phone) == 1 and "Dentist" in r.phone[0],
                      f"...the reminder is on his phone ({r.phone})")
            else:
                check(len(r.said) == 1 and "Dentist" in r.said[0] and r.phone == [],
                      f"here: spoken, no phone ({r.said}, {r.phone})")
    with Room(at(14)) as r:
        engaged = r.main.get("owner_engaged")
        r.main["SYSTEM_ONLINE"] = False
        check(engaged is not None and engaged() is False, "standby is still 'not engaged'")


async def t_the_overnight_worker():
    done, away = [], {"v": True}
    item = {"id": "t1", "title": "nightly build", "status": worker_loop.task_queue.DONE}
    queue = types.SimpleNamespace(
        DONE=worker_loop.task_queue.DONE, NEEDS_CONFIRMATION=worker_loop.task_queue.NEEDS_CONFIRMATION,
        get_unreported_finished=lambda user=None: [item], mark_reported=done.append)
    with Room(at(14)) as r:
        r._set(worker_loop, "task_queue", queue)
        speak = sys.modules["speaker"].speak_text
        args = (None, r._broadcast, speak, lambda: True, lambda: "KAUSTAV")
        try:
            w = worker_loop.OvernightWorker(*args, owner_absent_fn=lambda: away["v"])
        except TypeError:                         # before the fix: built anyway, fails on behaviour
            w = worker_loop.OvernightWorker(*args)
        with contextlib.redirect_stdout(r.log):
            await w._announce("t1", "It is done, Sir.", {"status": "task_done"})
            await w._announce("t2", "It is done too, Sir.", {"status": "task_done"}, desk_via_bus=True)
            await w.report_pending()
        check(r.said == [], f"away: the worker does not talk to the room ({r.said})")
        check(len(r.phone) == 3 and done == ["t1", "t2", "t1"],
              f"...each result reaches his phone and counts as reported ({r.phone}, {done})")
        away["v"] = False
        r.phone.clear()
        with contextlib.redirect_stdout(r.log):
            await w._announce("t1", "It is done, Sir.", {"status": "task_done"})
            await w.report_pending()
        check(len(r.said) == 2 and r.phone == [], f"here: spoken, no phone ({r.said}, {r.phone})")


async def t_overwatch_does_not_compose_for_nobody():
    for away in (True, False):
        with Room(at(14)) as r:
            if away:
                r.locked()
            fired = []

            async def fire(key, brief, label):
                fired.append(key)                 # the real one calls the LLM

            r._set(overwatch_agent, "psutil", types.SimpleNamespace(cpu_percent=lambda s: 99.0))
            w = overwatch_agent.OverwatchDaemon(None, None, r.main.get("owner_engaged", lambda: True))
            w._fire_alert = fire
            await w._check_cycle()
            check(fired == ([] if away else ["cpu_high"]),
                  f"{'away: no alert is composed' if away else 'here: it is'} ({fired})")


# ── main.py ─────────────────────────────────────────────────────────────────

def t_main_wiring():
    calls = {}
    raw = []
    for n in ast.walk(lifespan()):
        if not isinstance(n, ast.Call):
            continue
        name = ast.unparse(n.func).split(".")[-1]
        kw = {k.arg: ast.unparse(k.value) for k in n.keywords}
        calls.setdefault(name, []).append(([ast.unparse(a) for a in n.args], kw))
        raw += [f"{name}.{k}" for k, v in kw.items() if v == "speaker.speak_text"]
        raw += [f"{name}[{i}]" for i, a in enumerate(n.args) if ast.unparse(a) == "speaker.speak_text"]
    check([kw.get("is_online_fn") for _, kw in calls["ScheduleDaemon"]] == ["owner_engaged"] * 2,
          "both ScheduleDaemons (boot and restart) ask owner_engaged")
    check(calls["OverwatchDaemon"][0][1].get("is_system_online_fn") == "owner_engaged",
          "so does the overwatch daemon")
    check(calls["OvernightWorker"][0][1].get("owner_absent_fn") == "owner_absent",
          "the overnight worker asks owner_absent")
    check(sorted(raw) == ["Orchestrator.speak", "OvernightWorker.speak_fn"],
          f"nobody else in the lifespan is handed the ungated speaker ({sorted(raw)})")


def _run(fn):
    global _checks
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(asyncio.wait_for(fn(), 30))
        else:
            fn()
    except Exception:
        _checks += 1                              # a raising test is one failed check
        _fails.append(fn.__name__)
        print(f"FAIL  {fn.__name__} raised")
        traceback.print_exc()


if __name__ == "__main__":
    for _fn in (t_the_004205_night, t_a_nudge_does_not_hold_back_the_lock, t_being_away_is_the_break,
                t_weather_and_small_talk_wait, t_morning_briefing, t_routine_scheduler,
                t_every_routine_line_is_hud_only, t_the_two_exemptions_and_what_is_not_routine,
                t_a_line_waiting_when_he_leaves, t_who_counts_as_away, t_without_a_bus,
                t_a_reminder_goes_to_his_phone, t_the_overnight_worker,
                t_overwatch_does_not_compose_for_nobody, t_main_wiring):
        _run(_fn)
    check(str(_config.get_settings().jarvis_log_dir) == _TMP.name, "no log row can reach logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
