"""WP-3.5 -- active screen context.

A `SensorDaemon` that always knows WHICH window is in focus and, while the user is
talking to JARVIS, keeps exactly ONE small JPEG of the monitor that window is on,
in memory, so "fix this error" needs no screenshot delay.

Contract (blueprint WP-3.5):
  * each tick reads the foreground window (title, pid, exe) and publishes
    `Ev.SCREEN_CONTEXT` on CHANGE only;
  * at demand >= WATCH, after `DWELL_S` on a window, the monitor holding it is
    grabbed; one JPEG (quality 80, long side <= 1600) + a 64-bit dHash is kept. An
    identical hash neither re-encodes nor replaces the frame;
  * a title matching `jarvis_screen_exclude` (case-insensitive) -> `excluded=True`,
    NO capture, and any cached frame is dropped. The published title is redacted;
  * no capture while the soft lock is up (frame dropped as well);
  * NOTHING touches the disk and NO model is called here.

Every OS touch point is an injectable callable, so the harness never sees the real
desktop. Ticks run on the base class's sensor thread, never on the event loop.
"""
from __future__ import annotations

import base64
import sys
import threading
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Callable, Iterable, Optional

from modules.config import get_settings
from modules.contracts import (
    DemandTier, Ev, ScreenContextPayload, SensorDaemon, Source, make_event,
)
from modules.jlog import get_logger

TAG = "SCREEN_CTX"
_log = get_logger(TAG)

DWELL_S = 1.5            # time on a new window before the first capture
REGRAB_S = 1.0           # re-grab cadence while WATCH (hash dedupe makes it cheap)
JPEG_QUALITY = 80
MAX_LONG_SIDE = 1600
FRESH_PROMPT_S = 5.0     # a window reading older than this is "stale" for the prompt
REDACTED_TITLE = "[private window]"

#: Voice states during which a screen read is plausible. LISTENING raises demand;
#: THINKING/EXECUTING keep it up so the frame is still fresh when the turn reads it.
_WATCH_STATES = frozenset({"LISTENING", "FOLLOWUP_LISTENING", "THINKING", "EXECUTING"})

Foreground = Callable[[], "tuple[int, str, int]"]


# ── real Win32 / psutil / ImageGrab hooks (never reached by the harness) ──────
def _win32_foreground() -> "tuple[int, str, int]":
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0, "", 0
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(hwnd), buf.value, int(pid.value)


def _psutil_name(pid: int) -> str:
    import psutil
    return psutil.Process(pid).name()


def _grab_monitor_of(hwnd: int) -> Any:
    """PIL image of the monitor that contains `hwnd` (nearest monitor)."""
    import ctypes
    from ctypes import wintypes
    from PIL import ImageGrab

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    user32 = ctypes.windll.user32
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFO)]
    mon = user32.MonitorFromWindow(hwnd, 2)          # MONITOR_DEFAULTTONEAREST
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return ImageGrab.grab()
    r = info.rcMonitor
    return ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True)


def _soft_lock_up() -> bool:
    """The real soft-lock signal is `gesture_daemon.gesture_state["locked"]`. Looked up
    through sys.modules so this module never imports the camera stack."""
    voice_lock = sys.modules.get("modules.soft_lock")   # a lock he asked for by voice
    try:
        if voice_lock is not None and voice_lock.is_up():
            return True
    except Exception:                                  # noqa: BLE001
        pass
    mod = sys.modules.get("gesture_daemon")
    state = getattr(mod, "gesture_state", None)
    try:
        return bool(state.get("locked")) if state is not None else False
    except Exception:                                  # noqa: BLE001
        return False


def parse_excludes(raw: Any) -> "tuple[str, ...]":
    if raw is None:
        return ()
    items = raw.split(",") if isinstance(raw, str) else list(raw)
    return tuple(t.strip().lower() for t in items if str(t).strip())


