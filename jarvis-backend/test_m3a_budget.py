import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m3a_budget.py - how often he may speak without being asked, and when not at all.

Sprint M3A. Each source had a cooldown of its own and none knew of the others. Now
modules/interruption_budget.py holds the count and the Orchestrator asks it before every
routine line. This drives the real budget and the real Orchestrator with fake clocks. An
alarm, a reply and a read-back must come out of every one of these tables untouched.

No microphone, no speaker, no network, no .env, and no row in logs/.
"""
import asyncio
import contextlib
import datetime
import io
import os
import sys
import tempfile
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-m3a-bud-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
sys.path.insert(0, str(Path(__file__).resolve().parent))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

from modules.attention import Attention  # noqa: E402
from modules.contracts import Ev, Priority as P, Source, VoiceState as V, make_event  # noqa: E402
from modules.interruption_budget import InterruptionBudget  # noqa: E402
from modules.orchestrator import Orchestrator, decide  # noqa: E402

ROUTINE = ("proactive", "threshold", "briefing", "routine", "task_done", "task_report", "notify")
_checks = 0
_fails: "list[str]" = []
_OUT = sys.stdout                            # a check may run while a test captures the log


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=_OUT)


class Clocks:
    def __init__(self, hour=15, minute=0, **kw):
        self.t, self.when = 1000.0, datetime.datetime(2026, 12, 28, hour, minute)
        self.budget = InterruptionBudget(clock=lambda: self.t, wall=lambda: self.when, **kw)

    def later(self, seconds):
        self.t += seconds
        self.when += datetime.timedelta(seconds=seconds)


def stim(kind="proactive", pri=P.PROACTIVE, say="A line.", **p):
    return make_event(Ev.STIMULUS, Source.SYSTEM, {"kind": kind, "say": say, **p}, priority=pri)


class Desk(Clocks):
    """A real Orchestrator with a real budget."""

    def __init__(self, *a, seen=None, absent=False, **kw):
        super().__init__(*a, **kw)
        self.said, self.events, self.log = [], [], io.StringIO()
        self.seen, self.absent = seen or Attention(), absent

        async def speak(text):
            self.said.append(text)

        self.orch = Orchestrator(self, speak=speak, clock=lambda: self.t, budget=self.budget,
                                 attention_fn=lambda: self.seen)
        self.orch.set_absent_fn(lambda: self.absent)

    def publish(self, evt):
        self.events.append(evt)
        return evt

    def subscribe(self, *a, **k):
        return lambda: None

    def shown(self):
        return [e.payload["message"] for e in self.events if e.type == Ev.SYS_ALERT]

    async def tell(self, evt):
        with contextlib.redirect_stdout(self.log):
            return await self.orch.handle(evt)


# ── the settings ────────────────────────────────────────────────────────────
def t_settings():
    def cfg(**env):
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            return _config.Settings()
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    s = cfg()
    check((s.jarvis_quiet_hours, s.jarvis_proactive_hourly_cap, s.jarvis_proactive_gap_s,
           s.jarvis_late_night_max) == ("00:30-08:00", 2, 600, 1), "the agreed defaults")
    for text, want in (("23:00-07:00", "23:00-07:00"), ("off", ""), ("", ""), ("half past", "00:30-08:00"),
                       ("25:00-08:00", "00:30-08:00"), ("08:00-08:00", "00:30-08:00")):
        check(cfg(JARVIS_QUIET_HOURS=text).jarvis_quiet_hours == want, f"JARVIS_QUIET_HOURS={text!r}")
    for text, want in (("5", 5), ("lots", 2), ("-3", 0), ("999", 60)):
        check(cfg(JARVIS_PROACTIVE_HOURLY_CAP=text).jarvis_proactive_hourly_cap == want,
              f"JARVIS_PROACTIVE_HOURLY_CAP={text!r}")
    b = InterruptionBudget.from_settings(cfg(JARVIS_PROACTIVE_HOURLY_CAP="7", JARVIS_LATE_NIGHT_MAX="3"))
    check((b.cap, b.gap_s, b.late_night_max) == (7, 600.0, 3), "the budget is built from them")


# ── quiet hours ─────────────────────────────────────────────────────────────
def t_quiet_table():
    for h, m, want in ((0, 29, False), (0, 30, True), (3, 0, True), (7, 59, True), (8, 0, False), (15, 0, False)):
        check(Clocks(h, m).budget.quiet_now() is want, f"{h:02}:{m:02} quiet {want}")
    for h, m, want in ((22, 59, False), (23, 0, True), (0, 0, True), (6, 59, True), (7, 0, False)):
        check(Clocks(h, m, quiet_hours="23:00-07:00").budget.quiet_now() is want,
              f"23:00-07:00 at {h:02}:{m:02}: {want}")
    check(not Clocks(3, quiet_hours="").budget.quiet_now(), "switched off: never quiet")


async def t_quiet_hours():
    d = Desk(3)
    for kind in ROUTINE + ("reminder", "greeting", "absence"):
        pri = P.TASK if kind in ("reminder", "task_report") else P.PROACTIVE
        check(await d.tell(stim(kind, pri, f"about {kind}")) == "SHOW", f"03:00: {kind} is shown")
    check(d.said == [] and len(d.shown()) == len(ROUTINE) + 3, f"...every one silent, none lost ({d.said})")
    check("why=quiet-hours" in d.log.getvalue(), "...and the log says why")
    for kind, pri in (("intruder", P.SAFETY), ("reply", P.USER), ("readback", P.CONFIRM)):
        check(await d.tell(stim(kind, pri, kind)) in ("SPEAK", "PREEMPT"), f"03:00: {pri.name} still speaks")
    check(d.said == ["intruder", "reply", "readback"], f"...aloud ({d.said})")


# ── two an hour ─────────────────────────────────────────────────────────────
async def t_the_cap():
    d = Desk()
    check(await d.tell(stim(say="one")) == "SPEAK", "the first routine line is spoken")
    check(await d.tell(stim("threshold", say="two")) == "SHOW", "another source right behind it is not")
    check("why=nudge-gap" in d.log.getvalue(), "...they do not stack")
    d.later(599)
    check(await d.tell(stim(say="three")) == "SHOW", "nine minutes and 59 seconds later: still not")
    d.later(1)
    check(await d.tell(stim("notify", say="four")) == "SPEAK", "ten minutes later: the second")
    d.later(1200)
    check(await d.tell(stim("briefing", say="five")) == "SHOW", "half an hour in: two were enough")
    check("why=hourly-cap" in d.log.getvalue() and d.budget.used() == 2, "...the cap, and it is counted")
    d.later(1800)
    check(await d.tell(stim(say="six")) == "SPEAK", "an hour after the first there is room again")
    check(d.said == ["one", "four", "six"], f"three lines in 61 minutes ({d.said})")
    check(sorted(d.shown()) == ["five", "three", "two"], f"...the rest was shown ({d.shown()})")
    d = Desk(cap=0)
    check(await d.tell(stim()) == "SHOW", "a cap of 0 is never")
    night = Clocks(3).budget
    check([night.hush(p, "x", Attention(in_call=True)) for p in (P.SAFETY, P.USER, P.CONFIRM)] == [None] * 3,
          "the budget itself never holds back an alarm, an answer or a read-back")


async def t_what_is_not_counted():
    d = Desk()
    for i, (kind, pri) in enumerate((("greeting", P.PROACTIVE), ("absence", P.PROACTIVE), ("reply", P.USER),
                                     ("intruder", P.SAFETY), ("reminder", P.TASK))):
        check(await d.tell(stim(kind, pri, f"line {i}")) in ("SPEAK", "PREEMPT"), f"{kind} is spoken")
    check(d.budget.used() == 0, f"none of them uses up an hour ({d.budget.used()})")
    check(await d.tell(stim(say="nudge")) == "SHOW", "but a nudge does not follow a reminder at once")
    d.later(600)
    await d.tell(stim(say="nudge"))
    d.later(600)
    await d.tell(stim(say="nudge 2"))
    d.later(60)
    check(await d.tell(stim("reminder", P.TASK, "It starts in 5 minutes.")) == "SPEAK",
          "with the hour used up a reminder is still spoken")


# ── what he is doing ────────────────────────────────────────────────────────
async def t_gates():
    for flag, why in (("fullscreen", "fullscreen"), ("gaming", "gaming"), ("in_call", "in-call"),
                      ("in_meeting", "in-meeting"), ("focus_mode", "focus-mode")):
        for kind in ROUTINE + ("greeting",):
            d = Desk(seen=Attention(**{flag: True}))
            v = await d.tell(stim(kind))
            check(v == "SHOW" and d.said == [] and d.shown() == ["A line."] and f"why={why}" in d.log.getvalue(),
                  f"{flag}: {kind} is a silent toast ({v}, {d.said})")
        d = Desk(seen=Attention(**{flag: True}))
        check(await d.tell(stim("intruder", P.SAFETY)) == "SPEAK", f"{flag}: an alarm still speaks")
        check(await d.tell(stim("reply", P.USER)) == "SPEAK", f"{flag}: so does an answer")
        want = "SPEAK" if flag == "focus_mode" else "SHOW"
        check(await d.tell(stim("reminder", P.TASK, "Soon.")) == want, f"{flag}: a reminder: {want}")
    for state in (V.LISTENING, V.FOLLOWUP_LISTENING, V.THINKING, V.EXECUTING):
        d = Desk()
        with contextlib.redirect_stdout(d.log):
            await d.orch.set_voice_state(state)
        check(await d.tell(stim()) == "SHOW" and d.said == [], f"{state.value}: nobody talks over his turn")
    d = Desk(absent=True)
    check(await d.tell(stim()) == "SHOW", "a locked desk or an empty room: shown")
    check(d.budget.used() == 0, "...and a line nobody heard is not counted")
    d.orch._attention_fn = lambda: 1 / 0
    d.absent = False
    check(await d.tell(stim()) == "SPEAK", "a broken sensor does not mute him")


def t_decide():
    evt = stim()
    check(decide(evt, V.STANDBY, None) == "SPEAK", "decide() without a budget is what it was")
    check(decide(evt, V.STANDBY, None, False, "hourly-cap") == "SHOW", "hushed: shown")
    check(decide(evt, V.SPEAKING, None, False, "hourly-cap") == "SHOW", "...not kept for later")
    for pri in (P.SAFETY, P.USER, P.CONFIRM):
        check(decide(stim(pri=pri), V.STANDBY, None, False, "quiet-hours") == "SPEAK", f"{pri.name} is not")


async def t_ask_before_composing():
    for d, want in ((Desk(), True), (Desk(3), False), (Desk(seen=Attention(gaming=True)), False),
                    (Desk(absent=True), False)):
        check(d.orch.may_speak("threshold") is want, f"may_speak {want}")
        check(d.said == [] and d.events == [] and d.budget.used() == 0, "...asking costs nothing")
    d = Desk()
    await d.tell(stim())
    check(not d.orch.may_speak("threshold") and d.orch.may_speak("reminder", P.TASK), "it knows the gap")


# ── not in front of guests ──────────────────────────────────────────────────
async def t_guest():
    title = "Oncology follow-up"
    line = f"Pardon the interruption, Sir. Your '{title}' starts in 5 minutes."
    public = "You have an upcoming appointment shortly, Sir."
    d = Desk(seen=Attention(guest_present=True))
    check(await d.tell(stim("reminder", P.TASK, line, private=True, public_say=public)) == "SPEAK",
          "with a guest there he is still reminded")
    check(d.said == [public], f"...without the title ({d.said})")
    check(d.shown() == [line], "...which is on his screen")
    d = Desk(seen=Attention(guest_present=True))
    check(await d.tell(stim("task_report", P.TASK, line, private=True)) == "SHOW" and d.said == [],
          "a private line with no public version is not spoken")
    check("why=guest-present" in d.log.getvalue(), "...and the log says why")
    check(await d.tell(stim(say="It is going to rain.")) == "SPEAK", "a line that is not private is")
    d = Desk()
    await d.tell(stim("reminder", P.TASK, line, private=True, public_say=public))
    check(d.said == [line], "alone he hears all of it")


# ── once a day, once a night, once an hour ──────────────────────────────────
def t_day_and_night():
    path = Path(_TMP.name) / "state" / "interruptions.json"
    c = Clocks(1, 5, state_path=path)
    check(c.budget.late_night_due(), "01:05: tonight's nudge is due")
    c.budget.late_night_given()
    c.later(2 * 3600)
    check(not c.budget.late_night_due(), "03:05: it was given")
    again = Clocks(4, 0, state_path=path)
    check(not again.budget.late_night_due(), "...also after a restart")
    again.when += datetime.timedelta(days=1)
    check(again.budget.late_night_due(), "the next night has its own")
    before = Clocks(23, 30, state_path=None)
    before.budget.late_night_given()
    before.later(2 * 3600)
    check(not before.budget.late_night_due(), "midnight does not start a new night")
    two = Clocks(1, late_night_max=2)
    two.budget.late_night_given()
    check(two.budget.late_night_due(), "JARVIS_LATE_NIGHT_MAX=2 allows a second")
    two.budget.late_night_given()
    check(not two.budget.late_night_due(), "...and no third")
    c = Clocks(8, 0, state_path=path)
    check(c.budget.briefing_due(), "08:00: the briefing is due")
    c.budget.briefing_given()
    check(not c.budget.briefing_due() and not Clocks(9, 2, state_path=path).budget.briefing_due(),
          "09:02 and a restart: it was given")
    c.when += datetime.timedelta(days=1)
    check(c.budget.briefing_due(), "tomorrow it is due again")
    text = path.read_text(encoding="utf-8")
    check(set(__import__("json").loads(text)) == {"briefing", "late_night", "backoff"},
          f"the file holds dates, counts and what he waved away ({text})")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        for bad in ("{", "[1]", '{"late_night": 5}'):
            path.write_text(bad, encoding="utf-8")
            check(Clocks(8, state_path=path).budget.briefing_due(), f"a broken file {bad!r} is an empty one")


def t_one_alarm():
    c = Clocks()
    check(c.budget.claim("threshold:cpu", 3600), "the first monitor to see it reports it")
    check(not c.budget.claim("threshold:cpu", 3600), "the second does not")
    check(c.budget.claim("threshold:ram", 3600), "another kind is other news")
    c.later(3600)
    check(c.budget.claim("threshold:cpu", 3600), "an hour later it is news again")


def _run(fn):
    global _checks
    try:
        asyncio.run(asyncio.wait_for(fn(), 20)) if asyncio.iscoroutinefunction(fn) else fn()
    except Exception:
        _checks += 1                                 # a raising test is one failed check
        _fails.append(fn.__name__)
        print(f"FAIL  {fn.__name__} raised")
        traceback.print_exc()


if __name__ == "__main__":
    for _fn in (t_settings, t_quiet_table, t_quiet_hours, t_the_cap, t_what_is_not_counted, t_gates, t_decide,
                t_ask_before_composing, t_guest, t_day_and_night, t_one_alarm):
        _run(_fn)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
