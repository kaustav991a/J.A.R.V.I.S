"""M4A.1, fixes 3 and 4: one bad look is not a guest, and a film stays a film when something else has the focus.

    venv/Scripts/python.exe test_m4a1_attention.py

Run 020631 (2026-12-29): twice a dark room made the camera call him a stranger, and for two
minutes each time his own lines were withheld from him. And a reminder that was held for a
film was spoken 19 s later, two seconds after something took the focus; the log did not say
what. The window scan runs against a Windows made of fakes: nothing is drawn. No .env, no
network, no camera, no row in logs/.
"""
import contextlib
import ctypes
import datetime
import io
import os
import re
import sys
import traceback
import types

import test_m3b_care as care                 # first: it isolates .env and logs/
from test_m3a_attention import modules_as, swapped
from test_m3a_delivery import at

from modules import attention as a, orchestrator
from modules.attention import AttentionSensor, Window

OWNER = "KAUSTAV"
_checks, _fails = 0, []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


# ── fix 4: who is in the room ───────────────────────────────────────────────
class Room:
    """The two cameras, a clock, and a sensor that looks through the real guest_in_view()."""

    def __init__(self):
        self.t, self.people, self.stamp = 1000.0, set(), 0.0
        self.hands = {"stranger": False, "owner": False}
        self.vision = types.SimpleNamespace(vision_is_fresh=lambda: self.stamp > 0, shared_optical_cache={})
        self.sensor = AttentionSensor(owner=OWNER, window_fn=Window, idle_fn=lambda: 1.0, mic_fn=lambda: (),
                                      meeting_fn=lambda: False, clock=lambda: self.t)

    def ask(self):
        self.vision.shared_optical_cache = {"people_in_view": self.people, "last_updated": self.stamp}
        with modules_as(ambient_vision=self.vision, gesture_daemon=types.SimpleNamespace(gesture_state=self.hands)), \
                contextlib.redirect_stdout(io.StringIO()):
            return self.sensor.snapshot().guest_present

    def picture(self, *people, after=5.0):
        """A new picture of the room camera."""
        self.t += after
        self.people, self.stamp = set(people), self.t
        return self.ask()

    def desk(self, stranger=False, owner=False, after=5.0):
        """The gesture camera, which has no pictures to count, only its verdict of now."""
        self.t += after
        self.hands.update(stranger=stranger, owner=owner)
        return self.ask()


WHO = "Unknown Person"


def t_one_bad_look():
    r = Room()
    check(r.picture(WHO) is False, "one picture with an unknown face: not a guest")
    check([r.ask() for _ in range(30)] == [False] * 30, "asked thirty times about that picture: still one look")
    r.t += 5
    check(r.ask() is False, "...also five seconds later, when the camera has taken no other")
    check(r.picture(OWNER) is False and r.picture(WHO) is False, "he is recognised, then missed once more: no")
    check(r.picture(WHO) is True, "the second in a row: a guest")
    r = Room()
    check([r.picture(x) for x in (WHO, OWNER) * 6] == [False] * 12, "a face at the limit, in and out for a minute: never")
    r = Room()
    r.picture(WHO)
    check(r.picture() is False and r.picture(WHO) is False, "nobody in view in between: they were not in a row")
    r = Room()
    r.picture(OWNER, "MOUSUMI")
    check(r.picture(OWNER, "MOUSUMI") is True, "somebody he knows is a guest as well")


def t_the_desk_camera():
    r = Room()
    check(r.desk(stranger=True) is False and r.ask() is False, "02:48:33: the desk camera's stranger, one look")
    check(r.desk(owner=True) is False, "and gone at the next: nothing was withheld from him")
    r = Room()
    r.desk(stranger=True)
    check([r.desk(stranger=True, after=1.0) for _ in range(3)] == [False] * 3, "three questions in three seconds are one look")
    check(r.desk(stranger=True, after=2.0) is True, "still there five seconds later: a guest")
    r = Room()
    r.desk(stranger=True)
    check(r.desk(stranger=True, after=4.9) is True, "a sampler that comes a little early is not made to wait another round")


