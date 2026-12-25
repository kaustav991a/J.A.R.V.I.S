"""left_over.py -- how much of what the microphone just heard was NOT him.

The stop spotter hears him through the open microphone and now and then takes a
piece of his own sentence for "jarvis stop" (WP-4.8 run 011449, cut off after 21
characters with nobody speaking). The words alone cannot settle that. The sound can:
what he plays is known sample by sample, so the part of the microphone signal that is
a filtered copy of it can be taken out, and somebody else's voice stays behind.

`left_over_db` finds his delay, fits the best echo path (least squares, TAPS long)
over the last WINDOW_S and answers how much energy is left in the last JUDGE_S,
relative to what was there: about -30 to -11 dB when he was alone, about -5 to 0 dB
when somebody spoke over him (offline: real recogniser, simulated rooms).

It answers None when it cannot judge: no recording, no reference, silence, no scipy.
The caller must then behave as if this check did not exist. A microphone that changes
the sound on its way (noise suppression, automatic gain) leaves more behind and makes
the answer HIGHER, so what it cannot remove also counts as "somebody spoke".
"""
from __future__ import annotations

from typing import Any, Optional

import numpy as np

RATE = 16000                 # microphone and clips alike
#: the echo path is fitted over this much of the recording ...
WINDOW_S = 2.0
#: ... and what is left is measured over the end of it, where the hit was heard
JUDGE_S = 1.0
#: his sound reaches the recording at most this much after it was sent off (output
#: buffer, Bluetooth, room, microphone buffer)
MAX_DELAY_S = 0.8
#: length of the fitted echo path
TAPS_S = 0.16
_LEAD_S = 0.006              # the fit starts a little before the delay it found


def _half(x: np.ndarray) -> np.ndarray:
    """16 kHz to 8 kHz: speech is judged as well there, four times faster."""
    k = np.array([-0.0317, 0.0, 0.2817, 0.5, 0.2817, 0.0, -0.0317])
    return np.convolve(x, k, "same")[::2]


def left_over_db(mic: Any, ref: Any) -> Optional[float]:
    """`mic`: the recording up to now. `ref`: what he played up to the same moment,
    MAX_DELAY_S longer at the front. Both int16 at RATE. dB, or None (cannot judge)."""
    try:
        from scipy.linalg import solve_toeplitz
        m = _half(np.asarray(mic, dtype=np.float64)[-int(WINDOW_S * RATE):])
        r = _half(np.asarray(ref, dtype=np.float64))
        fs, n = RATE // 2, len(m)
        late = len(r) - n                     # how far back the reference reaches
        if n < fs * JUDGE_S or late < 0 or not m.any() or not r.any():
            return None
        size = 1 << int(np.ceil(np.log2(n + len(r))))
        fm, fr = np.fft.rfft(m, size), np.fft.rfft(r, size)
        match = np.fft.irfft(fr * np.conj(fm), size)[:late + 1]    # index = start in r
        delay = late - int(np.abs(match).argmax())
        delay = max(0, delay - int(_LEAD_S * fs))
        a = r[late - delay:late - delay + n]
        fa = np.fft.rfft(a, size)
        taps = int(TAPS_S * fs)
        own = np.fft.irfft(fa * np.conj(fa), size)[:taps]
        if own[0] <= 0:
            return None
        cross = np.fft.irfft(fm * np.conj(fa), size)[:taps]
        own[0] = own[0] * 1.0001 + 1e-6
        path = solve_toeplitz(own, cross)
        left = m - np.fft.irfft(fa * np.fft.rfft(path, size), size)[:n]
        k = int(JUDGE_S * fs)
        db = 10 * np.log10((np.mean(left[-k:] ** 2) + 1e-9) / (np.mean(m[-k:] ** 2) + 1e-9))
        return float(db) if np.isfinite(db) else None
    except Exception:  # noqa: BLE001 -- a check that fails must never cost him his stop
        return None
