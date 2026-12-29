"""attention.py -- what he is doing right now, as far as this machine can tell (M3A).

One question, asked by everything that speaks unprompted: is this a moment to
interrupt? The answer is built from signals that already existed and never met:
the last key or mouse movement, the window in focus, a microphone held by a call,
the calendar event that is running, and who the camera sees.

PRIVACY. A window title is read here to tell a call from a web page, and it stops
here. What leaves is `Attention`: a category out of eight words, booleans and a
number of seconds. `AmbientStatePayload` refuses any other field, and the log line
about a change of focus names two categories.

Nothing here touches the network, the disk or a model, and every probe that fails
answers "I do not know" instead of raising. Off Windows they all answer that.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, NamedTuple, Optional

from modules.contracts import AmbientStatePayload, ambient_state_event
from modules.jlog import get_logger

_log = get_logger("ATTENTION")

IDLE_AFTER_S = 300.0         # no key and no mouse for this long: he is not working
ACTIVE_WITHIN_S = 600.0      # ...and for this long: he is probably not at the desk
GUEST_LINGER_S = 120.0       # a guest who looks away has not left
SAMPLE_EVERY_S = 5.0
#: Camera reads in a row. One odd look at a badly lit face is not a guest, and three looks at
#: him alone end the linger: run 020631 had two false guests in a dark room, two minutes each.
GUEST_READS = 2
OWNER_READS = 3
CAMERA_READ_S = 4.5          # the sampler looks every 5 s, now and then a little early

CALL_APPS = frozenset({"zoom.exe", "teams.exe", "ms-teams.exe", "skype.exe", "webex.exe", "ciscocollabhost.exe",
                       "discord.exe", "slack.exe", "whatsapp.exe", "whatsapp.root.exe", "telegram.exe"})
#: The same programs as the Store installs them, by the start of the package name.
CALL_PACKAGES = ("msteams", "microsoftteams", "microsoft.skypeapp", "5319275a.whatsapp")
BROWSERS = frozenset({"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe",
                      "arc.exe"})
CODING_APPS = frozenset({"code.exe", "code - insiders.exe", "cursor.exe", "windsurf.exe", "devenv.exe",
                         "pycharm64.exe", "idea64.exe", "webstorm64.exe", "phpstorm64.exe", "rider64.exe",
                         "clion64.exe", "goland64.exe", "studio64.exe", "sublime_text.exe", "notepad++.exe",
                         "windowsterminal.exe", "wt.exe", "powershell.exe", "pwsh.exe", "cmd.exe",
                         "mintty.exe", "claude.exe", "antigravity.exe"})
MEDIA_APPS = frozenset({"vlc.exe", "spotify.exe", "mpc-hc64.exe", "mpc-be64.exe", "mpv.exe", "potplayermini64.exe",
                        "wmplayer.exe", "microsoft.media.player.exe", "video.ui.exe", "netflix.exe", "plex.exe",
                        "stremio.exe"})
CREATIVE_APPS = frozenset({"photoshop.exe", "illustrator.exe", "indesign.exe", "afterfx.exe", "adobe premiere pro.exe",
                           "adobe audition.exe", "lightroom.exe", "figma.exe", "blender.exe", "resolve.exe",
                           "audacity.exe", "gimp.exe", "krita.exe", "inkscape.exe", "canva.exe", "obs64.exe",
                           "winword.exe", "excel.exe", "powerpnt.exe"})
#: Creative as well, but a letter or a table does not keep the processor busy for an hour.
_OFFICE = frozenset({"winword.exe", "excel.exe", "powerpnt.exe"})
SYSTEM_APPS = frozenset({"explorer.exe", "taskmgr.exe", "systemsettings.exe", "applicationframehost.exe",
                         "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe",
                         "lockapp.exe", "mmc.exe", "control.exe", "notepad.exe", "steam.exe",
                         "epicgameslauncher.exe"})
_GAME_FOLDER = re.compile(r"[\\/](steamapps[\\/]common|epic games|riot games|gog galaxy[\\/]games|gog games"
                          r"|xboxgames|ea games|ubisoft game launcher[\\/]games)[\\/]", re.I)
#: A tab or a window that IS a call, not a chat about one.
_CALL_TITLE = re.compile(r"^meet\s[-\u2013\u2014]\s|\bzoom (meeting|webinar)\b|\bmicrosoft teams meeting\b"
                         r"|\bmeeting (with|in)\b|\b(voice|video) call\b|\bcall with\b", re.I)
_MEDIA_TITLE = re.compile(r"\b(youtube|netflix|prime video|twitch|hotstar|spotify|disney\+)", re.I)
#: The HUD itself, as an Electron window or as a browser tab. It fills a screen all day.
_HUD_TITLE = re.compile(r"^j\.a\.r\.v\.i\.s\b", re.I)
_HUD_HOSTS = BROWSERS | {"electron.exe", "j.a.r.v.i.s. hud.exe"}


#: Programs whose windows fill a screen without being a film or a game: the shell's own (the
#: Alt+Tab picture is one), and J.A.R.V.I.S.'s overlays, which are Python windows.
_BACKDROPS = frozenset({"explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "textinputhost.exe",
                        "shellexperiencehost.exe", "lockapp.exe", "logonui.exe", "python.exe", "pythonw.exe"})
_DESKTOP_CLASSES = frozenset({"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"})


class Window(NamedTuple):
    """The window in focus. It does not leave this module."""
    exe: str = ""
    title: str = ""
    path: str = ""
    fills_screen: bool = False
    behind: bool = False         # a film or a game fills a monitor, whatever has the focus


class Pane(NamedTuple):
    """A window as large as its monitor's work area, from the scan."""
    rect: tuple
    monitor: tuple
    work: tuple                  # the monitor without its taskbar
    has_caption: bool = False
    backdrop: bool = False       # the shell's, or J.A.R.V.I.S.'s own
    focused: bool = False


