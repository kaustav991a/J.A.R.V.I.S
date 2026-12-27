"""followup.py - after a reply he may go on without the wake word, for a while.

The voice loop always opened the microphone again after a turn, for as long as after
"hey jarvis" (12 s), whatever had been said. So it also stayed open after "Good night,
Sir.", and run 033457 searched the web for the "you too" it heard there.

Now that second capture has a name (FOLLOWUP_LISTENING), a length of its own
(JARVIS_FOLLOWUP_WINDOW_MS, 14000 by default, 0 = always say the wake word) and four
cases in which it does not open:

    a farewell            he said good night: standby
    the desk is locked    standby, and a window that is open is closed at once
    he was cut off        the plain capture of WP-2.5 opens instead, because "jarvis stop,
                          open the terminal" goes on after the stop
    a question is open    a CONFIRM prompt keeps its own capture and its own re-asks

A cough inside the window does not start it over: the time that is left goes on, and he
does not say that he did not catch it (run 171716: he did, and opened a new window).
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from modules import fast_path
from modules.absence_lock import desk_locked

#: With less than this left there is no time to begin a sentence.
MIN_MS = 1000


def _window_ms() -> int:
    from modules.config import get_settings
    return get_settings().jarvis_followup_window_ms


class FollowUp:
    """One conversation, from the wake word to standby. The loop asks `next` how to open
    each capture."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 window_ms: Callable[[], int] = _window_ms,
                 locked: Callable[[], bool] = desk_locked) -> None:
        self._clock, self._window_ms, self._locked = clock, window_ms, locked
        self._turn_t = 0.0
        self._replied = False
        self._end: Optional[float] = None

    @property
    def waiting(self) -> bool:
        """The next capture comes after a reply, so he has to be quiet first."""
        return self._replied or self._end is not None

    def turn(self) -> None:
        """He said something that gets an answer."""
        self._turn_t, self._replied, self._end = self._clock(), True, None

    def next(self, *, cut: bool, asked: bool) -> "tuple[str, int]":
        """("listen", 0): a plain capture. ("followup", ms): a window of that length.
        ("farewell" | "locked" | "over", 0): no capture, go to standby.

        `cut`: he was stopped while he spoke. `asked`: a CONFIRM prompt is open."""
        replied, self._replied = self._replied, False
        end, self._end = self._end, None
        after = replied or end is not None
        if (after or asked) and self._locked():
            return "locked", 0
        if asked or not after:
            return "listen", 0
        if cut:
            return "listen", 0
        now = self._clock()
        if replied:
            if fast_path.said_farewell(self._turn_t):
                return "farewell", 0
            end = now + self._window_ms() / 1000.0
        left = int(round((end - now) * 1000))
        if left < MIN_MS:
            return "over", 0
        self._end = end
        return "followup", left
