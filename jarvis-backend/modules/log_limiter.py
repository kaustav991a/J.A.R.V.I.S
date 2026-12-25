"""log_limiter.py -- a few lines, then silence with a count.

For things that repeat for as long as they are broken (a dead camera is opened again
every few seconds). The first lines matter, the thousandth does not, and a line that
was held back is counted so the log never pretends it did not happen. No imports
beyond the standard library: the gesture daemon must load without cv2.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional


class LogLimiter:
    """At most `burst` lines per `window_s`. `take()` answers None while muted,
    otherwise how many lines were held back since the last one."""

    def __init__(self, burst: int = 3, window_s: float = 300.0,
                 clock: Callable[[], float] = time.monotonic):
        self.burst, self.window_s, self._clock = burst, window_s, clock
        self._lock = threading.Lock()
        self._times: list[float] = []
        self._held_back = 0

    def take(self) -> Optional[int]:
        with self._lock:
            now = self._clock()
            self._times = [t for t in self._times if now - t < self.window_s]
            if len(self._times) >= self.burst:
                self._held_back += 1
                return None
            self._times.append(now)
            held, self._held_back = self._held_back, 0
            return held
