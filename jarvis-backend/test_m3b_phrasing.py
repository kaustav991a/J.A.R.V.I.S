import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m3b_phrasing.py - how a line nobody asked for may sound (Sprint M3B, task 5).

modules/phrasing.py by itself, and at the places where it works: the stimulus as it is built
(the HUD shows it at once) and the Orchestrator as it speaks. The shipped lines go through it
too. No microphone, speaker, network, .env or row in logs/.
"""
import ast
import asyncio
import datetime
import re
import sys
import traceback

import test_absence_gate as gate
from test_absence_gate import HERE, at
from test_m3b_care import Care

import background_monitor as bm
from modules import overwatch_agent
from modules.contracts import AlertPayload, Ev, Priority as P, Source, StimulusPayload, make_event

try:
    from modules import phrasing
except ImportError:                          # before M3B
    phrasing = None

_checks = 0
_fails: "list[str]" = []
_OUT = sys.stdout


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=_OUT)


def words(text):
    """Without the names in it: a title is his, however long it is."""
    return len(re.sub(r"'[^']+'|\"[^\"]+\"", "x", text).split())


# (as a source, or a model, might word it; as he may say it)
TIDY = [
    ("Just a friendly reminder! Your 'Dentist' starts at 2:30 PM!", "Your 'Dentist' starts at 2:30 PM."),
    ("Hey there! Your 'Dentist' starts in 5 minutes.", "Your 'Dentist' starts in 5 minutes."),
    ("Hey there, Sir! The backup is done!!", "The backup is done."),
    ("This is just a quick reminder that your 'Dentist' starts at 2:30 PM.", "Your 'Dentist' starts at 2:30 PM."),
    ("Good news, Sir! It is done!", "It is done."),
    ("The backup is done. Let me know if you need anything!", "The backup is done."),
    ("It is 34°C outside. Have a great day!", "It is 34°C outside."),
    ("The backup is done. Feel free to ask me for the log.", "The backup is done."),
    ("Welcome back, Sir. All systems are nominal.", "Welcome back, Sir."),
    ("Welcome back, Sir. Everything is in order.", "Welcome back, Sir."),
    ("Diagnostics complete. The CPU is at 97%.", "The CPU is at 97%."),
    ("I've been monitoring the systems in your absence. Two tasks completed.", "Two tasks completed."),
    ("We are running at peak efficiency. It is 3 PM.", "It is 3 PM."),
    ("Really?! Yes!", "Really? Yes."),
]
#: Nothing in these is chatter, and not one character of them may change.
AS_IS = [
    "I could not reach the news this morning.",
    "Diagnostics are not complete, Sir.",
    "Not all systems are operational: the camera failed.",
    "Everything is not in order, Sir.",
    "Sir, disk utilisation has exceeded 90%. Only 3.5GB remaining.",
    "Sir, CPU at 97% has been critical for 60 seconds. The heaviest process is chrome.exe.",
    "The temperature has dropped to -2.5°C, a 7.5° shift.",
    "Your 'Yahoo! sync' starts at 2:30 PM, Sir.",
    "Your 'Hey there! party' starts at 2:30 PM, Sir.",
    "Your 'All systems nominal: retro' starts at 12:05 AM, Sir.",
    "Your 'Mum's birthday!' starts at 9:00 AM, Sir.",
    "You have an upcoming appointment shortly, Sir.",
    "I scanned the folder, Sir: 3 duplicates.",
    "Line one\nline two",
    "",
]


def t_tidy():
    if phrasing is None:
        return check(False, "there is a guard")
    for raw, want in TIDY:
        got = phrasing.tidy(raw)
        check(got == want, f"{raw!r} -> {got!r}")
        check(phrasing.tidy(got) == got, f"twice is the same as once: {got!r}")
    for line in AS_IS:
        check(phrasing.tidy(line) == line, f"untouched: {line!r} -> {phrasing.tidy(line)!r}")
    check(phrasing.tidy(None) is None, "nothing stays nothing")


def t_brief():
    if phrasing is None:
        return check(False, "there is a guard")
    brief = phrasing.brief
    for line in [w for _r, w in TIDY] + [a for a in AS_IS if a and "\n" not in a]:
        said, cut = brief(line)
        check(not cut and said == line.replace("!", ""), f"short enough: said whole ({said!r})")
    said, cut = brief("One is done. Two is done. Three is done.")
    check((said, cut) == ("One is done. Two is done.", True), f"two sentences ({said!r})")
    said, cut = brief("One is done. Two is done. Three has failed.")
    check(cut and said.startswith("One is done.") and "Not all of it went well" in said, f"bad news is not cut in silence ({said!r})")
    said, cut = brief("The task you queued needs your authorisation, Sir: Rent.\n\nIt sends 'x' to somebody.\n\nSay 'approve task 1a' to do it.")
    check(cut and said == "The task you queued needs your authorisation, Sir: Rent. The details are on the HUD.",
          f"what he has to approve he is sent to read ({said!r})")
    long = "word " * 20
    said, cut = brief(f"One {long}. Two {long}.".replace(" .", "."))
    check(cut and said == f"One {long}".strip() + ".", "the second sentence does not fit: the first one")
    said, cut = brief(f"The build is ready at 4:30 PM, {long}and so on until the end of the line")
    check(cut and said == "The build is ready at 4:30 PM.", f"one long sentence: up to a clause ({said!r})")
    said, cut = brief(f"The build is ready at last, but {long}failed")
    check(cut and said == phrasing.ON_THE_HUD, f"...never up to the 'but' ({said!r})")
    said, cut = brief(long * 2)
    check(cut and said == phrasing.ON_THE_HUD, f"no place to stop: he is sent to the HUD ({said!r})")
    title = "'" + "A very long title " * 6 + "end'"
    said, cut = brief(f"Sir, your {title} starts in 8 minutes.")
    check(not cut and said.endswith("starts in 8 minutes.") and title in said, "a long title does not cost him the time")
    check(brief("Mr. Stark, 2.5 GB are left on C. It is late. Go.")[0] == "Mr. Stark, 2.5 GB are left on C. It is late.",
          "an abbreviation and a decimal end no sentence")
    for line in ("", None):
        check(brief(line) == ("", False), "nothing is nothing")


def t_figures():
    if phrasing is None:
        return check(False, "there is a guard")
    given = "CPU utilisation is at 97%, averaged over one second."
    check(not phrasing.invents_numbers("Sir, the CPU is at 97 percent.", given), "its own figure")
    check(not phrasing.invents_numbers("Sir, the CPU is nearly full.", given), "no figure")
    check(phrasing.invents_numbers("Sir, the CPU is at 97% and 84 degrees.", given), "a temperature nobody measured")


async def t_at_the_door():
    stim = StimulusPayload(kind="weather", say="Hey there! It rains!", public_say="Just a quick reminder!  Rain!",
                           hud=AlertPayload(level="info", title="Hey there! It rains!", message="Hey there! It rains!"))
    shown = [stim.say, stim.public_say, stim.hud.title, stim.hud.message]
    check(shown == ["It rains.", "Rain.", "It rains.", "It rains."], f"the HUD gets it clean as well ({shown})")
    with Care(at(14)) as r:
        await r.quietly(r.main["global_speak"]("Hey there! The backup is done! All systems nominal.", kind="routine"))
        check(r.said == ["The backup is done."], f"whoever words it, he says this ({r.said})")
        check([f.get("message") for f in r.frames if f.get("status") == "speaking"] == ["The backup is done."],
              "...and the HUD shows the words he says")
    long = "The backup is done. The report is done. The upload has failed. " + "It took a while. " * 5
    with Care(at(14)) as r:
        await r.quietly(r.main["global_speak"](long, kind="routine"))
        check(len(r.said) == 1 and words(r.said[0]) <= 26 and len(re.findall(r"[.?](?:\s|$)", r.said[0])) <= 2,
              f"two sentences, 26 words ({r.said})")
        check(r.shown() == [long.strip()], "...and all of it on the HUD")
    alarm = ("Security alert. I am detecting an unrecognized individual in the room. I have put the display into "
             "lockdown and alerted your phone. I have not locked the machine or changed any network setting.")
    with Care(at(14)) as r:
        await r.quietly(r.orch.handle(gate.stim("intruder", P.SAFETY, alarm)))
        await r.quietly(r.orch.handle(gate.stim("answer", P.USER, "One. Two. Three!")))
        check(r.said == [alarm, "One. Two. Three!"], f"an alarm and an answer are said in full ({r.said})")
    with Care(at(14), guest_present=True) as r:
        await r.remind("Yahoo! review")
        check(r.said == ["You have an upcoming appointment shortly, Sir."], f"the masked line is still the masked line ({r.said})")
    with Care(at(14)) as r:
        await r.remind("Yahoo! review")
        check(len(r.said) == 1 and "'Yahoo review'" in r.said[0] and "'Yahoo! review'" in " ".join(r.toasts()),
              f"a title keeps its mark where it is read ({r.said})")
    with Care(at(14)) as r:
        await r.quietly(r.agent._trigger_event("Hey there! The disk is full!", speak=False))
        check(r.shown() == ["The disk is full."], f"in standby, where nothing judges it, the same ({r.shown()})")


async def t_the_model():
    for wording, want in (("Sir, the CPU is at 99 percent.", "Sir, the CPU is at 99 percent."),
                          ("Sir, the CPU is at 99% and 91 degrees!", "Sir, the CPU is at 99%.")):
        with Care(at(14)) as r:
            sys.modules["brain"].synthesize_info_gen = lambda **kw: iter([wording])
            await r.quietly(r.overwatch(cpu=99.0)._check_cycle())
            check(r.said == [want], f"{wording!r}: {r.said}")
    with Care(at(14)) as r:
        if hasattr(r.budget, "back_off"):
            r.budget.back_off("cpu")
        await r.quietly(r.overwatch(cpu=99.0)._check_cycle())
        check(r.composed == [] and r.said == [], f"a subject he waved away is not worth a model ({r.composed})")


async def t_briefing():
    heads = ["Chips are up!", "A robot learns to cook", "Browsers agree on something"]
    with Care(at(8)) as r:
        r._set(gate.routines, "_fetch_headlines", lambda: heads)
        await r.quietly(r.scheduler().run_morning_briefing())
        check(r.said == ['Good morning, Sir: the news is led by "Chips are up". The others are on the HUD.'], f"one headline ({r.said})")
        check(all(h.strip("!") in " ".join(r.shown()) for h in heads), f"...three to read ({r.shown()})")
    for found, want in ((lambda: [], "Good morning, Sir: the news search came back empty."),
                        (lambda: 1 / 0, "Good morning, Sir: I could not reach the news this morning.")):
        with Care(at(8)) as r:
            r._set(gate.routines, "_fetch_headlines", found)
            await r.quietly(r.scheduler().run_morning_briefing())
            check(r.said == [want], f"honest about it ({r.said})")


def t_shipped_lines():
    if phrasing is None:
        return check(False, "there is a guard")
    lines = [*bm.GREETING_LINES, *bm.BREAK_LINES, *bm._WELCOME_BACK.values(), *bm._WELCOME_BACK_OPEN.values()]
    src = ast.parse((HERE / "background_monitor.py").read_text(encoding="utf-8"))
    for n in ast.walk(src):                              # and those that are put together as they are said
        if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) in ("message", "late_messages", "msg") \
                and "Security alert" not in ast.unparse(n.value):
            for part in (n.value.elts if isinstance(n.value, ast.List) else [n.value]):
                if isinstance(part, (ast.JoinedStr, ast.Constant)):
                    lines.append("".join(str(v.value) if isinstance(v, ast.Constant) else "12"
                                         for v in getattr(part, "values", [part])))
    check(len(lines) >= 18, f"the lines are found ({len(lines)})")
    for line in lines:
        check(phrasing.brief(line) == (line, False) and "!" not in line, f"said as it was written: {line!r}")
    from modules import worker_loop as w
    q = w.task_queue
    report = w._counted([{"status": s} for s in (q.DONE, q.DONE, q.NEEDS_CONFIRMATION, q.FAILED)])
    check(report == "While you were away, Sir, 2 queued tasks completed, 1 awaits your authorisation, 1 could not be completed."
          and phrasing.brief(report) == (report, False), f"many results are counted ({report!r})")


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
    for _fn in (t_tidy, t_brief, t_figures, t_at_the_door, t_the_model, t_briefing, t_shipped_lines):
        _run(_fn)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
