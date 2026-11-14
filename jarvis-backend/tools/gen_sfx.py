"""gen_sfx.py -- synthesise the HUD sound set into assets/sounds/*.wav.

    venv\\Scripts\\python.exe tools\\gen_sfx.py            write all eight
    venv\\Scripts\\python.exe tools\\gen_sfx.py --out DIR   somewhere else

numpy + wave only; deterministic (fixed seed), so a regenerated file is
byte-identical. 44.1 kHz, 16-bit, stereo.

The set it replaces (April 2026) was single flat tones, up to 4.4 s long, two
of them clipping at full scale. Each sound here is LAYERED: bell-like partials
with a slightly inharmonic stretch, a detuned stereo pair for width, a short
synthetic room tail, and a transient where a real control would click. They
are also SHORT -- a wake chime that takes four seconds delays the turn it
announces.

  wake        crisp two-note rising pulse (A5 -> E6) with a soft low thump
  listening   one soft blip: "go ahead"
  processing  resonant lock-in click, then a quiet two-tick acknowledge
  success     warm D-major arpeggio (D5 F#5 A5 D6), bell tail
  error       soft falling pair (E5 -> C5), rounded, never a buzzer
  cancel      short downward glide
  lock        the resonant high-tech click on its own
  boot        sub-bass swell under a rising D chord and sweep, ending in a lock-in
"""
from __future__ import annotations

import argparse
import os
import sys
import wave

import numpy as np

SR = 44100
RNG = np.random.default_rng(1977)


def t_axis(seconds: float) -> np.ndarray:
    return np.arange(int(SR * seconds)) / SR


def env(n: int, attack: float, decay: float, hold: float = 0.0) -> np.ndarray:
    """Linear attack, optional hold, exponential decay (decay = time to -60 dB)."""
    a = max(1, int(SR * attack))
    h = int(SR * hold)
    e = np.ones(n)
    e[:min(a, n)] = np.linspace(0.0, 1.0, min(a, n))
    tail = n - a - h
    if tail > 0:
        e[a + h:] = np.exp(-6.9 * np.arange(tail) / (SR * decay))
    return e


def bell(freq: float, seconds: float, *, attack=0.004, decay=0.5, bright=1.0,
         detune=0.0) -> np.ndarray:
    """A struck, glassy tone: fundamental + stretched partials, each decaying faster."""
    t = t_axis(seconds)
    f = freq * (1.0 + detune)
    out = np.zeros_like(t)
    for k, (ratio, amp) in enumerate(((1.0, 1.0), (2.003, 0.42), (3.01, 0.20),
                                      (4.2, 0.10 * bright), (5.43, 0.06 * bright))):
        out += amp * np.sin(2 * np.pi * f * ratio * t) * env(len(t), attack, decay / (1 + 0.7 * k))
    return out


def pad(freq: float, seconds: float, *, attack=0.25, decay=1.2, detune=0.0) -> np.ndarray:
    """A warm sustained voice: sine + soft octave + a little triangle body."""
    t = t_axis(seconds)
    f = freq * (1.0 + detune)
    tri = 2 / np.pi * np.arcsin(np.sin(2 * np.pi * f * t))
    wave_ = 0.75 * np.sin(2 * np.pi * f * t) + 0.18 * np.sin(4 * np.pi * f * t) + 0.12 * tri
    return wave_ * env(len(t), attack, decay)


def sweep(f0: float, f1: float, seconds: float, *, attack=0.02, decay=0.4) -> np.ndarray:
    """Exponential sine sweep."""
    t = t_axis(seconds)
    k = np.log(f1 / f0) / seconds
    phase = 2 * np.pi * f0 * (np.exp(k * t) - 1) / k
    return np.sin(phase) * env(len(t), attack, decay)


def click(freq: float = 3200.0, seconds: float = 0.09, q_decay: float = 0.05) -> np.ndarray:
    """A resonant lock-in click: a noise transient exciting a ringing band."""
    t = t_axis(seconds)
    ring = np.sin(2 * np.pi * freq * t) + 0.5 * np.sin(2 * np.pi * freq * 1.51 * t)
    ring *= env(len(t), 0.0005, q_decay)
    n = int(SR * 0.004)
    burst = np.zeros_like(t)
    burst[:n] = RNG.uniform(-1, 1, n) * np.linspace(1, 0, n)
    return 0.8 * ring + 0.5 * burst


def place(total: np.ndarray, sound: np.ndarray, at: float, gain: float = 1.0) -> None:
    i = int(SR * at)
    j = min(len(total), i + len(sound))
    if j > i:
        total[i:j] += gain * sound[: j - i]


def room(x: np.ndarray, seconds: float = 0.22, mix: float = 0.16) -> np.ndarray:
    """A short synthetic tail: convolution with decaying noise."""
    n = int(SR * seconds)
    ir = RNG.normal(0, 1, n) * np.exp(-6.9 * np.arange(n) / n)
    ir[0] = 0.0
    wet = np.convolve(x, ir)[: len(x)]
    peak = np.max(np.abs(wet)) or 1.0
    return x + mix * wet / peak * (np.max(np.abs(x)) or 1.0)


def stereo(build, seconds: float, *, width: float = 0.0018, level_db: float = -8.0,
           tail: float = 0.22, mix: float = 0.16) -> np.ndarray:
    """Render L and R with opposite detune, add the room, normalise to level_db."""
    chans = []
    for d in (-width, +width):
        mono = np.zeros(int(SR * seconds))
        build(mono, d)
        chans.append(room(mono, tail, mix))
    st = np.stack(chans, axis=1)
    fade = int(SR * 0.012)
    st[-fade:] *= np.linspace(1, 0, fade)[:, None]
    st[:16] *= np.linspace(0, 1, 16)[:, None]
    peak = np.max(np.abs(st)) or 1.0
    return st / peak * (10 ** (level_db / 20.0))


