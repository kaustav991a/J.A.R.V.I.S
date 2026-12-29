import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m3a_attention.py - what he is doing, and nothing about which.

Sprint M3A. "Is this a moment to interrupt?" was answered from the uptime of the
program. It is now answered by modules/attention.py, and part of the answer goes to
every HUD client as `ambient.state`. So two things are pinned here: that the answer is
right, and that no window title, program name or event name can get out with it.

No real window, keyboard, microphone, calendar, camera, .env or logs/ row is touched:
every probe is replaced, and the two that talk to Windows are only checked for shape.
"""
import asyncio
import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-m3a-att-", ignore_cleanup_errors=True)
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

from pydantic import ValidationError  # noqa: E402

from modules import attention as at  # noqa: E402
from modules import calendar_agent, contracts, event_bus  # noqa: E402
from modules.attention import AmbientReporter, AttentionSensor, Window  # noqa: E402
from modules.contracts import AmbientStatePayload, Ev, Priority  # noqa: E402
from modules.interruption_budget import InterruptionBudget  # noqa: E402

OWNER = "KAUSTAV"
UTC = datetime.timezone.utc
_checks = 0
_fails: "list[str]" = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


@contextlib.contextmanager
def swapped(obj, **new):
    old = {k: getattr(obj, k) for k in new}
    for k, v in new.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


@contextlib.contextmanager
def modules_as(**mods):
    names = {k.replace("__", "."): v for k, v in mods.items()}
    old = {k: sys.modules.get(k) for k in names}
    for k, v in names.items():
        sys.modules.pop(k, None) if v is None else sys.modules.__setitem__(k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            sys.modules.pop(k, None) if v is None else sys.modules.__setitem__(k, v)


class World:
    """Every probe of an AttentionSensor, as plain attributes."""

    def __init__(self, **kw):
        self.win, self.idle, self.mic = Window("code.exe", "main.py - Visual Studio Code"), 3.0, []
        self.meeting = self.guest = self.focus = False
        self.t = 0.0
        self.__dict__.update(kw)
        self.sensor = AttentionSensor(
            owner=OWNER, window_fn=lambda: self.win, idle_fn=lambda: self.idle, mic_fn=lambda: self.mic,
            meeting_fn=lambda: self.meeting, guest_fn=lambda: ("guest" if self.guest else None, None), focus_fn=lambda: self.focus,
            clock=lambda: self.t)

    def see(self, **kw):
        self.__dict__.update(kw)
        return self.sensor.snapshot()


# ── idle time ───────────────────────────────────────────────────────────────
def t_idle():
    check(at.elapsed_ms(5_000, 2_000) == 3_000, "idle time is now minus the last input")
    check(at.elapsed_ms(1_000, 0xFFFFFFFF - 999) == 2_000, "...also when the 49.7-day counter has just wrapped")
    with swapped(at, sys=types.SimpleNamespace(platform="linux", modules=sys.modules)):
        check(at.idle_seconds() is None, "off Windows: unknown, not zero")
        check(at.panes() == [] and at.mic_users() == [], "...and the other two probes stay quiet")
    if sys.platform == "win32":
        idle = at.idle_seconds()
        check(isinstance(idle, float) and 0 <= idle < 50 * 86400, "the real GetLastInputInfo gives seconds")
    w = World()
    check(w.see(idle=299).app_category == "coding", "a pause to think is not idle")
    check(w.see(idle=300).app_category == "idle", "five minutes without a key is")
    check(w.see(idle=None).app_category == "coding", "unknown idle time does not make him idle")
    film = Window("vlc.exe", "film.mkv", fills_screen=True)
    check(w.see(idle=4000, win=film).app_category == "media", "somebody watching a film is not idle")
    check(w.see(idle=4000, win=Window("chrome.exe", "x"), mic=["chrome.exe"]).in_call,
          "...nor is somebody in a call")


# ── what kind of program ────────────────────────────────────────────────────
def t_category():
    table = [
        (Window("Code.exe", "x"), "coding"), (Window("WindowsTerminal.exe", "x"), "coding"),
        (Window("chrome.exe", "Inbox"), "browser"), (Window("msedge.exe", "News"), "browser"),
        (Window("chrome.exe", "A song - YouTube - Google Chrome"), "media"), (Window("vlc.exe", "x"), "media"),
        (Window("chrome.exe", "Meet - abc-defg-hij - Google Chrome"), "call"), (Window("Zoom.exe", "x"), "call"),
        (Window("ms-teams.exe", "x"), "call"), (Window("Photoshop.exe", "x"), "creative"),
        (Window("explorer.exe", "x"), "system"), (Window("", ""), "system"), (Window("odd.exe", "x"), "system"),
        (Window("odd.exe", "x", fills_screen=True), "gaming"),
        (Window("odd.exe", "x", r"D:\SteamLibrary\steamapps\common\Odd\odd.exe"), "gaming"),
        (Window("vlc.exe", "x", fills_screen=True), "media"),
        (Window("chrome.exe", "How to meet people - Google Chrome"), "browser"),
        (Window("", "", fills_screen=True), "system"),
    ]
    for win, want in table:
        got = at.categorise(win)
        check(got == want, f"{win.exe or 'a private window'} / {win.title[:30]!r} is {want} (got {got})")
    screen = (0, 0, 1920, 1080)
    check(at.covers(screen, screen, False), "a borderless window over the whole monitor is fullscreen")
    check(not at.covers(screen, screen, True), "...one with a title bar is not")
    check(not at.covers((0, 0, 1920, 1040), screen, False), "...nor one that leaves the taskbar free")
    check(at.covers((-1920, 0, 0, 1080), (-1920, 0, 0, 1080), False), "a second monitor counts the same")
    w = World()
    check(w.see(win=Window("odd.exe", "x", fills_screen=True)).gaming, "a game is `gaming` and...")
    check(w.see().fullscreen, "...`fullscreen`")
    for host in ("electron.exe", "chrome.exe"):
        s = w.see(win=Window(host, "J.A.R.V.I.S. HUD", fills_screen=True))
        check(not s.fullscreen and not s.gaming and s.app_category == "system",
              f"his own HUD filling a screen ({host}) silences nobody")


def t_call():
    check(at.holds_a_call(["zoom.exe"]) and at.holds_a_call(["Chrome.exe"]) and at.holds_a_call(["MSTeams_8wekyb"]),
          "a call program or a browser that holds the microphone is a call")
    check(not at.holds_a_call(["python.exe", "pythonw.exe", "obs64.exe"]),
          "J.A.R.V.I.S. listening is not a call")
    boot = 1_700_000_000.0
    ticks = lambda unix: int((unix + 11644473600) * 1e7)  # noqa: E731
    check(at.mic_is_open(ticks(boot + 60), 0, boot), "started after this boot and not stopped: open")
    check(not at.mic_is_open(ticks(boot + 60), ticks(boot + 90), boot), "...stopped: closed")
    check(not at.mic_is_open(ticks(boot - 60), 0, boot), "...left behind by a crash before this boot: closed")
    w = World()
    check(not w.see(win=Window("discord.exe", "general")).in_call, "a chat program in front is not a call yet")
    check(w.see(mic=["discord.exe"]).in_call, "...with the microphone open it is")
    check(w.see(mic=[], win=Window("chrome.exe", "Meet - abc-defg-hij")).in_call, "a muted Meet tab is a call")
    check(w.see(win=Window("code.exe", "x"), mic=["zoom.exe"]).in_call, "a call behind another window is a call")


# ── meetings ────────────────────────────────────────────────────────────────
def t_meeting():
    now = datetime.datetime.now(UTC)
    iso = lambda m: (now + datetime.timedelta(minutes=m)).isoformat()  # noqa: E731
    ev = lambda name, a, b, **kw: {"id": name, "summary": name, "start": {"dateTime": iso(a)},  # noqa: E731
                                   "end": {"dateTime": iso(b)}, **kw}
    asked = []

    def look(*items):
        class Reply:
            def list(self, **kw):
                asked.append(kw)
                return types.SimpleNamespace(execute=lambda: {"items": list(items)})

        with swapped(calendar_agent, _get_service=lambda: types.SimpleNamespace(events=lambda: Reply())):
            return calendar_agent.CalendarAgent().get_upcoming(minutes=30)

    up = look(ev("standup", -10, 20), ev("review", 12, 40))
    check(calendar_agent.in_meeting(), "an event that has begun and not ended is a meeting")
    check([e["id"] for e in up] == ["review"] and set(up[0]) == {"id", "summary", "start", "minutes_until"},
          f"...and the upcoming list is what it was ({up})")
    check(len(asked) == 1, "one look at the calendar answers both")
    check(asked[0]["maxResults"] >= 10, "running and all-day events cannot crowd out the next one")
    check(at.meeting_now(), "attention reads it")
    check(not calendar_agent.in_meeting(now + datetime.timedelta(minutes=21)), "it is over when it ends")
    look(ev("review", 12, 40))
    check(not calendar_agent.in_meeting(), "an event that has not begun is not a meeting")
    for name, item in (("an all-day event", {"id": "x", "summary": "x", "start": {"date": "2026-12-28"},
                                             "end": {"date": "2026-12-29"}}),
                       ("free time", ev("x", -5, 5, transparency="transparent")),
                       ("a cancelled one", ev("x", -5, 5, status="cancelled")),
                       ("one he declined", ev("x", -5, 5, attendees=[{"self": True, "responseStatus": "declined"}]))):
        look(item)
        check(not calendar_agent.in_meeting(), f"{name} is not a meeting")
    look(ev("x", -5, 5, attendees=[{"responseStatus": "declined"}, {"self": True, "responseStatus": "accepted"}]))
    check(calendar_agent.in_meeting(), "somebody else declining does not end it")
    look()
    with modules_as(modules__calendar_agent=None):
        check(at.meeting_now() is False, "no calendar loaded: no meeting, and none is loaded to ask")


# ── guests ──────────────────────────────────────────────────────────────────
def t_guest():
    fresh = {"v": True}
    seen = {"people_in_view": set()}
    vision = types.SimpleNamespace(vision_is_fresh=lambda: fresh["v"], shared_optical_cache=seen)
    hands = types.SimpleNamespace(gesture_state={"stranger": False})
    with modules_as(ambient_vision=vision, gesture_daemon=hands):
        for people, want in ((set(), False), ({OWNER}, False), ({"Kaustav"}, False),
                             ({OWNER, "Unknown Person"}, True), ({"MOUSUMI"}, True)):
            seen["people_in_view"] = people
            check(at.guest_in_view(OWNER) is want, f"in view {sorted(people)}: guest {want}")
        fresh["v"] = False
        check(not at.guest_in_view(OWNER), "a picture nobody refreshed says nothing")
        hands.gesture_state["stranger"] = True
        check(at.guest_in_view(OWNER), "the gesture camera's stranger is a guest too")
    with modules_as(ambient_vision=None, gesture_daemon=None):
        check(not at.guest_in_view(OWNER) and "ambient_vision" not in sys.modules,
              "no camera running: no guest, and none is started to look")
    w = World()
    w.see(guest=True)
    check(w.see(t=5).guest_present, "a guest is present, from the second look on (test_m4a1_attention.py)")
    check(w.see(guest=False, t=124).guest_present, "...still, when they look away for a moment")
    check(not w.see(t=126).guest_present, "...and gone after two minutes")


# ── nothing gets out ────────────────────────────────────────────────────────
class Reporter:
    def __init__(self, world, **kw):
        self.sent, self.flags = [], {"locked": False, "away": False, "working": False}
        self.when = datetime.datetime(2026, 12, 28, 15, 0)
        self.budget = InterruptionBudget(wall=lambda: self.when)
        self.rep = AmbientReporter(self.sent.append, world.sensor, self.budget,
                                   locked_fn=lambda: self.flags["locked"], away_fn=lambda: self.flags["away"],
                                   working_fn=lambda: self.flags["working"], **kw)

    def state(self):
        self.rep.tick()
        self.rep.tick()                              # a new category has to stay for two looks
        return self.sent[-1].payload


def t_nothing_leaks():
    secret, program = "Offer letter 48 LPA - private.docx", "topsecret_tool.exe"
    w = World(win=Window(program, secret, rf"C:\Users\someone\{program}", True), meeting=True, mic=["zoom.exe"])
    r = Reporter(w)
    r.state()
    sent = " ".join(e.model_dump_json() for e in r.sent).lower()
    for word in ("offer", "letter", "lpa", "private.docx", "topsecret", "someone", "zoom", ".exe"):
        check(word not in sent, f"ambient.state does not carry {word!r}")
    want = {"app_category", "mode", "fullscreen", "in_call", "in_meeting", "guest_present", "quiet_hours",
            "budget_used", "budget_cap", "idle_sec"}
    check(set(r.sent[-1].payload) == want, f"...only the agreed fields ({set(r.sent[-1].payload) ^ want})")
    check(not (want & {"title", "exe", "pid"}) and not {"title", "exe", "path"} & set(vars(w.see())),
          "the snapshot the Orchestrator gets has no title either")
    ok = {"app_category": "coding", "mode": "available"}
    for bad in ({**ok, "title": secret}, {**ok, "app_category": secret}, {**ok, "mode": "napping"},
                {**ok, "exe": program}):
        try:
            AmbientStatePayload(**bad)
            check(False, f"the contract refuses {bad}")
        except ValidationError:
            check(True, "refused")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        w.sensor._window = lambda: (_ for _ in ()).throw(RuntimeError(secret))
        seen = [w.sensor.snapshot() for _ in range(3)][-1]
    check(seen.app_category == "system" and seen.in_meeting, "one blind probe does not blind the others")
    check("Offer letter" not in out.getvalue() and out.getvalue().count("probe failed") == 1,
          f"...and is logged once, without the title ({out.getvalue()!r})")


# ── ambient.state ───────────────────────────────────────────────────────────
def t_when_it_is_sent():
    w = World()
    r = Reporter(w)
    r.rep.tick()
    check(len(r.sent) == 1, "the first look is sent")
    for i in range(50):
        w.idle = float(i)
        r.rep.tick()
    check(len(r.sent) == 1, f"idle seconds passing are not a change ({len(r.sent)})")
    w.win = Window("chrome.exe", "x")
    r.rep.tick()
    w.win = Window("code.exe", "x")
    r.rep.tick()
    check(len(r.sent) == 1, "a window he only passes through is not one either")
    w.win = Window("chrome.exe", "x")
    r.rep.tick(), r.rep.tick(), r.rep.tick()
    check([e.payload["app_category"] for e in r.sent] == ["coding", "browser"], "one he stays in is, once")
    w.mic = ["zoom.exe"]
    r.rep.tick()
    check(len(r.sent) == 3 and r.sent[-1].payload["in_call"], "a call is sent at the first look")
    e = r.sent[-1]
    check(e.type == Ev.AMBIENT_STATE and e.priority == Priority.AMBIENT, "as ambient.state, never spoken")


def t_modes():
    w = World()
    r = Reporter(w)
    check(r.state()["mode"] == "available", "nothing going on: available")
    r.flags["working"] = True
    check(r.state()["mode"] == "focused", "he has just given commands: focused")
    r.flags["working"] = False
    w.focus = True
    check(r.state()["mode"] == "focused", "focus mode: focused")
    for flag in ("in_call", "in_meeting", "fullscreen", "gaming"):
        w = World(focus=True, meeting=flag == "in_meeting", mic=["zoom.exe"] if flag == "in_call" else [])
        if flag == "fullscreen":
            w.win = Window("vlc.exe", "x", fills_screen=True)
        if flag == "gaming":
            w.win = Window("odd.exe", "x", r"D:\Riot Games\odd.exe")
        r2 = Reporter(w)
        p = r2.state()
        check(p["mode"] == "busy" and (flag == "gaming" or p[flag]), f"{flag}: busy ({p})")
    r2.when = datetime.datetime(2026, 12, 28, 2, 0)
    p = r2.state()
    check(p["mode"] == "quiet" and p["quiet_hours"], "02:00: quiet, whatever he does")
    r2.flags["away"] = True
    check(r2.state()["mode"] == "away", "away comes before quiet")
    r2.flags["locked"] = True
    check(r2.state()["mode"] == "locked", "...and locked before away")
    r2.budget.spoken(Priority.PROACTIVE, "routine")
    p = r2.state()
    check(p["budget_used"] == 1 and p["budget_cap"] == 2, f"the budget is on it ({p})")


async def t_contract_and_replay():
    check(contracts.Ev.AMBIENT_STATE.value == "ambient.state", "the event has its agreed name")
    check(Ev.AMBIENT_STATE in event_bus.STATE_TYPES, "it is a state: the bus keeps the last one")
    bus = event_bus.EventBus(asyncio.get_running_loop())
    w = World()
    r = Reporter(w)
    r.rep._publish = bus.publish_threadsafe
    await asyncio.to_thread(r.rep.tick)
    w.mic = ["zoom.exe"]
    await asyncio.to_thread(r.rep.tick)
    await asyncio.sleep(0.05)
    kept = json.dumps(bus.snapshot(), default=str)
    check("ambient.state" in kept and '"in_call": true' in kept and '"in_call": false' not in kept,
          f"a HUD that connects later gets the last one ({kept[:200]})")
    task = asyncio.create_task(AmbientReporter(r.sent.append, w.sensor, r.budget, locked_fn=lambda: 1 / 0,
                                               away_fn=lambda: False, every_s=0.01).run())
    with contextlib.redirect_stdout(io.StringIO()):
        await asyncio.sleep(0.05)
    check(not task.done(), "a failing look does not end the loop")
    task.cancel()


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
    for _fn in (t_idle, t_category, t_call, t_meeting, t_guest, t_nothing_leaks, t_when_it_is_sent, t_modes,
                t_contract_and_replay):
        _run(_fn)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