@dataclass(frozen=True)
class Attention:
    app_category: str = "system"
    fullscreen: bool = False
    gaming: bool = False
    in_call: bool = False
    in_meeting: bool = False
    guest_present: bool = False
    focus_mode: bool = False
    idle_s: Optional[float] = None       # None: nothing here can tell
    heavy_work: bool = False             # a game or an editor that renders, touched or not


# ── pure rules ────────────────────────────────────────────────────────────────
def is_own_hud(win: Window) -> bool:
    return win.exe.lower() in _HUD_HOSTS and bool(_HUD_TITLE.match(win.title.strip()))


def categorise(win: Window) -> str:
    """One of the AmbientStatePayload categories, `idle` excepted."""
    exe = win.exe.lower()
    if is_own_hud(win):
        return "system"
    if exe in CALL_APPS:
        return "call"
    if exe in BROWSERS:
        if _CALL_TITLE.search(win.title):
            return "call"
        return "media" if _MEDIA_TITLE.search(win.title) else "browser"
    for names, category in ((CODING_APPS, "coding"), (MEDIA_APPS, "media"),
                            (CREATIVE_APPS, "creative"), (SYSTEM_APPS, "system")):
        if exe in names:
            return category
    # A program nobody listed, filling the screen, is a game far more often than not. A
    # wrong guess costs a silent toast; the other way round it costs him the match.
    if _GAME_FOLDER.search(win.path) or (exe and win.fills_screen):
        return "gaming"
    return "system"


def holds_a_call(mic_users: Iterable[str]) -> bool:
    """Does a program people make calls with have the microphone open? J.A.R.V.I.S. has it
    open all day, so python is not on the list."""
    for name in mic_users:
        low = str(name).lower()
        if low in CALL_APPS or low in BROWSERS or low.startswith(CALL_PACKAGES):
            return True
    return False


