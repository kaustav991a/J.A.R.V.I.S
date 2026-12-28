"""care_engine.py -- what the signals mean when they are read together (M3B).

`attention.py` knows what he is doing, the calendar what is next, the camera whether he is
here, the queue what was finished. Each of them used to speak for itself. The rules here
combine them. They are plain functions and one clock: no model, no network, no disk, and no
decision about whether a line may be spoken. That one is the Orchestrator's alone.
"""
from __future__ import annotations

import datetime
from typing import Any, Iterable, NamedTuple, Optional

from modules.attention import IDLE_AFTER_S

#: From here on his return is worth more than a greeting: he hears what came up meanwhile.
CATCH_UP_AFTER_S = 900.0
#: Doing one of these he does not look at a clock.
ABSORBED = frozenset({"coding", "gaming", "browser", "creative"})
#: A game or a render uses the whole processor on purpose, and most of the memory. Beyond
#: this Windows starts to close programs, and then it is news again.
HEAVY_RAM_PCT = 97.0
WORK_LIMIT_S = 2 * 3600.0
TYPING_S = 60.0          # his hands were on it within the last minute: he is working
PAUSE_S = 15.0           # ...and they have been off it for this long: he has paused


def clock(epoch: float) -> str:
    return datetime.datetime.fromtimestamp(epoch).strftime("%I:%M %p").lstrip("0")


# ── a meeting is close ────────────────────────────────────────────────────────
class HeadsUp(NamedTuple):
    say: str             # now, aloud
    later: str           # still true in five minutes: for his phone, and for when a game ends
    public: str          # with somebody else in the room


def heads_up(title: str, minutes: int, starts_at: float, seen: Any = None, address: str = "Sir") -> HeadsUp:
    name = " ".join(str(title or "").split()) or "Untitled event"
    say = f"{address}, your '{name}' starts in {minutes} minute{'' if minutes == 1 else 's'}."
    if getattr(seen, "app_category", None) in ABSORBED:
        say += " A good moment to find a stopping point."
    return HeadsUp(say, f"Your '{name}' starts at {clock(starts_at)}, {address}.",
                   f"You have an upcoming appointment shortly, {address}.")


# ── he is back ────────────────────────────────────────────────────────────────
def _listed(parts: "list[str]") -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def while_you_were_away(reminders: "Iterable[tuple[str, float]]", finished: "Iterable[Any]", now: float) -> str:
    """One sentence for everything that came up while he was out, or "". What is still ahead
    of him comes first. Two events are named; of more, only the next one, and the rest are
    counted: with a greeting in front it is never longer than phrasing.MAX_WORDS."""
    reminders = list(reminders)
    ahead = sorted((at, name) for name, at in reminders if at > now)
    past = sorted((at, name) for name, at in reminders if at <= now)
    named = ahead if len(reminders) <= 2 else ahead[:1]
    parts = [f"'{name}' starts at {clock(at)}" for at, name in named]
    more = len(ahead) - len(named)
    if more:
        parts.append(f"{more} more follow{'s' if more == 1 else ''}")
    if past and len(reminders) <= 2:
        parts += [f"'{name}' began at {clock(at)}" for at, name in past]
    elif past:
        parts.append(f"{len(past)} appointment{'' if len(past) == 1 else 's'} began")
    done = list(finished)
    title = done[0].get("title") if len(done) == 1 and isinstance(done[0], dict) else None
    if title:
        parts.append(f"'{title}' completed")
    elif done:
        parts.append(f"{len(done)} queued task{'' if len(done) == 1 else 's'} completed")
    return f"While you were away, {_listed(parts)}." if parts else ""


# ── how much of the machine he is using on purpose ────────────────────────────
def heavy_work(seen: Any) -> bool:
    """A game or an editor that renders. Also while he fetches a coffee and it goes on."""
    return bool(getattr(seen, "heavy_work", False) or getattr(seen, "gaming", False))


def ram_limit(seen: Any, normal: float) -> float:
    return max(normal, HEAVY_RAM_PCT) if heavy_work(seen) else normal


# ── how long he has been at it ────────────────────────────────────────────────
class WorkClock:
    """Time with his hands on the machine, not the time since it was switched on. Five
    minutes without a touch, or an empty chair, is the break it would suggest."""

    def __init__(self) -> None:
        self.worked_s = 0.0
        self._last: Optional[float] = None

    def look(self, now: float, idle_s: Optional[float], here: bool = True) -> None:
        passed = 0.0 if self._last is None else min(max(now - self._last, 0.0), 2 * TYPING_S)
        self._last = now
        if not here or (idle_s is not None and idle_s >= IDLE_AFTER_S):
            self.worked_s = 0.0
        elif idle_s is not None and idle_s < TYPING_S:
            self.worked_s += passed

    def break_due(self, idle_s: Optional[float]) -> bool:
        """Two hours, and he has just let go of the keyboard. Never in the middle of a word."""
        return self.worked_s >= WORK_LIMIT_S and idle_s is not None and PAUSE_S <= idle_s < IDLE_AFTER_S

    def suggested(self) -> None:
        self.worked_s = 0.0