def t_he_is_alone_again():
    def with_guest():
        r = Room()
        r.picture(OWNER, WHO)
        assert r.picture(OWNER, WHO) is True or a.__dict__.get("GUEST_READS") is None
        return r
    r = with_guest()
    t0 = r.t
    seen = [r.picture(OWNER) for _ in range(3)]
    check(seen == [True, True, False], f"three looks at him alone end it ({seen})")
    check(r.t - t0 == 15.0, f"after {r.t - t0:.0f} s, not 120")
    check(r.picture(WHO) is False, "and one bad look after that does not bring it back")
    r = with_guest()
    r.picture(OWNER), r.picture(OWNER), r.picture(OWNER, WHO)
    check(r.picture(OWNER) is True and r.picture(OWNER) is True, "the guest is seen again in between: the count starts over")
    r = with_guest()
    r.picture(OWNER), r.picture(OWNER)
    check([r.ask() for _ in range(20)] == [True] * 20, "asking often does not make him alone sooner")
    r = with_guest()
    check([r.picture() for _ in range(20)][-1] is True, "nobody in view is not him alone: the guest may be beside the camera")
    r.t += 130
    check(r.picture() is False, "...for two minutes, as before")
    r = with_guest()
    r.hands["owner"] = True
    check([r.desk(owner=True) for _ in range(3)] == [True] * 3, "the room camera's old picture still shows a guest: he is not alone")
    r.stamp = 0.0                                          # that camera stops
    check([r.desk(owner=True) for _ in range(3)] == [True, True, False], "the desk camera alone can say so too")


def t_what_a_look_says():
    r = Room()
    look = getattr(a, "camera_look", lambda o: None)
    for people, hands, want in (((), {}, (None, None)), ((OWNER,), {}, ("owner", 7.0)), ((OWNER, WHO), {}, ("guest", 7.0)),
                                ((WHO,), {"stranger": True}, ("guest", None)), ((), {"owner": True}, ("owner", None)),
                                ((OWNER,), {"stranger": True, "owner": True}, ("guest", None))):
        r.vision.shared_optical_cache = {"people_in_view": set(people), "last_updated": 7.0}
        r.stamp = 7.0
        with modules_as(ambient_vision=r.vision, gesture_daemon=types.SimpleNamespace(gesture_state=hands)):
            check(look(OWNER) == want, f"{people} and {hands}: {want} ({look(OWNER)})")

    def broken():
        raise RuntimeError("no camera")
    with modules_as(ambient_vision=types.SimpleNamespace(vision_is_fresh=broken),
                    gesture_daemon=types.SimpleNamespace(gesture_state={"stranger": True})):
        check(look(OWNER) == ("guest", None), "one camera broken: the other still counts")
    with modules_as(ambient_vision=None, gesture_daemon=None):
        check(look(OWNER) == (None, None), "no camera at all: nobody")


# ── fix 3: what fills the screen ────────────────────────────────────────────
A, A_WORK = (0, 0, 1920, 1080), (0, 0, 1920, 1040)
B, B_WORK = (1920, 0, 4480, 1440), (1920, 0, 4480, 1400)


def t_top_to_bottom():
    pane = getattr(a, "Pane", None)
    filled = getattr(a, "screen_filled", lambda p: None)
    if pane is None:
        return check(False, "there is no scan")
    film, editor = pane(A, A, A_WORK), pane((-8, -8, 1928, 1048), A, A_WORK, has_caption=True, focused=True)
    hud = pane((-8, -8, 1928, 1048), A, A_WORK, has_caption=True, backdrop=True, focused=True)
    for panes, want, why in (
            ([], False, "an empty desktop"), ([film], True, "a film, whatever has the focus"),
            ([editor, film], False, "a maximised editor in front of it: he left the film"),
            ([film, editor], True, "the film in front of the editor"),
            ([hud, film], True, "his own HUD in front of it does not end the film"),
            ([hud], False, "the HUD alone is not a film"), ([pane(A, A, A_WORK, backdrop=True)], False, "his lock screen, or Alt+Tab"),
            ([editor, pane(B, B, B_WORK)], True, "work on one monitor, a film on the other"),
            ([editor, pane(B, B, B_WORK, has_caption=True)], False, "two maximised windows without a taskbar")):
        check(filled(panes) is want, f"{why}: {want}")


class Fn:
    """A DLL function: argtypes and restype can be set on it."""
    def __init__(self, fn):
        self.fn = fn

    def __call__(self, *args):
        return self.fn(*args)