# ── probes (Windows; anywhere else they answer "unknown") ─────────────────────
def idle_seconds() -> Optional[float]:
    """Seconds since the last key or mouse movement, in any program."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _LastInput(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = _LastInput()
        info.cbSize = ctypes.sizeof(_LastInput)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        return elapsed_ms(ctypes.windll.kernel32.GetTickCount(), info.dwTime) / 1000.0
    except Exception:                                  # noqa: BLE001
        return None


def elapsed_ms(now: int, then: int) -> int:
    """Both are 32-bit counters that start again every 49.7 days."""
    return (int(now) - int(then)) & 0xFFFFFFFF


def is_backdrop(exe: str, title: str = "") -> bool:
    return exe.lower() in _BACKDROPS or is_own_hud(Window(exe, title))


def screen_filled(panes: "Iterable[Pane]") -> bool:
    """`panes` from the top down. Does a window without a title bar fill a monitor, with
    nothing in front of it but small windows, the shell and J.A.R.V.I.S. himself?

    A game behind a maximised editor does not count: he left it, and is working."""
    hidden = set()
    for p in panes:
        if p.backdrop or p.monitor in hidden:
            continue
        if covers(p.rect, p.monitor, p.has_caption):
            return True
        hidden.add(p.monitor)
    return False


def panes(titles: bool = True) -> "list[Pane]":
    """Every visible window as large as its monitor's work area, topmost first. About 1 ms;
    empty off Windows or when Windows does not answer. A browser's title is compared with the
    HUD's and dropped; `titles=False` does not even read it."""
    if sys.platform != "win32":
        return []
    out: "list[Pane]" = []
    try:
        import ctypes
        from ctypes import wintypes

        class _Monitor(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.WinDLL("user32")               # own handle: argtypes set here stay here
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
        user32.GetClassNameW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Monitor)]
        user32.IsWindowVisible.argtypes = user32.IsIconic.argtypes = [ctypes.c_void_p]
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        in_focus = user32.GetForegroundWindow()
        sides = lambda r: (r.left, r.top, r.right, r.bottom)  # noqa: E731

        def look(hwnd: int, _: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            rect, info = wintypes.RECT(), _Monitor()
            info.cbSize = ctypes.sizeof(_Monitor)
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)) or not user32.GetMonitorInfoW(
                    user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info)):
                return True
            if not covers(sides(rect), sides(info.rcWork), False):
                return True
            # 0x080000A0: clicks go through it, it cannot take the focus, or it is a tool window.
            cloaked, kind = wintypes.DWORD(), ctypes.create_unicode_buffer(64)
            dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
            user32.GetClassNameW(hwnd, kind, 64)
            if cloaked.value or user32.GetWindowLongW(hwnd, -20) & 0x080000A0 or kind.value in _DESKTOP_CLASSES:
                return True
            pid, exe, title = wintypes.DWORD(), "", ctypes.create_unicode_buffer(64)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == os.getpid():               # his own; asking it for a title could block
                return True
            try:
                import psutil
                exe = psutil.Process(pid.value).name()
            except Exception:                          # noqa: BLE001 -- a protected game has no name
                pass
            if titles and exe.lower() in _HUD_HOSTS:
                user32.GetWindowTextW(hwnd, title, 64)
            out.append(Pane(sides(rect), sides(info.rcMonitor), sides(info.rcWork),
                            (user32.GetWindowLongW(hwnd, -16) & 0x00C00000) == 0x00C00000,
                            is_backdrop(exe, title.value), hwnd == in_focus))
            return True

        user32.EnumWindows(ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, wintypes.LPARAM)(look), 0)
    except Exception:                                  # noqa: BLE001
        return []
    return out


def covers(rect, monitor, has_caption: bool) -> bool:
    return (not has_caption and rect[0] <= monitor[0] and rect[1] <= monitor[1]
            and rect[2] >= monitor[2] and rect[3] >= monitor[3])


def foreground() -> Window:
    """The window `screen_context` already knows about, whether it fills the screen, and
    whether another one behind it does. A private window comes back without its name, and
    stays that way."""
    from modules import screen_context
    snap = screen_context.current_context(probe=True)
    big = panes(titles=snap is not None)
    fills = any(p.focused and not p.backdrop and covers(p.rect, p.monitor, p.has_caption) for p in big)
    if snap is None:                                   # switched off by him: only the shape is read
        return Window(fills_screen=fills, behind=screen_filled(big))
    p, path = snap.payload, ""
    if p.pid and p.exe.lower() not in _HUD_HOSTS:
        try:
            import psutil
            path = psutil.Process(p.pid).exe()
        except Exception:                              # noqa: BLE001 -- a protected process
            path = ""
    return Window(p.exe, "" if p.excluded else p.title, path, fills, screen_filled(big))


