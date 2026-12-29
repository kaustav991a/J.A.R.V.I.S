import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m3b_care.py - several signals read together (Sprint M3B, tasks 1 and 2).

The real ProactiveAgent, ScheduleDaemon, OverwatchDaemon, Orchestrator and budget in the fake
room of test_m3a_delivery.py: no camera, microphone, speaker, network, .env or row in logs/.

  * a reminder that a game hides goes to his phone, and is said once if the game ends in time;
  * a meeting is announced once, by the way he can notice it;
  * back at the desk he hears one line about all that came up;
  * a game or a render is no reason for a CPU alarm;
  * a break is suggested after two hours of work, when he has just stopped by himself.

It also runs on the code before M3B, and fails there on what was said and what was not.
"""
import asyncio
import contextlib
import datetime
import sys
import traceback
import types

import test_absence_gate as gate            # sets up the log folder, dotenv and Settings
import test_m3a_delivery as m3a
from test_absence_gate import at
from test_m3a_delivery import Attention, Desk

import background_monitor as bm
from modules import overwatch_agent
from modules.contracts import Ev, Priority as P, Source, VoiceState as V, make_event

try:
    from modules import care_engine as care
except ImportError:                          # before M3B
    care = None

SEC = datetime.timedelta(seconds=1)
_checks = 0
_fails: "list[str]" = []
_OUT = sys.stdout


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=_OUT)


class Care(Desk):
    def __init__(self, now, *, queue=(), **seen):
        super().__init__(now, **seen)
        self.queue, self.reported = list(queue), []

    def __enter__(self):
        super().__enter__()
        self.orch._wall = lambda: self.now.timestamp()
        known = getattr(Attention, "__dataclass_fields__", {})
        self.orch._attention_fn = lambda: Attention(**{k: v for k, v in self.seen.items() if k in known})
        self.agent._queue_results_fn = lambda: [t for t in self.queue if t["id"] not in self.reported]
        self.agent._mark_reported_fn = self.reported.extend
        bm.asyncio.ensure_future = asyncio.ensure_future
        return self

    def daemon(self, events, ledger=None):
        """`events`: name -> minutes from now. The calendar and the daemon last as long as the room."""
        starts = {name: self.now + datetime.timedelta(minutes=m) for name, m in events.items()}
        cal = types.ModuleType("modules.calendar_agent")
        cal.is_calendar_available = lambda: True
        cal.CalendarAgent = lambda: types.SimpleNamespace(get_upcoming=lambda minutes: [
            {"id": "id of " + n, "summary": n, "start": s.astimezone().isoformat(),
             "minutes_until": round((s - self.now).total_seconds() / 60)} for n, s in starts.items() if s > self.now])
        self._mod("modules.calendar_agent", cal)
        return m3a.build(bm.ScheduleDaemon, asyncio.get_running_loop(), "KAUSTAV",
                         is_online_fn=self.main["owner_engaged"], attention_fn=self.orch.attention, ledger=ledger)

    async def look(self, daemon):
        with contextlib.redirect_stdout(self.log):
            await asyncio.to_thread(daemon._check_schedule)
            await asyncio.sleep(0.02)
        await self.pump()

    async def remind(self, name="Dentist", minutes=7):
        await self.look(self.daemon({name: minutes}))

    async def ticks(self, seconds):
        for _ in range(seconds):
            self.now += SEC
            await self.quietly(self.orch.tick())

    async def returns(self, away_s, who="KAUSTAV"):
        self.sits_down()
        with contextlib.redirect_stdout(self.log):
            await self.handlers[Ev.VISION_PRESENCE](make_event(Ev.VISION_PRESENCE, Source.VISION, {
                "event": "arrived", "identity": who, "people": 1, "away_s": away_s}))
        await self.pump()
        await asyncio.sleep(0.02)

    def overwatch(self, cpu=99.0):
        o = super().overwatch(cpu)
        o.attention_fn = self.orch.attention          # as main.py wires it, see t_wiring
        return o

    def toasts(self):
        """What the HUD shows: a stimulus with a HUD part, and what the Orchestrator shows."""
        return self.shown() + [e.payload["hud"]["message"] for e in self.events
                               if e.type == Ev.STIMULUS and e.payload.get("hud")]


# ── task 1: the HUD is behind a game ────────────────────────────────────────
async def t_hidden_reminder():
    for name, seen in (("a film", {"fullscreen": True}), ("a game", {"gaming": True}),
                       ("a call that fills the screen", {"fullscreen": True, "in_call": True})):
        with Care(at(15), **seen) as r:
            await r.remind()
            check(r.said == [], f"{name}: the desk is silent ({r.said})")
            check(r.phone == ["Your 'Dentist' starts at 3:07 PM, Sir."], f"{name}: one message on his phone ({r.phone})")
            await r.ticks(60)
            check(r.said == [] and len(r.phone) == 1, f"{name}: and no more while it lasts ({r.said}, {r.phone})")
    with Care(at(15), fullscreen=True) as r:
        await r.remind()
        r.seen["fullscreen"] = False
        await r.ticks(1)
        check(r.said == [], "Alt+Tab: not at once")
        r.seen["fullscreen"] = True
        await r.ticks(5)
        r.seen["fullscreen"] = False
        await r.ticks(1)
        check(r.said == [], "...nor when he goes straight back")
        await r.ticks(10)
        check(r.said == [], f"...nor in the first eleven seconds (M4A.1: it was two) ({r.said})")
        await r.ticks(4)
        check(r.said == ["Your 'Dentist' starts at 3:07 PM, Sir."], f"the game is over: once, and still true ({r.said})")
        await r.ticks(120)
        check(len(r.said) == 1 and len(r.phone) == 1, f"...and never again ({r.said}, {r.phone})")
    with Care(at(15), gaming=True) as r:
        await r.remind()
        r.now = at(15, 8)
        r.seen["gaming"] = False
        await r.ticks(30)
        check(len(r.phone) == 1 and r.said == [], f"it has begun: too late to be told ({r.said})")
    with Care(at(15), fullscreen=True, in_call=True) as r:
        await r.remind()
        r.seen["fullscreen"] = False
        await r.ticks(30)
        check(r.said == [], "the window is small again and the call goes on: silent")
        r.seen["in_call"] = False
        await r.ticks(15)
        check(len(r.said) == 1, f"...and after the call he hears it ({r.said})")
    with Care(at(15), fullscreen=True) as r:
        await r.remind()
        toast = next((e for e in r.events if e.type == Ev.STIMULUS), None)
        await r.quietly(r.orch.handle(make_event(Ev.HUD_COMMAND, Source.HUD, {
            "cmd": "ambient.dismiss", "args": {"event_id": toast.id}}, priority=P.USER)))
        r.seen["fullscreen"] = False
        await r.ticks(30)
        check(len(r.phone) == 1 and r.said == [], f"acknowledged: he is not told again ({r.said})")
    with Care(at(15), fullscreen=True) as r:
        await r.remind("Oncology follow-up")
        r.seen.update(fullscreen=False, guest_present=True)
        await r.ticks(15)
        check(len(r.said) == 1 and "Oncology" not in r.said[0] and "appointment" in r.said[0],
              f"a guest hears that there is something, not what ({r.said})")
    with Care(at(1), fullscreen=True) as r:
        await r.remind()
        r.seen["fullscreen"] = False
        await r.ticks(30)
        check(len(r.phone) == 1 and r.said == [], f"quiet hours: his phone, and not a word ({r.said}, {r.phone})")
    with Care(at(15), in_call=True) as r:
        await r.remind()
        check(r.said == [] and r.phone == [] and any("Dentist" in t for t in r.shown()),
              f"a call in a window: the HUD is there to read ({r.said}, {r.phone})")
    with Care(at(15), gaming=True) as r:
        for kind in ("proactive", "weather", "briefing"):
            await r.quietly(r.orch.handle(gate.stim(kind, P.PROACTIVE)))
        check(r.phone == [], "nothing else follows him to his phone")
    with Care(at(15), fullscreen=True) as r:
        failing = []

        async def no_route(text):
            failing.append(text)
            raise OSError("no route")

        r.orch._on_missed = no_route
        await r.remind()
        r.seen["fullscreen"] = False
        await r.ticks(15)
        check(len(failing) == 1 and len(r.said) == 1, f"a phone that cannot be reached costs him nothing here ({r.said})")


# ── task 2.1: a meeting is close ────────────────────────────────────────────
async def t_heads_up():
    for what in ("coding", "browser"):
        with Care(at(15), app_category=what) as r:
            await r.remind("Standup", 8)
            check(r.said == ["Sir, your 'Standup' starts in 8 minutes. A good moment to find a stopping point."],
                  f"{what}: one crisp line ({r.said})")
            check(r.phone == [], "...and not on his phone too")
    with Care(at(15), app_category="system") as r:
        await r.remind("Standup", 8)
        check(r.said == ["Sir, your 'Standup' starts in 8 minutes."], f"doing nothing much: shorter still ({r.said})")
    with Care(at(15), app_category="coding", guest_present=True) as r:
        await r.remind("Oncology follow-up", 8)
        check(r.said == ["You have an upcoming appointment shortly, Sir."], f"a guest: masked ({r.said})")
    with Care(at(15), app_category="gaming", gaming=True) as r:
        await r.remind("Standup", 8)
        check(r.said == [] and len(r.phone) == 1 and any("Standup" in t for t in r.toasts()),
              f"a game: HUD and phone ({r.said}, {r.phone})")
    with Care(at(15)) as r:
        r.locked()
        await r.remind("Standup", 8)
        check(r.said == [] and r.phone == ["Your 'Standup' starts at 3:08 PM, Sir."], f"away: his phone ({r.phone})")
        check(r.toasts() == [], f"...and no toast that says 'in 8 minutes' an hour later ({r.toasts()})")
    with Care(at(15)) as r:
        await r.remind("Standup", 3)
        check(len(r.said) == 1 and "3 minutes" in r.said[0], f"one that was entered late is told as well ({r.said})")
    with Care(at(15)) as r:
        d = r.daemon({"Standup": 12})
        for _ in range(14):
            await r.look(d)
            r.now += 60 * SEC
        check(len(r.said) == 1, f"looked at every minute, told once ({r.said})")
    with Care(at(15)) as r:
        await r.remind("Review:\n  the   budget", 5)
        check(len(r.said) == 1 and "'Review: the budget'" in r.said[0], f"a title with a line break in it ({r.said})")


# ── task 2.2: he is back ────────────────────────────────────────────────────
DONE = [{"id": "t1", "title": "nightly build", "status": "done"}, {"id": "t2", "title": "backup", "status": "done"}]


async def t_return():
    with Care(at(14), queue=DONE) as r:
        r.locked()
        await r.remind("Dentist", 8)
        r.now = at(14, 20)
        await r.remind("Call the bank", 9)
        r.now = at(14, 25)
        await r.returns(1500.0)
        check(len(r.said) == 1, f"25 minutes, two reminders, two tasks: one line ({r.said})")
        line = r.said[0] if r.said else ""
        check(all(s in line for s in ("Welcome back, sir.", "'Call the bank' starts at 2:29 PM",
                                      "'Dentist' began at 2:08 PM", "2 queued tasks completed")), f"...with all of it ({line})")
        check(r.reported == ["t1", "t2"], f"...and the tasks are not reported a second time ({r.reported})")
        await r.ticks(60)
        for _ in range(3):
            await r.cycle()
        check(len(r.said) == 1, f"...nothing comes after it ({r.said})")
    with Care(at(14), queue=DONE[:1]) as r:
        r.agent._last_greet_t = r.now.timestamp() - 1000     # greeted 17 minutes ago
        await r.returns(960.0)
        check(r.said == ["While you were away, 'nightly build' completed."],
              f"no second 'welcome back' so soon, but the news ({r.said})")
        await r.returns(960.0)
        check(len(r.said) == 1, f"...once ({r.said})")
    with Care(at(14)) as r:
        r.locked()
        await r.returns(1500.0)
        check(r.said == ["Welcome back, sir. Unlocking the interface now."], f"nothing came up: a greeting ({r.said})")
    with Care(at(14)) as r:
        r.locked()
        await r.remind("Dentist", 9)
        r.now = at(14, 5)
        await r.returns(300.0)
        check(len(r.said) == 1 and "While you were away" not in r.said[0], f"5 minutes: only the greeting ({r.said})")
        await r.ticks(10)
        check(len(r.said) == 1, "...no second line on top of it")
        await r.ticks(10)
        check(r.said[1:] == ["Your 'Dentist' starts at 2:09 PM, Sir."],
              f"...and then what is still ahead of him ({r.said[1:]})")
    with Care(at(14), queue=DONE) as r:
        r.locked()
        await r.remind("Dentist", 8)
        r.now = at(14, 30)
        r.agent._left_t = at(14).timestamp()
        with contextlib.redirect_stdout(r.log):
            await r.agent._welcome_back("KAUSTAV", via="poll")
        await r.pump()
        check(len(r.said) == 1 and "'Dentist' began" in r.said[0], f"found by the poll instead of the event: the same ({r.said})")
    with Care(at(3), queue=DONE) as r:
        r.locked()
        await r.returns(3600.0)
        check(r.said == [] and any("2 queued tasks" in t for t in r.toasts()) and r.reported == [],
              f"quiet hours: to read, and to be told tomorrow ({r.said}, {r.toasts()})")
    with Care(at(14), queue=DONE, focus_mode=True) as r:
        r.locked()
        await r.returns(3600.0)
        check(r.said == [] and any("2 queued tasks" in t for t in r.toasts()), f"focus mode: to read ({r.said})")
    with Care(at(14), queue=DONE, guest_present=True) as r:
        r.locked()
        await r.remind("Oncology follow-up", 8)
        r.now = at(14, 30)
        await r.returns(1800.0)
        check(r.said == ["Welcome back, sir."] and r.reported == [], f"not alone: greeted, the rest is his ({r.said})")
        check(any("Oncology" in t for t in r.toasts()), "...he can read it")
    with Care(at(14), queue=DONE) as r:
        r.locked()
        await r.remind("Oncology follow-up", 8)
        r.now = at(14, 30)
        await r.returns(1800.0, "MOUSUMI")
        heard = " ".join(r.said + r.toasts())
        check(len(r.said) == 1 and "Oncology" not in heard and "nightly" not in heard and "queued" not in heard,
              f"somebody else comes in: greeted, and told nothing of his ({r.said})")
        check(r.reported == [], "...and it is kept for him")
    with Care(at(14)) as r:
        r.locked()
        await r.remind("Dentist", 3)
        r.now = at(14, 5)
        await r.returns(300.0)
        await r.ticks(40)
        check(len(r.said) == 1 and len(r.phone) == 1, f"it began while he was out for 5 minutes: his phone had it ({r.said})")
    with Care(at(14)) as r:
        await r.returns(1500.0)
        r.locked()
        await r.remind("Dentist", 9)
        r.now = at(14, 17)
        await r.returns(1000.0)
        check(len(r.said) == 2 and "'Dentist' began at 2:09 PM" in r.said[1],
              f"a second return within the half hour is no reason to keep news from him ({r.said})")
    with Care(at(14)) as r:
        await r.turn(V.THINKING)
        await r.remind("Dentist", 9)
        r.leaves()
        await r.turn(V.STANDBY)
        await r.ticks(5)
        check(r.said == [] and len(r.phone) == 1, f"it waited for his question, and he left: one message ({r.said}, {r.phone})")
    with Care(at(14), queue=DONE) as r:
        r.locked()
        r.now = at(14, 30)
        await r.ticks(60)
        check(r.said == [], "still away: an empty room hears nothing")


def t_return_sentence():
    if care is None:
        return check(False, "there is a care engine")
    now = at(14).timestamp()
    m = 60.0
    for reminders, tasks, want in (
            ([], [], ""),
            ([("A", now + 5 * m)], [], "While you were away, 'A' starts at 2:05 PM."),
            ([("A", now - 5 * m), ("B", now + 5 * m)], [], "While you were away, 'B' starts at 2:05 PM and 'A' began at 1:55 PM."),
            ([("A", now - 5 * m)] * 4, [], "While you were away, 4 appointments began."),
            ([("A", now + m), ("B", now + 2 * m), ("C", now + 3 * m), ("D", now - m)], DONE[:1],
             "While you were away, 'A' starts at 2:01 PM, 2 more follow, 1 appointment began and 'nightly build' completed."),
            ([("A", now + m), ("B", now + 2 * m), ("D", now - m)], [],
             "While you were away, 'A' starts at 2:01 PM, 1 more follows and 1 appointment began."),
            ([], [{"id": "x"}] * 3, "While you were away, 3 queued tasks completed.")):
        got = care.while_you_were_away(iter(reminders), tasks, now)
        check(got == want, f"{len(reminders)} and {len(tasks)}: {got!r}")
    from modules import phrasing
    cut = []
    for ahead in range(5):
        for past in range(5):
            for tasks in range(4):
                line = care.while_you_were_away([(f"the event {n}", now + 60 * (n + 1)) for n in range(ahead)]
                                                + [(f"the past {n}", now - 60 * (n + 1)) for n in range(past)],
                                                [{"id": n, "title": "a task"} for n in range(tasks)], now)
                for hello in (*bm.GREETING_LINES[:2], bm._WELCOME_BACK_OPEN["KAUSTAV"]):
                    said, short = phrasing.brief(f"{hello} {line}".strip())
                    cut += [(ahead, past, tasks, said)] if short else []
    check(cut == [], f"whatever came up, he can say all of it ({cut[:2]})")


# ── task 2.3: a machine that is busy on purpose ─────────────────────────────
async def t_restraint():
    async def load(r, cpu, ram, minutes=3):
        for _ in range(minutes * 6):
            r.now += 10 * SEC
            await r.quietly(r.agent._on_telemetry(make_event(Ev.SYS_TELEMETRY, Source.SYSTEM, {
                "status": "NOMINAL", "cpu_percent": cpu, "ram_percent": ram})))

    heavy = {"a game": {"app_category": "gaming", "gaming": True, "heavy_work": True},
             "a render": {"app_category": "creative", "heavy_work": True},
             "a render he left alone": {"app_category": "idle", "idle_s": 900.0, "heavy_work": True}}
    for name, seen in heavy.items():
        with Care(at(15), **seen) as r:
            await load(r, 100.0, 96.0)
            check(r.heard_or_seen() == [] and r.phone == [], f"{name}: a full processor is no news ({r.heard_or_seen()})")
            await r.quietly(r.overwatch(cpu=99.0)._check_cycle())
            check(r.heard_or_seen() == [] and r.composed == [], f"{name}: nor for Overwatch ({r.heard_or_seen()})")
            await load(r, 100.0, 98.0)
            check(len(r.heard_or_seen()) == 1 and "memory" in r.heard_or_seen()[0],
                  f"{name}: Windows is about to close programs: that is ({r.heard_or_seen()})")
        with Care(at(15), **seen) as r:
            bm.sensors.get_system_telemetry = lambda: {"cpu_percent": 5, "ram_percent": 5, "disk_percent": 96, "disk_free_gb": 3}
            await r.cycle()
            check(any("disk" in t for t in r.heard_or_seen()), f"{name}: a full disk is told as ever ({r.heard_or_seen()})")
            await r.quietly(r.orch.handle(gate.stim("intruder", P.SAFETY, "Security alert.")))
            check("Security alert." in r.said, f"{name}: and so is an intruder")
    for name, seen in (("coding", {"app_category": "coding"}), ("a letter", {"app_category": "creative"})):
        with Care(at(15), **seen) as r:
            await load(r, 100.0, 20.0)
            check(len(r.said) == 1 and "CPU" in r.said[0], f"{name}: the same load is an alarm ({r.said})")
    with Care(at(15), app_category="coding") as r:
        await r.quietly(r.overwatch(cpu=99.0)._check_cycle())
        check(len(r.said) == 1, "...for Overwatch too")

    from modules.attention import AttentionSensor, Window
    for exe, idle, want in (("blender.exe", 2.0, True), ("resolve.exe", 900.0, True), ("excel.exe", 2.0, False),
                            ("code.exe", 2.0, False), ("game.exe", 2.0, True)):
        s = AttentionSensor(owner="K", window_fn=lambda: Window(exe, "x", "", exe == "game.exe"), idle_fn=lambda: idle,
                            mic_fn=lambda: (), meeting_fn=lambda: False, guest_fn=lambda: (None, None)).snapshot()
        check(getattr(s, "heavy_work", None) is want, f"{exe} after {idle:.0f} s: heavy is {want}")


# ── task 2.4: two hours of work ─────────────────────────────────────────────
async def t_break():
    async def work(r, minutes, idle):
        r.seen["idle_s"] = idle
        for _ in range(minutes):
            r.now += 60 * SEC
            if hasattr(r.agent, "_look"):
                await r.quietly(r.agent._look())
            else:
                await r.cycle()

    with Care(at(14)) as r:
        await work(r, 125, 1.0)
        check(r.said == [] and r.toasts() == [], f"two hours in, and typing: not now ({r.said})")
        await work(r, 1, 20.0)
        check(len(r.said) == 1 and "two hours" in r.said[0].lower(), f"he lets go of the keyboard: now ({r.said})")
        await work(r, 100, 1.0)
        await work(r, 2, 20.0)
        check(len(r.said) == 1, "...and not again before another two hours")
    with Care(at(14)) as r:
        await work(r, 240, 120.0)
        check(r.said == [], f"the machine is on, his hands are not: no work ({r.said})")
    with Care(at(14)) as r:
        await work(r, 100, 1.0)
        await work(r, 1, 400.0)
        await work(r, 100, 1.0)
        await work(r, 1, 20.0)
        check(r.said == [], f"he had a break in between ({r.said})")
    with Care(at(14)) as r:
        await work(r, 100, 1.0)
        r.leaves()
        await work(r, 1, 1.0)
        r.sits_down()
        await work(r, 100, 1.0)
        await work(r, 1, 20.0)
        check(not any("two hours" in s.lower() for s in r.said), f"an empty chair is a break as well ({r.said})")
    with Care(at(14)) as r:
        await work(r, 125, 1.0)
        r.seen["in_call"] = True
        await work(r, 3, 20.0)
        check(r.said == [] and r.toasts() == [], f"in a call: neither said nor shown ({r.said}, {r.toasts()})")
        r.seen["in_call"] = False
        await work(r, 1, 20.0)
        check(len(r.said) == 1, f"...and it is not lost ({r.said})")
    with Care(at(14)) as r:
        await work(r, 125, 1.0)
        for text in ("One.", "Two."):
            r.budget.spoken(P.PROACTIVE, "weather")
        await work(r, 1, 20.0)
        check(r.said == [] and r.toasts() == [], f"the hour is full: it waits ({r.said})")
        await work(r, 65, 1.0)
        await work(r, 1, 20.0)
        check(len(r.said) == 1, f"...for the next pause that has room ({r.said})")
    with Care(at(1)) as r:
        await work(r, 125, 1.0)
        await work(r, 1, 20.0)
        check(r.said == [] and not any("two hours" in t.lower() for t in r.toasts()), "quiet hours: nothing")
    with Care(at(14), idle_s=None) as r:
        await work(r, 240, None)
        check(r.said == [], "nothing can tell whether he works: no claim that he does")


def t_wiring():
    calls = {}
    import ast
    for n in ast.walk(gate.lifespan()):
        if isinstance(n, ast.Call):
            calls.setdefault(ast.unparse(n.func).split(".")[-1], []).append({k.arg: ast.unparse(k.value) for k in n.keywords})
    check(calls["OverwatchDaemon"][0].get("attention_fn") == "_ORCHESTRATOR.attention", "Overwatch knows what he is doing")
    check(all(c.get("attention_fn") == "_ORCHESTRATOR.attention" and c.get("ledger") == "_told" for c in calls["ScheduleDaemon"])
          and len(calls["ScheduleDaemon"]) == 2, "so does the calendar, also after a restart of its thread")
    src = (gate.HERE / "background_monitor.py").read_text(encoding="utf-8")
    loop = src[src.index("    async def start(self):"):src.index("    async def _check_cycle")]
    check("range(12)" in loop and "sleep(5)" in loop and "await self._look()" in loop, "he is looked at every 5 s")
    if care is not None:
        text = (gate.HERE / "modules" / "care_engine.py").read_text(encoding="utf-8")
        check(not any(w in text for w in ("import requests", "brain", "llm", "async def", "open(")), "no model, no network, no disk")


def _run(fn):
    global _checks
    try:
        asyncio.run(asyncio.wait_for(fn(), 50)) if asyncio.iscoroutinefunction(fn) else fn()
    except Exception:
        _checks += 1                                 # a raising test is one failed check
        _fails.append(fn.__name__)
        print(f"FAIL  {fn.__name__} raised")
        traceback.print_exc()


if __name__ == "__main__":
    for _fn in (t_hidden_reminder, t_heads_up, t_return, t_return_sentence, t_restraint, t_break, t_wiring):
        _run(_fn)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