def windows(*wins, focus=0, me=4242):
    """user32 and dwmapi for this desktop, topmost first. Each window is a dict."""
    by = {i + 1: {"rect": A, "exe": "vlc.exe", "title": "", "cls": "W", **w} for i, w in enumerate(wins)}
    asked = []

    def rect(h, p):
        p._obj.left, p._obj.top, p._obj.right, p._obj.bottom = by[h]["rect"]
        return 1

    def monitor(m, p):
        for r, sides in ((p._obj.rcMonitor, (A, B)[m - 1]), (p._obj.rcWork, (A_WORK, B_WORK)[m - 1])):
            r.left, r.top, r.right, r.bottom = sides
        return 1

    def title(h, buf, n):
        asked.append(by[h]["exe"])
        buf.value = by[h]["title"][:n - 1]
        return 1

    def every(cb, _):
        for h in by:
            if not cb(h, 0):
                break
        return 1
    user32 = types.SimpleNamespace(
        GetForegroundWindow=Fn(lambda: focus), EnumWindows=Fn(every), GetWindowRect=Fn(rect), GetMonitorInfoW=Fn(monitor),
        MonitorFromWindow=Fn(lambda h, f: 2 if by[h]["rect"][0] >= 1920 else 1), GetWindowTextW=Fn(title),
        IsWindowVisible=Fn(lambda h: not by[h].get("hidden")), IsIconic=Fn(lambda h: bool(by[h].get("minimised"))),
        GetClassNameW=Fn(lambda h, buf, n: setattr(buf, "value", by[h]["cls"]) or 1),
        GetWindowLongW=Fn(lambda h, i: by[h].get("ex", 0) if i == -20 else 0x00C00000 if by[h].get("caption") else 0),
        GetWindowThreadProcessId=Fn(lambda h, p: setattr(p._obj, "value", me if by[h].get("mine") else 1000 + h) or 1))
    dwm = types.SimpleNamespace(DwmGetWindowAttribute=Fn(
        lambda h, i, p, n: setattr(p._obj, "value", int(bool(by[h].get("cloaked")))) or 0))

    class Process:
        def __init__(self, pid):
            self.w = by[pid - 1000]

        def name(self):
            if self.w["exe"] is None:
                raise PermissionError("protected")
            return self.w["exe"]
    return asked, user32, dwm, types.SimpleNamespace(Process=Process), me


@contextlib.contextmanager
def desktop(*wins, **kw):
    asked, user32, dwm, psutil, me = windows(*wins, **kw)
    real = ctypes.WinDLL if hasattr(ctypes, "WinDLL") else None
    ctypes.WinDLL = lambda name, *a_, **k: user32 if name == "user32" else dwm
    try:
        with modules_as(psutil=psutil), swapped(a.os if hasattr(a, "os") else os, getpid=lambda: me):
            yield asked
    finally:
        ctypes.WinDLL = real


SMALL = {"rect": (100, 100, 700, 500), "exe": "discord.exe", "caption": True}
WIDE = {"rect": (-8, -8, 1928, 1048), "caption": True}


def t_the_scan():
    if sys.platform != "win32":
        return
    scan = getattr(a, "panes", None)
    if scan is None:
        return check(False, "there is no scan")

    def filled(*wins, **kw):
        with desktop(*wins, **kw):
            return a.screen_filled(scan())
    check(filled({}, focus=1) is True, "a film in focus")
    check(filled(SMALL, {}, focus=1) is True, "a film, and a small window that took the focus (02:50:24)")
    check(filled({**WIDE, "exe": "code.exe"}, {}, focus=1) is False, "a film behind a maximised editor")
    check(filled({"rect": B}, {**WIDE, "exe": "code.exe"}, focus=2) is True, "a film on the second monitor")
    check(filled({"exe": None}, focus=0) is True, "a game that does not give its name is one all the same")
    for what, w in (("hidden", {"hidden": True}), ("minimised", {"minimised": True}), ("cloaked by Windows", {"cloaked": True}),
                    ("the desktop", {"cls": "Progman"}), ("the wallpaper", {"cls": "WorkerW"}), ("the taskbar", {"cls": "Shell_TrayWnd"}),
                    ("Explorer's Alt+Tab", {"exe": "explorer.exe"}), ("the cursor overlay", {"ex": 0x20}),
                    ("a window that never takes the focus", {"ex": 0x08000000}), ("a tool window", {"ex": 0x80}),
                    ("his lock screen", {"exe": "pythonw.exe"}), ("a window of this very process", {"mine": True}),
                    ("the HUD", {"exe": "electron.exe", "title": "J.A.R.V.I.S."}),
                    ("the HUD in a browser", {"exe": "Chrome.exe", "title": "J.A.R.V.I.S - Google Chrome"}),
                    ("a maximised window", {"caption": True}), ("a small one", SMALL)):
        check(filled(w, focus=1) is False, f"not a film: {what}")
        check(filled(w, {}, focus=1) is (what != "a maximised window"), f"...and the film behind {what}")
    with desktop({"exe": "chrome.exe", "title": "Private thing"}, {"exe": "vlc.exe", "title": "Another"}) as asked:
        scan()
    check(asked == ["chrome.exe"], f"a title is read only where the HUD could be, to know it is the HUD ({asked})")
    with desktop({}), swapped(a, sys=types.SimpleNamespace(platform="linux", modules=sys.modules)):
        check(scan() == [], "off Windows: nothing")
    real, ctypes.WinDLL = ctypes.WinDLL, lambda *x, **k: (_ for _ in ()).throw(OSError("no such dll"))
    try:
        check(scan() == [], "a Windows that does not answer: nothing, and no error")
    finally:
        ctypes.WinDLL = real