def dhash64(img: Any) -> str:
    """64-bit difference hash, 16 hex chars."""
    g = img.convert("L").resize((9, 8))
    px = list(g.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return f"{bits:016x}"


@dataclass(frozen=True)
class ScreenSnapshot:
    payload: ScreenContextPayload
    jpeg: Optional[bytes]            # None when excluded / cold / locked / below WATCH
    frame_age_s: Optional[float]
    read_age_s: float                # age of the window reading itself

    def jpeg_b64(self) -> Optional[str]:
        return base64.b64encode(self.jpeg).decode("ascii") if self.jpeg else None


class ScreenContextDaemon(SensorDaemon):
    name = "screen_context"

    def __init__(self, publish: Callable[[Any], None], *,
                 foreground: Optional[Foreground] = None,
                 exe_of: Optional[Callable[[int], str]] = None,
                 grab: Optional[Callable[[int], Any]] = None,
                 soft_lock: Optional[Callable[[], bool]] = None,
                 exclude: Optional[Iterable[str]] = None,
                 enabled: Optional[bool] = None,
                 clock: Optional[Callable[[], float]] = None) -> None:
        kwargs = {"clock": clock} if clock is not None else {}
        super().__init__(publish, **kwargs)
        settings = get_settings()
        self._foreground = foreground or _win32_foreground
        self._exe_of = exe_of or _psutil_name
        self._grab = grab or _grab_monitor_of
        self._soft_lock = soft_lock or _soft_lock_up
        self._exclude = parse_excludes(settings.jarvis_screen_exclude if exclude is None else exclude)
        self._enabled = bool(settings.jarvis_screen_context if enabled is None else enabled)
        self._state_lock = threading.Lock()
        self._key: Optional[tuple] = None
        self._exe = ""
        self._title = ""
        self._pid = 0
        self._excluded = False
        self._since = 0.0
        self._read_at: Optional[float] = None
        self._jpeg: Optional[bytes] = None
        self._hash: Optional[str] = None
        self._frame_at: Optional[float] = None
        self._grabbed_at: Optional[float] = None
        self.captures = 0            # grabs performed (harness + health insight)
        self.encodes = 0             # JPEG encodes performed

    # lifecycle -------------------------------------------------------------
    def start(self) -> None:
        set_daemon(self)
        super().start()

    def stop(self, timeout: float = 3.0) -> None:
        super().stop(timeout)
        self._drop_frame()
        clear_daemon(self)

    def attach(self, bus: Any) -> Callable[[], None]:
        """Subscribe to VOICE_STATE (call on the loop thread). Returns the unsubscribe."""
        return bus.subscribe(Ev.VOICE_STATE, self._on_voice_state, name="screen_context")

    def _on_voice_state(self, evt: Any) -> None:
        state = str((getattr(evt, "payload", None) or {}).get("state", ""))
        if state in _WATCH_STATES:
            self.set_demand(DemandTier.WATCH, f"voice {state}")
        else:
            self.set_demand(DemandTier.IDLE, f"voice {state}")
            if state:
                self._drop_frame()       # the pixels outlive the conversation for no one

    # SensorDaemon surface --------------------------------------------------
    def _setup(self) -> None:
        pass

    def _teardown(self) -> None:
        self._drop_frame()

    def _is_excluded(self, title: str) -> bool:
        low = (title or "").lower()
        return any(term in low for term in self._exclude)

    def _drop_frame(self) -> None:
        with self._state_lock:
            self._jpeg = self._hash = self._frame_at = self._grabbed_at = None

    def _tick(self) -> None:
        if not self._enabled:
            return
        now = self._clock()
        hwnd, title, pid = self._foreground()
        key = (hwnd, title, pid)
        excluded = self._is_excluded(title)
        if key != self._key:
            try:
                exe = self._exe_of(pid) if pid else ""
            except Exception:                          # noqa: BLE001
                exe = ""
            with self._state_lock:
                self._key, self._title, self._pid, self._exe = key, title, pid, exe
                self._since = now
                self._jpeg = self._hash = self._frame_at = self._grabbed_at = None
            self._excluded = excluded
            self._read_at = now
            self._publish(make_event(Ev.SCREEN_CONTEXT, Source.SCREEN, self._payload_unlocked(now)))
        self._excluded = excluded
        self._read_at = now

        if excluded or self._soft_lock():
            self._drop_frame()
            return
        if self._tier < DemandTier.WATCH or not hwnd:
            return
        if now - self._since < DWELL_S:
            return
        if self._grabbed_at is not None and now - self._grabbed_at < REGRAB_S:
            return
        self._capture(key, now)

    def _capture(self, key: tuple, now: float) -> None:
        img = self._grab(key[0])
        self.captures += 1
        with self._state_lock:
            self._grabbed_at = now
        if img is None:
            return
        # The window may have changed (or gone private / locked) while we grabbed.
        if self._foreground() != key or self._soft_lock():
            return
        digest = dhash64(img)
        with self._state_lock:
            if digest == self._hash and self._jpeg is not None:
                self._frame_at = now         # same pixels: refresh age, no re-encode
                return
        rgb = img.convert("RGB") if img.mode != "RGB" else img.copy()
        rgb.thumbnail((MAX_LONG_SIDE, MAX_LONG_SIDE))
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=JPEG_QUALITY)
        self.encodes += 1
        with self._state_lock:
            self._jpeg, self._hash, self._frame_at = buf.getvalue(), digest, now

    # reading ---------------------------------------------------------------
    def _payload_unlocked(self, now: float) -> ScreenContextPayload:
        with self._state_lock:
            return self._payload(now)

    def _payload(self, now: float) -> ScreenContextPayload:
        excluded = self._excluded
        return ScreenContextPayload(
            # A private window gives away nothing: the exe name ("bitwarden.exe") and
            # the pid say as much as the title did.
            title=REDACTED_TITLE if excluded else self._title,
            exe="" if excluded else self._exe, pid=0 if excluded else self._pid,
            dwell_s=max(0.0, now - self._since),
            frame_age_s=None if (excluded or self._jpeg is None or self._frame_at is None)
            else max(0.0, now - self._frame_at),
            frame_hash=None if (excluded or self._jpeg is None) else self._hash,
            excluded=excluded)

    def get_context(self) -> Optional[ScreenSnapshot]:
        """Payload + JPEG bytes (or None) + ages. None before the first window reading."""
        with self._state_lock:
            if self._read_at is None or self._key is None:
                return None
            now = self._clock()
            payload = self._payload(now)
            jpeg = None if payload.excluded else self._jpeg
            return ScreenSnapshot(payload=payload, jpeg=jpeg, frame_age_s=payload.frame_age_s,
                                  read_age_s=max(0.0, now - self._read_at))


