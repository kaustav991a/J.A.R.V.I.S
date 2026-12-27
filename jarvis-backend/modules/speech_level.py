"""speech_level.py - how loud he is, in eight bands, for the HUD's ring.

`measure` turns a piece of his own speech into {rms, peak, bands}. `SpeechMeter` sends
that out as `speech.level` while he speaks, and one frame of zeros the moment he stops.

The playback thread also feeds the echo canceller, so it only hands over a copy and goes
on. The arithmetic and the publishing happen on the meter's own thread, which can be late
or fail without a sound being lost. The slot between them holds one piece: a new one
replaces one that was not measured yet.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

import numpy as np

from modules.contracts import SPEECH_BANDS
from modules.jlog import get_logger

_log = get_logger("SPEAKER")

RATE = 16000
#: What one frame looks at. 50 ms is 20 Hz per bin, enough to tell 80 Hz from 140 Hz.
WINDOW = 800
#: 22 frames a second.
EVERY_S = 0.045
LOW_HZ, HIGH_HZ = 80, 8000
#: The first bin of each band, and the end of the last: 80, 140, 260, 440, 800, 1420,
#: 2520, 4500 and 8000 Hz.
_EDGES = np.round(np.geomspace(LOW_HZ, HIGH_HZ, SPEECH_BANDS + 1) * WINDOW / RATE).astype(int)


def silent() -> dict:
    return {"rms": 0.0, "peak": 0.0, "bands": [0.0] * SPEECH_BANDS}


def measure(samples: Any) -> dict:
    """int16 mono @16 kHz -> {rms, peak, bands}, each 0..1 and never NaN.

    A band is the RMS of what lies in it, times the root of the number of bands: sound
    that is spread evenly gives every band the value of `rms`. So the ring is as bright
    with bands as it was without them, and only its shape is new.
    """
    x = np.asarray(samples if samples is not None else (), dtype=np.float32).reshape(-1)[-WINDOW:]
    if x.size == 0:
        return silent()
    x = np.nan_to_num(x / 32768.0, nan=0.0, posinf=0.0, neginf=0.0)
    out = silent()
    out["rms"] = min(1.0, float(np.sqrt(np.mean(x * x))))
    out["peak"] = min(1.0, float(np.max(np.abs(x))))
    if x.size < 64 or out["peak"] == 0.0:      # too short to have a pitch, or nothing there
        return out
    w = np.hanning(x.size).astype(np.float32)
    power = np.abs(np.fft.rfft((x - x.mean()) * w, WINDOW)) ** 2
    share = 2.0 * SPEECH_BANDS / (WINDOW * float(np.sum(w * w)))
    out["bands"] = [min(1.0, float(np.sqrt(share * power[a:b].sum())))
                    for a, b in zip(_EDGES[:-1], _EDGES[1:])]
    return out


class SpeechMeter:
    """`publish(utterance_id, levels, closing)` is called with one frame at a time."""

    def __init__(self, publish: Callable[[str, dict, bool], None], *, every_s: float = EVERY_S) -> None:
        self._publish = publish
        self._every_s = every_s
        self._lock = threading.Lock()          # whose turn it is, and what has been sent
        self._uid: Optional[str] = None
        self._due_t = 0.0
        self._piece: Optional[tuple] = None    # (utterance id, samples), the newest only
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def open(self, uid: str) -> None:
        """He starts an utterance."""
        with self._lock:
            self._uid, self._due_t, self._piece = uid, 0.0, None
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="speech-level", daemon=True)
            self._thread.start()

    def due(self, now: Optional[float] = None) -> bool:
        """Playback thread: is it time for the next frame? A late poll is made up for, so
        the pace holds on a machine whose sleeps are too long, but never in a burst."""
        now = time.monotonic() if now is None else now
        if now < self._due_t:
            return False
        self._due_t = max(self._due_t + self._every_s, now + self._every_s / 2)
        return True

    def offer(self, uid: str, samples: Any) -> None:
        """Playback thread: a copy of what is sounding. Never waits, never raises."""
        try:
            self._piece = (uid, np.array(samples, dtype=np.int16))
            self._wake.set()
        except Exception:  # noqa: BLE001 -- a picture is not worth a stutter
            pass

    def close(self, uid: Optional[str] = None) -> None:
        """He stopped, or was stopped: one frame of zeros, and nothing after it. `uid`
        closes that utterance only, None whichever it is."""
        with self._lock:
            if self._uid is None or (uid is not None and uid != self._uid):
                return
            uid, self._uid, self._piece = self._uid, None, None
            self._send(uid, silent(), True)

    def _send(self, uid: str, levels: dict, closing: bool) -> None:
        try:
            self._publish(uid, levels, closing)
        except Exception as exc:  # noqa: BLE001
            _log.warn("speech level not sent", error=f"{type(exc).__name__}: {exc}")

    def _run(self) -> None:
        while True:
            self._wake.wait()
            self._wake.clear()
            piece, self._piece = self._piece, None
            if piece is None:
                continue
            try:
                levels = measure(piece[1])
            except Exception as exc:  # noqa: BLE001
                _log.warn("speech level not measured", error=f"{type(exc).__name__}: {exc}")
                continue
            with self._lock:                   # close() may have run since: then it is over
                if piece[0] == self._uid:
                    self._send(piece[0], levels, False)