def t_it_reaches_the_sensor():
    if sys.platform != "win32":
        return
    from modules import screen_context
    snap = types.SimpleNamespace(payload=types.SimpleNamespace(exe="discord.exe", title="general", pid=0, excluded=False))
    for wins, focus, full, why in ((({**SMALL}, {}), 1, True, "a chat in front of a film"), (({**SMALL},), 1, False, "a chat"),
                                   (({}, {**WIDE}), 1, True, "a film")):
        with desktop(*wins, focus=focus), swapped(screen_context, current_context=lambda probe=False: snap):
            got = a.foreground()
            with contextlib.redirect_stdout(io.StringIO()):
                s = AttentionSensor(owner=OWNER, idle_fn=lambda: 1.0, mic_fn=lambda: (), meeting_fn=lambda: False).snapshot()
        check(s.fullscreen is full, f"{why}: fullscreen {full} ({got})")
        check(got.fills_screen is (why == "a film"), f"{why}: it is the one in focus: {why == 'a film'}")
    with desktop(SMALL, {"exe": "chrome.exe", "title": "Private thing"}, focus=1) as asked, \
            swapped(screen_context, current_context=lambda probe=False: None):
        check(a.foreground() == Window(fills_screen=False, behind=True) and asked == [],
              f"reading windows is switched off: only the shape is told, and no title is read ({asked})")


async def t_the_dwell():
    check(orchestrator.SETTLE_S == 12.0, f"twelve seconds ({orchestrator.SETTLE_S})")
    with care.Care(at(15), fullscreen=True) as r:
        await r.remind()
        for dip in (1, 3, 8, 11):
            r.seen["fullscreen"] = False
            await r.ticks(dip)
            r.seen["fullscreen"] = True
            await r.ticks(3)
            check(r.said == [], f"the film loses the screen for {dip} s: nothing is said ({r.said})")
        r.seen["fullscreen"] = False
        await r.ticks(11)
        check(r.said == [], "the film is over: not yet")
        await r.ticks(3)
        check(len(r.said) == 1, f"...now, once ({r.said})")


def t_the_log_names_no_window():
    wins = [Window("code.exe", "secret plan.md - Visual Studio Code", r"C:\apps\code.exe"),
            Window("chrome.exe", "Salary negotiation - Google Chrome"), Window("chrome.exe", "Another tab - Google Chrome"),
            Window("vlc.exe", "holiday.mkv", fills_screen=True), Window("odd.exe", "Odd Game", fills_screen=True)]
    now, log = [wins[0]], io.StringIO()
    s = AttentionSensor(owner=OWNER, window_fn=lambda: now[0], idle_fn=lambda: 1.0, mic_fn=lambda: (),
                        meeting_fn=lambda: False, guest_fn=lambda: (None, None))
    with contextlib.redirect_stdout(log):
        for w in wins:
            now[0] = w
            s.snapshot(), s.snapshot()
    lines = [l for l in log.getvalue().splitlines() if "focus moved" in l]
    check(len(lines) == 3, f"one line for each change of kind, none for a second tab ({lines})")
    words = "coding|browser|gaming|call|media|creative|system|idle"
    check(bool(lines) and all(re.fullmatch(rf"\[ATTENTION\] focus moved was=({words}) now=({words}) fullscreen=(True|False)", l)
                              for l in lines), f"two categories and a yes or no ({lines})")
    check(not re.search(r"secret|Salary|tab|holiday|Odd|\.exe|apps", log.getvalue()), "no title, no program, no folder")


if __name__ == "__main__":
    import asyncio
    for _n, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            asyncio.run(_f()) if asyncio.iscoroutinefunction(_f) else _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_n} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
