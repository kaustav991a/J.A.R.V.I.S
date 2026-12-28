import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m3b_dismiss.py - "not now" is an answer (Sprint M3B, task 3).

When he cuts an unprompted line off, says "not now" after it or waves its chip away, its
subject is silent for two hours, then four, then eight. An alarm is not. The real budget,
Orchestrator, command parser and router; the room is the one of test_m3b_care.py. No
microphone, speaker, network, .env or row in logs/.
"""
import ast
import asyncio
import contextlib
import datetime
import json
import sys
import tempfile
import traceback
from pathlib import Path

import test_absence_gate as gate
from test_absence_gate import HERE, at, stim
from test_m3b_care import Care, SEC

import background_monitor as bm
from modules import absence_lock, ws_commands
from modules.contracts import Ev, HudCommandPayload, Priority as P, Source, VoiceState as V, make_event
from modules.interruption_budget import InterruptionBudget

HOUR = datetime.timedelta(hours=1)
_checks = 0
_fails: "list[str]" = []
_OUT = sys.stdout


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=_OUT)


class Room(Care):
    """`cut` is who stops him in the middle of the next line: a reason of speech.interrupted."""

    def __init__(self, now, **seen):
        super().__init__(now, **seen)
        self.cut, self.stopped = None, []

    def __enter__(self):
        super().__enter__()
        room = self
        self.orch._subscribe()

        async def speak_text(text, *, priority=P.USER, utterance_id=None):
            room.said.append(text)
            await asyncio.sleep(0)
            why, room.cut = room.cut, None
            room.ended = make_event(Ev.SPEECH_INTERRUPTED if why else Ev.SPEECH_END, Source.VOICE, {
                "utterance_id": utterance_id or "its own", "reason": why})
            await room.handlers[room.ended.type](room.ended)

        self.orch._speak = speak_text
        self.orch._cancel_all = self.stopped.append
        return self

    async def line(self, kind, text="A line.", pri=P.PROACTIVE, cut=None, **kw):
        self.cut = cut
        evt = stim(kind, pri, text, **kw)
        return await self.quietly(self.orch.handle(evt)), evt

    async def click(self, **args):
        """What the HUD sends, through the real parser and the real router."""
        cmd = ws_commands.parse_command(json.dumps({"ev": "hud.command", "p": {"cmd": "ambient.dismiss", "args": args}}))
        if cmd is None:
            return False
        before = len(self.events)
        ws_commands.handle_command(None, cmd, ws_commands.Deps(bus_getter=lambda: self, send=lambda *a: None))
        for evt in [e for e in self.events[before:] if e.type == Ev.HUD_COMMAND]:
            await self.quietly(self.orch.handle(evt))
        return len(self.events) > before


# ── he cuts it off ──────────────────────────────────────────────────────────
async def t_cut_off():
    for why in ("voice", "gesture", "hud"):
        with Room(at(14), idle_s=2.0) as r:
            await r.line("weather", cut=why)
            r.now += 0.5 * HOUR
            check((await r.line("weather"))[0] == "SHOW", f"cut off by {why}: the next one is only shown")
            check((await r.line("break"))[0] == "SPEAK", f"{why}: another subject is not affected")
            r.now += 1.4 * HOUR
            check((await r.line("weather"))[0] == "SHOW", f"{why}: 1.9 hours later still silent")
            r.now += 0.2 * HOUR
            check((await r.line("weather"))[0] == "SPEAK", f"{why}: after two hours it is heard again")
    for why in ("preempt", "shutdown", "error", None):
        with Room(at(14)) as r:
            await r.line("weather", cut=why)
            r.now += 0.5 * HOUR
            check((await r.line("weather"))[0] == "SPEAK", f"{why}: that was not him")
    with Room(at(14)) as r:
        r.cut = "voice"
        await r.quietly(r.orch.handle(stim("weather", P.PROACTIVE)))
        await r.quietly(r.handlers[Ev.SPEECH_INTERRUPTED](make_event(
            Ev.SPEECH_INTERRUPTED, Source.VOICE, {"utterance_id": "an answer to a question", "reason": "voice"})))
        r.now += 2.1 * HOUR
        check((await r.line("weather"))[0] == "SPEAK", "a stop of something else does not count here")


async def t_alarms_are_exempt():
    with Room(at(14)) as r:
        for _ in range(3):
            v, _e = await r.line("intruder", "Security alert.", P.SAFETY, cut="voice")
            check(v == "SPEAK", "an intruder alarm is never silenced")
            v, _e = await r.line("answer", "It is two o'clock.", P.USER, cut="voice")
            check(v == "SPEAK", "...nor is an answer to him")
    for key, silent in (("threshold:disk", False), ("overwatch:battery_low", False),
                        ("threshold:cpu", True), ("threshold:ram", True)):
        with Room(at(14)) as r:
            await r.line("threshold", cut="voice", dedup_key=key)
            r.now += HOUR
            v, _e = await r.line("threshold", dedup_key=key)
            check(v == ("SHOW" if silent else "SPEAK"), f"{key}: {'silent' if silent else 'still said'} ({v})")
            if silent:
                r.now += 0.5 * HOUR
                v, _e = await r.line("threshold", dedup_key="threshold:disk")
                check(v == "SPEAK", f"{key} is not the disk")
    with Room(at(14)) as r:
        for name in ("Dentist", "Standup"):
            r.cut = "voice"
            await r.remind(name)
        check(len(r.said) == 2, f"a reminder he cut off does not silence the next event ({r.said})")


def t_escalation():
    now = [at(14)]
    path = Path(tempfile.mkdtemp()) / "interruptions.json"

    def budget():
        return InterruptionBudget(wall=lambda: now[0], clock=lambda: now[0].timestamp(), quiet_hours="off",
                                  state_path=path)

    b = budget()
    got = []
    for _ in range(4):
        got.append(b.back_off("weather") / 3600)
        now[0] += got[-1] * HOUR
        check(not b.backed_off("weather"), "over when it is over")
    check(got == [2, 4, 8, 8], f"twice as long each time, and never more than eight hours ({got})")
    now[0] += 24 * HOUR
    check(b.back_off("weather") == 7200, "a day without one: back to two hours")
    check(budget().backed_off("weather"), "a restart does not make him forget")
    check(b.hush(P.PROACTIVE, "weather") == "backed-off" and b.hush(P.PROACTIVE, "break") is None, "the log says why")
    check(b.hush(P.SAFETY, "weather") is None and b.hush(P.USER, "weather") is None, "a priority above routine is not asked")
    for about in ("intruder", "disk", "battery", "reminder"):
        check(b.back_off(about) == 0 and not b.backed_off(about), f"{about}: never")
    check(set(json.loads(path.read_text(encoding="utf-8"))["backoff"]) == {"weather"}, "the file names the subject only")
    path.write_text('{"backoff": "nonsense"}', encoding="utf-8")
    with contextlib.redirect_stdout(gate.io.StringIO()):
        check(not budget().backed_off("weather"), "a damaged file costs one line, not the start")


# ── he waves it away on the HUD ─────────────────────────────────────────────
def t_the_command():
    def parsed(args, cmd="ambient.dismiss"):
        return ws_commands.parse_command(json.dumps({"ev": "hud.command", "p": {"cmd": cmd, "args": args}}))

    for args in ({"category": "weather"}, {"event_id": "a1b2c3"}, {"category": "cpu", "event_id": "reminder:x-1_2"}):
        got = parsed(args)
        check(got is not None and got.args == args, f"accepted: {args}")
    for args in ({}, {"category": None}, {"category": "intruder"}, {"category": "Mum's birthday"}, {"category": 3},
                 {"event_id": ""}, {"event_id": "a b"}, {"event_id": "x" * 65}, {"event_id": "a\n"},
                 {"category": "weather", "note": "free text"}, {"category": ["weather"]}):
        check(parsed(args) is None, f"refused: {args}")
    check(parsed({"anything": 1}, "ping") is not None, "the other commands take what they took before")
    try:
        HudCommandPayload(cmd="ambient.dismiss")
        check(False, "no subject: refused")
    except ValueError:
        check(True, "no subject: refused")


async def t_the_chip():
    with Room(at(14), in_call=True) as r:
        _v, evt = await r.line("weather")
        check(r.said == [] and len(r.shown()) == 1, "shown in silence")
        await r.click(event_id=evt.id)
        r.seen["in_call"] = False
        check((await r.line("weather"))[0] == "SHOW", "waved away by its id: the subject is silent")
        check(any(e.type == Ev.HUD_COMMAND and e.payload["args"] == {"event_id": evt.id} for e in r.events),
              "...and every HUD is told, so that the chip goes on all of them")
        r.now += 3 * HOUR
        check((await r.line("weather"))[0] == "SPEAK", "...for two hours")
    with Room(at(14)) as r:
        await r.click(category="cpu")
        v, _e = await r.line("threshold", dedup_key="threshold:cpu")
        check(v == "SHOW", "by its subject, with nothing on the screen")
        r.now += HOUR
        check((await r.line("threshold", dedup_key="threshold:ram"))[0] == "SPEAK", "...that one only")
    with Room(at(14)) as r:
        _v, evt = await r.line("weather")
        for _ in range(3):
            await r.click(event_id=evt.id)
        r.now += 2.1 * HOUR
        check((await r.line("weather"))[0] == "SPEAK", "three clicks on one chip are one 'not now'")
    with Room(at(14)) as r:
        await r.click(event_id="unknown")
        await r.click(event_id="unknown", category="briefing")
        check((await r.line("weather"))[0] == "SPEAK", "an id nobody knows silences nothing")
        r.now += HOUR
        check((await r.line("briefing"))[0] == "SHOW", "...the subject next to it does")
    with Room(at(14)) as r:
        _v, evt = await r.line("intruder", "Security alert.", P.SAFETY)
        await r.click(event_id=evt.id)
        check((await r.line("intruder", "Security alert.", P.SAFETY))[0] == "SPEAK", "an alarm cannot be waved away")
    with Room(at(14)) as r:
        real, absence_lock.desk_locked = absence_lock.desk_locked, lambda: True
        try:
            sent = await r.click(category="weather")
        finally:
            absence_lock.desk_locked = real
        check(not sent and (await r.line("weather"))[0] == "SPEAK", "a locked desk takes no 'not now' from whoever sits there")
    with Room(at(14)) as r:
        said = asyncio.Event()

        async def slow(text, *, utterance_id=None):
            r.said.append(text)
            await said.wait()

        r.orch._speak = slow
        evt = stim("weather", P.PROACTIVE)
        talking = asyncio.create_task(r.quietly(r.orch.handle(evt)))
        await asyncio.sleep(0.01)
        r.now += SEC
        waiting = stim("reminder", P.TASK, "Another.")
        await r.quietly(r.orch.handle(waiting))
        check(r.orch.pending() == 1, "a second one waits for the first")
        await r.click(event_id=waiting.id)
        check(r.orch.pending() == 0 and r.stopped == [], "waved away before its turn: it never comes")
        await r.click(event_id=evt.id)
        check(r.stopped == ["hud"], f"waved away while he says it: he stops ({r.stopped})")
        said.set()
        await talking
        check(r.said == ["A line."], f"...and that was all ({r.said})")


# ── he says it ──────────────────────────────────────────────────────────────
async def t_the_words():
    say = lambda r, text: getattr(r.orch, "heard_dismissal", lambda t: False)(text)      # noqa: E731
    for text in ("not now", "Not now.", "Hey Jarvis, not now!", "Jarvis, quiet please", "dismiss", "Dismiss that.", "quiet"):
        with Room(at(14)) as r:
            await r.line("weather")
            r.now += 5 * SEC
            check(say(r, text) is True, f"{text!r}: understood")
            r.now += HOUR
            check((await r.line("weather"))[0] == "SHOW", f"{text!r}: and the subject is silent")
    for text in ("is it quiet outside", "not now but later tell me the weather", "yes", "what is the time", "", "stop the music"):
        with Room(at(14)) as r:
            await r.line("weather")
            check(say(r, text) is False, f"{text!r}: a question like any other")
    with Room(at(14)) as r:
        check(say(r, "not now") is False, "nothing was said: nothing to dismiss")
        await r.line("weather")
        r.now += 31 * SEC
        check(say(r, "quiet") is False, "half a minute later it means something else")
    with Room(at(14)) as r:
        await r.line("weather")
        r.now += 3 * SEC
        say(r, "what is the time")
        r.now += 10 * SEC
        check(say(r, "quiet") is False, "after a question 'quiet' is about the answer")
    with Room(at(14)) as r:
        await r.line("intruder", "Security alert.", P.SAFETY)
        check(say(r, "not now") is False, "an alarm is not talked away")
    with Room(at(14), gaming=True) as r:
        await r.remind()
        check(say(r, "dismiss") is True, "a reminder on the HUD: seen")
        r.seen["gaming"] = False
        await r.ticks(20)
        check(r.said == [], f"...so he does not say it after the game ({r.said})")


def t_doors():
    """main.py: both doors ask, after the locks and never while an authorisation is open."""
    src = (HERE / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    asks = [n for n in ast.walk(tree) if isinstance(n, ast.If) and "heard_dismissal" in ast.unparse(n.test)]
    check(len(asks) == 2, f"the typed door and the voice loop ({len(asks)})")
    for n in asks:
        check("_DESK_PENDING['cid'] is None" in ast.unparse(n.test) and "is True" in ast.unparse(n.test),
              f"line {n.lineno}: an open authorisation keeps its 'not now' as a no")
        check("speak_text" not in ast.unparse(n) and "process_command" not in ast.unparse(n),
              f"line {n.lineno}: he wants silence, so there is no answer")
    typed = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "backdoor_command")
    inside = [n for n in asks if typed.lineno < n.lineno < typed.end_lineno]
    gates = [n.lineno for n in ast.walk(typed) if isinstance(n, ast.Call) and "desk_locked" in ast.unparse(n.func)]
    check(len(inside) == 1 and gates and min(gates) < inside[0].lineno, f"typed: behind the lock ({gates})")
    loop = next((n for n in asks if n not in inside), None)
    refused = src.rfind("voice command refused: the desk is locked", 0, src.find("heard_dismissal", src.find("Barge-in (voice path)")))
    check(loop is not None and refused > 0, "voice: behind the lock")
    speak = next(n for n in ast.parse((HERE / "speaker.py").read_text(encoding="utf-8")).body
                 if isinstance(n, ast.AsyncFunctionDef) and n.name == "speak_text")
    check("utterance_id" in [a.arg for a in speak.args.args + speak.args.kwonlyargs], "the real speaker takes the id of the line")
    o = next(n for n in ast.walk(gate.lifespan()) if isinstance(n, ast.Call) and ast.unparse(n.func) == "Orchestrator")
    check({k.arg: ast.unparse(k.value) for k in o.keywords}.get("speak") == "speaker.speak_text", "...and it is the one that is wired")


async def t_kinds():
    """Each source names its subject, or "not now" to the weather would silence the break."""
    with Room(at(2), quiet="off") as r:
        r.seen["idle_s"] = 30.0
        r.agent._work = getattr(r.agent, "_work", None) or type("W", (), {})()
        r.agent._work.worked_s = 3 * 3600.0
        if hasattr(r.agent, "_look"):
            await r.quietly(r.agent._look())
        await r.cycle()
        r.agent.last_weather = {"temp": 30, "condition": "Clear"}
        r.weather = {"temp": 20, "condition": "Rain"}
        for _ in range(2):                                   # the first one looks at who is there
            await r.cycle()
        kinds = [e.payload.get("kind") for e in r.events if e.type == Ev.STIMULUS]
        check(kinds == ["break", "late_night", "weather"], f"the break, the hour and the weather ({kinds})")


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
    for _fn in (t_cut_off, t_alarms_are_exempt, t_escalation, t_the_command, t_the_chip, t_the_words, t_doors, t_kinds):
        _run(_fn)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