# ── the set ──────────────────────────────────────────────────────────────────
def s_wake(m, d):
    place(m, bell(880.00, 0.34, decay=0.30, detune=d), 0.000, 0.90)          # A5
    place(m, bell(1318.51, 0.44, decay=0.38, detune=d), 0.085, 1.00)         # E6
    place(m, np.sin(2 * np.pi * 110 * t_axis(0.09)) * env(int(SR * 0.09), 0.003, 0.07), 0.0, 0.55)
    place(m, sweep(2200, 6400, 0.16, decay=0.14), 0.07, 0.07)


def s_listening(m, d):
    place(m, bell(1174.66, 0.20, decay=0.16, bright=0.6, detune=d), 0.0, 1.0)  # D6
    place(m, bell(587.33, 0.18, decay=0.12, bright=0.3, detune=d), 0.0, 0.35)


def s_processing(m, d):
    place(m, click(3100, 0.09, 0.045), 0.000, 0.9)
    place(m, bell(1396.91, 0.12, decay=0.09, bright=0.5, detune=d), 0.075, 0.55)   # F6
    place(m, bell(1760.00, 0.16, decay=0.13, bright=0.5, detune=d), 0.150, 0.60)   # A6
    place(m, pad(293.66, 0.34, attack=0.03, decay=0.30, detune=d), 0.02, 0.22)     # D4 under it


def s_success(m, d):
    for i, f in enumerate((587.33, 739.99, 880.00, 1174.66)):                  # D5 F#5 A5 D6
        place(m, bell(f, 0.85 - 0.06 * i, decay=0.70, detune=d), 0.058 * i, 0.85 if i < 3 else 1.0)
    place(m, pad(146.83, 0.80, attack=0.05, decay=0.70, detune=d), 0.0, 0.30)   # D3 warmth


def s_error(m, d):
    place(m, pad(659.25, 0.26, attack=0.008, decay=0.22, detune=d), 0.00, 1.0)   # E5
    place(m, pad(523.25, 0.36, attack=0.008, decay=0.32, detune=d), 0.13, 0.95)  # C5
    place(m, pad(130.81, 0.42, attack=0.02, decay=0.36, detune=d), 0.13, 0.30)


def s_cancel(m, d):
    place(m, sweep(720 * (1 + d), 400 * (1 + d), 0.26, attack=0.006, decay=0.22), 0.0, 1.0)
    place(m, sweep(1440, 800, 0.20, attack=0.006, decay=0.14), 0.0, 0.18)


def s_lock(m, d):
    place(m, click(3400, 0.11, 0.06), 0.0, 1.0)
    place(m, bell(1975.53, 0.22, decay=0.18, bright=0.8, detune=d), 0.012, 0.35)  # B6


def s_boot(m, d):
    dur = len(m) / SR
    t = t_axis(dur)
    swell = np.clip(t / 1.35, 0, 1) ** 2 * np.exp(-np.clip(t - 1.45, 0, None) * 2.6)
    k = np.log(66 / 46) / dur                                                  # sub glides 46 -> 66 Hz
    sub = np.sin(2 * np.pi * 46 * (np.exp(k * t) - 1) / k)
    m += 0.80 * sub * swell
    for f, g in ((146.83, 0.50), (220.00, 0.42), (293.66, 0.40), (369.99, 0.30), (440.00, 0.26)):
        tt = t_axis(dur)
        voice = np.sin(2 * np.pi * f * (1 + d) * tt) + 0.2 * np.sin(4 * np.pi * f * (1 + d) * tt)
        m += g * voice * swell
    place(m, sweep(380, 3400, 1.35, attack=0.5, decay=1.6), 0.10, 0.16)        # the rising shimmer
    place(m, click(3200, 0.11, 0.06), 1.40, 0.75)                              # lock-in at the top
    for i, f in enumerate((1174.66, 1760.00)):                                 # D6, A6 answer
        place(m, bell(f, 0.9, decay=0.8, detune=d), 1.42 + 0.07 * i, 0.50)


SOUNDS = {
    # name: (builder, seconds, level dBFS, room seconds, room mix)
    "wake":       (s_wake, 0.62, -7.0, 0.20, 0.14),
    "listening":  (s_listening, 0.26, -12.0, 0.12, 0.10),
    "processing": (s_processing, 0.42, -11.0, 0.16, 0.12),
    "success":    (s_success, 1.05, -8.0, 0.30, 0.18),
    "error":      (s_error, 0.60, -9.0, 0.22, 0.14),
    "cancel":     (s_cancel, 0.36, -11.0, 0.16, 0.12),
    "lock":       (s_lock, 0.30, -10.0, 0.14, 0.12),
    "boot":       (s_boot, 2.60, -6.0, 0.40, 0.20),
}


def render(name: str) -> np.ndarray:
    build, seconds, level, tail, mix = SOUNDS[name]
    return stereo(build, seconds, level_db=level, tail=tail, mix=mix)


def write_wav(path: str, st: np.ndarray) -> None:
    pcm = np.clip(st * 32767.0, -32768, 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def main() -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=os.path.join(here, "assets", "sounds"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    global RNG
    for name in SOUNDS:
        RNG = np.random.default_rng(1977)          # per-sound, so each file is reproducible alone
        st = render(name)
        path = os.path.join(a.out, name + ".wav")
        write_wav(path, st)
        print(f"{name:11s} {len(st) / SR:5.2f} s  peak {20 * np.log10(np.max(np.abs(st))):6.1f} dBFS  "
              f"{os.path.getsize(path):7d} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
