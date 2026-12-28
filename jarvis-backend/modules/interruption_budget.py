"""interruption_budget.py -- how often he may speak without being asked (M3A).

Every source used to have its own idea of "not too often": three CPU alarms with three
cooldowns, two late-night nags, three morning briefings. This is the one place that knows
what has been said, and the Orchestrator asks it before every routine line.

`hush()` gives the reason a routine line may not be spoken, or None. A hushed line is not
lost: the Orchestrator shows it on the HUD. An alarm (SAFETY), his own request (USER) and a
read-back (CONFIRM) never get here.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

from modules.config import QUIET_HOURS, parse_quiet
from modules.contracts import Priority
from modules.jlog import get_logger

_log = get_logger("BUDGET")

HOUR_S = 3600.0
#: One CPU, RAM or disk alarm per kind and hour, whichever monitor saw it first.
HEALTH_COOLDOWN_S = 3600.0
#: Lines that answer something he did a moment ago, or that cannot wait for the next hour.
#: They are not counted, but quiet hours, a call or a game silence them like any other.
UNCOUNTED = frozenset({"absence", "greeting", "reminder"})
#: A reminder is what focus mode is for: he can stop watching the clock.
HEARD_IN_FOCUS = frozenset({"reminder"})
#: The first time he cuts a line off or waves it away, its subject is silent for two hours;
#: again within a day, for four, then eight. Silent, not lost: the HUD still shows it.
BACKOFF_S = 2 * HOUR_S
BACKOFF_MAX_S = 8 * HOUR_S
BACKOFF_FORGOTTEN_S = 24 * HOUR_S
#: Waving one of these away settles that one and no other. A disk that is full and a battery
#: that is empty do not wait for a better mood, and tomorrow's meeting is not today's.
NEVER_BACKED_OFF = frozenset({"intruder", "disk", "battery", "reminder"})
#: Four alarms share the kind "threshold". They are told apart by their key.
_ALARMS = {"threshold:cpu": "cpu", "threshold:ram": "ram", "threshold:disk": "disk",
           "overwatch:battery_low": "battery"}
#: Attention's booleans that silence a routine line, and the reason written in the log.
_GATES = (("in_call", "in-call"), ("in_meeting", "in-meeting"), ("gaming", "gaming"),
          ("fullscreen", "fullscreen"))


def category(kind: Optional[str], key: Optional[str] = None) -> str:
    """What a line is about (contracts.ProactiveCategory): what he waves away."""
    return _ALARMS.get(key or "") or str(kind or "proactive")


class InterruptionBudget:
    def __init__(self, *, quiet_hours: str = QUIET_HOURS, cap: int = 2, gap_s: float = 600.0,
                 late_night_max: int = 1, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], datetime.datetime] = datetime.datetime.now,
                 state_path: "Optional[str | os.PathLike]" = None) -> None:
        self._quiet = parse_quiet(quiet_hours)
        self.cap, self.gap_s, self.late_night_max = int(cap), float(gap_s), int(late_night_max)
        self._clock, self._wall = clock, wall
        self._spoken: "deque[float]" = deque()
        self._last: Optional[float] = None
        self._claims: "dict[str, float]" = {}
        self._lock = threading.Lock()
        # Which day had its briefing and which night its nudge. On disk, because he restarts
        # J.A.R.V.I.S. far more often than once a day. And which subjects he has waved away.
        # Dates, counts and the words of `category()`, nothing else.
        self._path = Path(state_path) if state_path else None
        self._days = self._load()

    @classmethod
    def from_settings(cls, cfg: Any, **kw: Any) -> "InterruptionBudget":
        return cls(quiet_hours=cfg.jarvis_quiet_hours, cap=cfg.jarvis_proactive_hourly_cap,
                   gap_s=cfg.jarvis_proactive_gap_s, late_night_max=cfg.jarvis_late_night_max, **kw)

    # -- the rule ------------------------------------------------------------
    def quiet_now(self) -> bool:
        if self._quiet is None:
            return False
        start, end = self._quiet
        now = self._wall()
        minute = now.hour * 60 + now.minute
        return start <= minute < end if start < end else (minute >= start or minute < end)

    def used(self) -> int:
        """Counted lines spoken in the last sixty minutes."""
        with self._lock:
            return self._used(self._clock())

    def _used(self, now: float) -> int:
        while self._spoken and now - self._spoken[0] >= HOUR_S:
            self._spoken.popleft()
        return len(self._spoken)

    def hush(self, priority: Priority, kind: Optional[str], seen: Any = None,
             about: Optional[str] = None) -> Optional[str]:
        """Why this line may not be spoken now, or None. `seen` is an `attention.Attention`,
        `about` its `category()` when that is not simply the kind."""
        if priority < Priority.TASK:
            return None
        if self.quiet_now():
            return "quiet-hours"
        if seen is not None:
            for flag, why in _GATES:
                if getattr(seen, flag, False):
                    return why
            if getattr(seen, "focus_mode", False) and kind not in HEARD_IN_FOCUS:
                return "focus-mode"
        if self.backed_off(about or category(kind)):
            return "backed-off"
        if kind in UNCOUNTED:
            return None
        now = self._clock()
        with self._lock:
            if self._last is not None and now - self._last < self.gap_s:
                return "nudge-gap"
            return "hourly-cap" if self._used(now) >= self.cap else None

    def spoken(self, priority: Priority, kind: Optional[str]) -> None:
        """A routine line is being said. Called once per line, by the Orchestrator."""
        if priority < Priority.TASK or kind in ("absence", "greeting"):
            return
        with self._lock:
            self._last = self._clock()                 # a reminder also keeps the next nudge back
            if kind not in UNCOUNTED:
                self._spoken.append(self._last)

    # -- "not now" -----------------------------------------------------------
    def back_off(self, about: str) -> float:
        """He cut a line on this subject off, or waved it away. -> for how long it is silent
        now, in seconds; 0 for one that is never silenced."""
        if about in NEVER_BACKED_OFF:
            return 0.0
        now = self._wall().timestamp()
        with self._lock:
            offs = self._days.setdefault("backoff", {})
            last, count = offs.get(about) or (0.0, 0)
            count = count + 1 if now - last < BACKOFF_FORGOTTEN_S else 1
            secs = min(BACKOFF_S * 2 ** (count - 1), BACKOFF_MAX_S)
            offs[about] = [now, count]
            self._save()
        return secs

    def backed_off(self, about: str) -> bool:
        last, count = (self._days.get("backoff") or {}).get(about) or (0.0, 0)
        return bool(count) and about not in NEVER_BACKED_OFF and \
            0 <= self._wall().timestamp() - last < min(BACKOFF_S * 2 ** (count - 1), BACKOFF_MAX_S)

    # -- one alarm, however many monitors ------------------------------------
    def claim(self, key: str, cooldown_s: float) -> bool:
        """The first monitor to see it reports it; for the rest of `cooldown_s` nobody does."""
        now = self._clock()
        with self._lock:
            last = self._claims.get(key)
            if last is not None and now - last < cooldown_s:
                return False
            self._claims[key] = now
            return True

    # -- once a day, once a night --------------------------------------------
    def briefing_due(self) -> bool:
        return self._days.get("briefing") != self._wall().date().isoformat()

    def briefing_given(self) -> None:
        self._days["briefing"] = self._wall().date().isoformat()
        self._save()

    def _night(self) -> str:
        """The evening a night belongs to: 01:00 on the 5th is still the night of the 4th."""
        return (self._wall() - datetime.timedelta(hours=12)).date().isoformat()

    def late_night_due(self) -> bool:
        night, count = self._days.get("late_night") or ("", 0)
        return (count if night == self._night() else 0) < self.late_night_max

    def late_night_given(self) -> None:
        night, count = self._days.get("late_night") or ("", 0)
        self._days["late_night"] = [self._night(), count + 1 if night == self._night() else 1]
        self._save()

    def _load(self) -> dict:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8")) if self._path else {}
            late = data.get("late_night")
            return {"briefing": str(data.get("briefing") or ""),
                    "late_night": [str(late[0]), int(late[1])] if late else ["", 0],
                    "backoff": {str(k): [float(v[0]), int(v[1])] for k, v in (data.get("backoff") or {}).items()}}
        except FileNotFoundError:
            return {}
        except Exception as exc:                       # noqa: BLE001 -- a bad file costs one repeat
            _log.warn("interruption state unreadable; starting empty", error=type(exc).__name__)
            return {}

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._days), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as exc:
            _log.warn("interruption state not saved", error=type(exc).__name__)