# ── module-level accessor: safe with no daemon running ────────────────────────
_daemon: Optional[ScreenContextDaemon] = None
_daemon_lock = threading.Lock()


def set_daemon(d: Optional[ScreenContextDaemon]) -> None:
    global _daemon
    with _daemon_lock:
        _daemon = d


def clear_daemon(d: Optional[ScreenContextDaemon] = None) -> None:
    global _daemon
    with _daemon_lock:
        if d is None or _daemon is d:
            _daemon = None


def get_daemon() -> Optional[ScreenContextDaemon]:
    return _daemon


def current_context(probe: bool = False) -> Optional[ScreenSnapshot]:
    """Latest snapshot, or None when no daemon runs. `probe=True` additionally does a
    one-shot, frame-less foreground read (used by the screen reader so it can honour
    the privacy list even when the daemon is not wired in)."""
    d = _daemon
    if d is not None:
        try:
            return d.get_context()
        except Exception:                              # noqa: BLE001
            return None
    if not probe:
        return None
    try:
        s = get_settings()
        if not s.jarvis_screen_context:
            return None
        hwnd, title, pid = _win32_foreground()
        try:
            exe = _psutil_name(pid) if pid else ""
        except Exception:                              # noqa: BLE001
            exe = ""
        excluded = any(t in title.lower() for t in parse_excludes(s.jarvis_screen_exclude))
        return ScreenSnapshot(
            payload=ScreenContextPayload(title=REDACTED_TITLE if excluded else title,
                                         exe="" if excluded else exe,
                                         pid=0 if excluded else pid, excluded=excluded),
            jpeg=None, frame_age_s=None, read_age_s=0.0)
    except Exception:                                  # noqa: BLE001
        return None


def prompt_line() -> str:
    """The single ACTIVE WINDOW line for `brain.build_dynamic_prompt`. Absence is
    stated as absence; a private window is stated as private and not visible."""
    snap = current_context()
    if snap is None or snap.read_age_s >= FRESH_PROMPT_S:
        return ("ACTIVE WINDOW: unknown -- there is no fresh window reading, so do not "
                "guess which window is in focus.")
    p = snap.payload
    if p.excluded:
        return ("ACTIVE WINDOW: a private window is in focus. It is private and not "
                "visible to you; say plainly that you cannot see it.")
    title = " ".join((p.title or "").split())[:120] or "untitled"
    exe = " ".join((p.exe or "").split())[:60] or "unknown exe"
    return f"ACTIVE WINDOW: {title} ({exe}), in focus {int(p.dwell_s)}s"