_MIC_KEY = (r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone")
_FILETIME_EPOCH_S = 11644473600


def mic_users() -> "list[str]":
    """Programs that have the microphone open now, from the list Windows keeps for its own
    "in use" icon. Read only. An entry older than this boot was left by a crash."""
    if sys.platform != "win32":
        return []
    out: "list[str]" = []
    try:
        import winreg

        import psutil
        booted = psutil.boot_time()

        def walk(path: str) -> None:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                names = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
            for name in names:
                if name == "NonPackaged":
                    walk(path + "\\" + name)
                    continue
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path + "\\" + name) as key:
                        start = winreg.QueryValueEx(key, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(key, "LastUsedTimeStop")[0]
                except OSError:                        # never used it
                    continue
                if mic_is_open(start, stop, booted):
                    out.append(name.rsplit("#", 1)[-1])      # C:#Program Files#...#zoom.exe

        walk(_MIC_KEY)
    except Exception:                                  # noqa: BLE001
        return out
    return out


def mic_is_open(start: int, stop: int, booted: float) -> bool:
    return bool(start) and not stop and (start / 1e7 - _FILETIME_EPOCH_S) >= booted


def guest_in_view(owner: str) -> bool:
    """Is there a face in view that is not his? Read from the modules that already look;
    neither is started, or even imported, by asking."""
    ambient = sys.modules.get("ambient_vision")
    try:
        if ambient is not None and ambient.vision_is_fresh():
            seen = ambient.shared_optical_cache.get("people_in_view") or ()
            if any(str(p).upper() != str(owner).upper() for p in seen):
                return True
    except Exception:                                  # noqa: BLE001
        pass
    state = getattr(sys.modules.get("gesture_daemon"), "gesture_state", None)
    try:
        return bool(state.get("stranger")) if state is not None else False
    except Exception:                                  # noqa: BLE001
        return False


def camera_look(owner: str) -> "tuple[Optional[str], Any]":
    """("guest"; "owner" when he is there alone; None when nobody is, or nobody looks),
    and which picture says so. A picture that is None is a live reading."""
    ambient, cache = sys.modules.get("ambient_vision"), {}
    try:
        if ambient is not None and ambient.vision_is_fresh():
            cache = ambient.shared_optical_cache
    except Exception:                                  # noqa: BLE001 -- the other camera still counts
        pass
    hands = getattr(sys.modules.get("gesture_daemon"), "gesture_state", None) or {}
    if guest_in_view(owner):
        return "guest", None if hands.get("stranger") else cache.get("last_updated")
    if hands.get("owner"):
        return "owner", None
    return ("owner", cache.get("last_updated")) if cache.get("people_in_view") else (None, None)


def meeting_now() -> bool:
    """Is a calendar event running? The schedule daemon's last look, no request."""
    calendar = sys.modules.get("modules.calendar_agent")
    try:
        return bool(calendar.in_meeting()) if calendar is not None else False
    except Exception:                                  # noqa: BLE001
        return False


# ── the two objects main.py builds ────────────────────────────────────────────
class AttentionSensor:
    """`snapshot()` is one consistent reading. Cheap enough to take at every decision,
    and safe from any thread."""

    def __init__(self, *, owner: str, focus_fn: Callable[[], bool] = lambda: False,
                 window_fn: Callable[[], Window] = foreground,
                 idle_fn: Callable[[], Optional[float]] = idle_seconds,
                 mic_fn: Callable[[], Iterable[str]] = mic_users,
                 meeting_fn: Callable[[], bool] = meeting_now,
                 guest_fn: "Optional[Callable[[], tuple[Optional[str], Any]]]" = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._focus, self._window, self._idle = focus_fn, window_fn, idle_fn
        self._mic, self._meeting = mic_fn, meeting_fn
        self._guest = guest_fn or (lambda: camera_look(owner))
        self._clock = clock
        self._guest_seen: Optional[float] = None
        self._looked: "tuple[float, Any]" = (float("-inf"), None)      # the last read: when, which picture
        self._in_a_row: "tuple[Optional[str], int]" = (None, 0)
        self._counting = threading.Lock()
        self._focused: "Optional[tuple[str, bool]]" = None
        self._broken: "set[str]" = set()

    def _ask(self, name: str, probe: Callable[[], Any], unknown: Any) -> Any:
        try:
            return probe()
        except Exception as exc:                       # noqa: BLE001 -- one blind eye, not all
            if name not in self._broken:
                self._broken.add(name)
                _log.warn("attention probe failed; its signal is unknown", probe=name,
                          error=type(exc).__name__)
            return unknown

    def _guest_present(self) -> bool:
        """Asked at every decision, but a camera read counts once: a picture already seen, or
        a live reading taken a moment ago, says nothing new."""
        who, picture = self._ask("guest", self._guest, (None, None))
        with self._counting:
            now = self._clock()
            when, before = self._looked
            if now - when >= CAMERA_READ_S and (picture is None or picture != before):
                self._looked = (now, picture)
                same, n = self._in_a_row
                self._in_a_row = (who, n + 1 if who == same else 1)
                if who == "guest" and self._in_a_row[1] >= GUEST_READS:
                    self._guest_seen = now
                elif who == "owner" and self._in_a_row[1] >= OWNER_READS:
                    self._guest_seen = None
            return self._guest_seen is not None and now - self._guest_seen <= GUEST_LINGER_S

    def _note_focus(self, category: str, fullscreen: bool) -> None:
        """What had the focus when a silence ended was nowhere in the log of run 020631."""
        was, self._focused = self._focused, (category, fullscreen)
        if was is not None and was != self._focused:
            _log.info("focus moved", was=was[0], now=category, fullscreen=fullscreen)

    def snapshot(self) -> Attention:
        win = self._ask("window", self._window, Window())
        idle = self._ask("idle", self._idle, None)
        category = categorise(win)
        in_call = (bool(_CALL_TITLE.search(win.title)) and category == "call") or \
            holds_a_call(self._ask("mic", self._mic, ()))
        fullscreen = (win.fills_screen and not is_own_hud(win)) or win.behind
        gaming = category == "gaming"
        heavy = gaming or (category == "creative" and win.exe.lower() not in _OFFICE)
        # Somebody who watches a film or sits in a call touches nothing for an hour.
        if idle is not None and idle >= IDLE_AFTER_S and not (fullscreen or in_call or category == "media"):
            category = "idle"
        self._note_focus(category, fullscreen)
        return Attention(
            app_category=category, fullscreen=fullscreen, gaming=gaming, in_call=in_call,
            in_meeting=bool(self._ask("meeting", self._meeting, False)),
            guest_present=self._guest_present(),
            focus_mode=bool(self._ask("focus", self._focus, False)), idle_s=idle, heavy_work=heavy)


class AmbientReporter:
    """Publishes `ambient.state` when it changes, and only then.

    The bus keeps the last one (event_bus.STATE_TYPES), so a HUD that connects later gets
    it in its snapshot. `idle_sec` moves every second and is therefore not a change.
    """

    def __init__(self, publish: Callable[[Any], None], sensor: AttentionSensor, budget: Any, *,
                 locked_fn: Callable[[], bool], away_fn: Callable[[], bool],
                 working_fn: Callable[[], bool] = lambda: False,
                 every_s: float = SAMPLE_EVERY_S) -> None:
        self._publish, self._sensor, self._budget = publish, sensor, budget
        self._locked, self._away, self._working = locked_fn, away_fn, working_fn
        self._every_s = every_s
        self._last: Optional[dict] = None
        self._passing: Optional[str] = None
        self._turn = threading.Lock()

    def _mode(self, seen: Attention, quiet: bool) -> str:
        if self._locked():
            return "locked"
        if self._away():
            return "away"
        if quiet:
            return "quiet"
        if seen.in_call or seen.in_meeting or seen.gaming or seen.fullscreen:
            return "busy"
        return "focused" if seen.focus_mode or self._working() else "available"

    def reading(self) -> AmbientStatePayload:
        seen, quiet = self._sensor.snapshot(), self._budget.quiet_now()
        return AmbientStatePayload(
            app_category=seen.app_category, mode=self._mode(seen, quiet), fullscreen=seen.fullscreen,
            in_call=seen.in_call, in_meeting=seen.in_meeting, guest_present=seen.guest_present,
            quiet_hours=quiet, budget_used=self._budget.used(), budget_cap=self._budget.cap,
            idle_sec=None if seen.idle_s is None else int(seen.idle_s))

    def tick(self) -> bool:
        """One look. -> published? Any thread."""
        with self._turn:
            state = self.reading()
            key = state.model_dump(exclude={"idle_sec"})
            if key == self._last:
                self._passing = None
                return False
            if self._last is not None and {**key, "app_category": self._last["app_category"]} == self._last \
                    and self._passing != key["app_category"]:
                self._passing = key["app_category"]    # Alt+Tab passes through; wait for it to stay
                return False
            self._last, self._passing = key, None
        self._publish(ambient_state_event(state))
        return True

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except asyncio.CancelledError:
                raise
            except Exception as exc:                   # noqa: BLE001
                _log.error("ambient state skipped", error=f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(self._every_s)
