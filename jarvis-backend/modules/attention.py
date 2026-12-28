"""attention.py -- what he is doing right now, as far as this machine can tell (M3A).

One question, asked by everything that speaks unprompted: is this a moment to
interrupt? The answer is built from signals that already existed and never met:
the last key or mouse movement, the window in focus, a microphone held by a call,
the calendar event that is running, and who the camera sees.

PRIVACY. A window title is read here to tell a call from a web page, and it stops
here. What leaves is `Attention`: a category out of eight words, booleans and a
number of seconds. `AmbientStatePayload` refuses any other field.

Nothing here touches the network, the disk or a model, and every probe that fails
answers "I do not know" instead of raising. Off Windows they all answer that.
"""
from __future__ import annotations

import asyncio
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


class Window(NamedTuple):
    """The window in focus. It does not leave this module."""
    exe: str = ""
    title: str = ""
    path: str = ""
    fills_screen: bool = False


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


def fills_screen() -> bool:
    """Does the window in focus cover its whole monitor without a title bar? That is a
    game, a film or a slide show; a maximised window keeps its caption."""
    if sys.platform != "win32":
        return False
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
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value in ("Progman", "WorkerW", "Shell_TrayWnd"):    # the desktop itself
            return False
        rect, info = wintypes.RECT(), _Monitor()
        info.cbSize = ctypes.sizeof(_Monitor)
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)) or not user32.GetMonitorInfoW(
                user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info)):
            return False
        has_caption = (user32.GetWindowLongW(hwnd, -16) & 0x00C00000) == 0x00C00000
        m = info.rcMonitor
        return covers((rect.left, rect.top, rect.right, rect.bottom), (m.left, m.top, m.right, m.bottom),
                      has_caption)
    except Exception:                                  # noqa: BLE001
        return False


def covers(rect, monitor, has_caption: bool) -> bool:
    return (not has_caption and rect[0] <= monitor[0] and rect[1] <= monitor[1]
            and rect[2] >= monitor[2] and rect[3] >= monitor[3])


def foreground() -> Window:
    """The window `screen_context` already knows about, and whether it fills the screen.
    A private window comes back without its name, and stays that way."""
    from modules import screen_context
    snap = screen_context.current_context(probe=True)
    if snap is None:                                   # switched off by him: only the shape is read
        return Window(fills_screen=fills_screen())
    p, path = snap.payload, ""
    if p.pid and p.exe.lower() not in _HUD_HOSTS:
        try:
            import psutil
            path = psutil.Process(p.pid).exe()
        except Exception:                              # noqa: BLE001 -- a protected process
            path = ""
    return Window(p.exe, "" if p.excluded else p.title, path, fills_screen())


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
                 guest_fn: Optional[Callable[[], bool]] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._focus, self._window, self._idle = focus_fn, window_fn, idle_fn
        self._mic, self._meeting = mic_fn, meeting_fn
        self._guest = guest_fn or (lambda: guest_in_view(owner))
        self._clock = clock
        self._guest_seen: Optional[float] = None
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
        now = self._clock()
        if self._ask("guest", self._guest, False):
            self._guest_seen = now
        return self._guest_seen is not None and now - self._guest_seen <= GUEST_LINGER_S

    def snapshot(self) -> Attention:
        win = self._ask("window", self._window, Window())
        idle = self._ask("idle", self._idle, None)
        category = categorise(win)
        in_call = (bool(_CALL_TITLE.search(win.title)) and category == "call") or \
            holds_a_call(self._ask("mic", self._mic, ()))
        fullscreen = win.fills_screen and not is_own_hud(win)
        gaming = category == "gaming"
        heavy = gaming or (category == "creative" and win.exe.lower() not in _OFFICE)
        # Somebody who watches a film or sits in a call touches nothing for an hour.
        if idle is not None and idle >= IDLE_AFTER_S and not (fullscreen or in_call or category == "media"):
            category = "idle"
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
