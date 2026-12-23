"""audio_hub.py -- the single owner of the microphone (blueprint 2.1 rule 2, 3.4, WP-2.1).

16 kHz mono int16, 20 ms frames (320 samples). The PortAudio callback does the
minimum (copy into the ring, compute one RMS, push to taps); a supervisor thread
owns reconnect-with-backoff, the 20 Hz VOICE_LEVEL publish and SYS_ALERT.
Importing this module never opens a device: the stream factory is injectable and
sounddevice is imported only inside the default factory.
"""
from __future__ import annotations

import modules.utf8_stdout  # noqa: F401

import queue
import threading
import time
from typing import Any, Callable, Optional

import numpy as np

from modules.config import get_settings
from modules.jlog import get_logger

SAMPLE_RATE = 16000
FRAME_SAMPLES = 320                    # 20 ms
RING_SECONDS = 30
LEVEL_HZ = 20
N_BANDS = 8
_log = get_logger("AUDIO")

# factory(callback, device) -> stream with .start() .stop() .close()
StreamFactory = Callable[[Callable[..., None], Optional[Any]], Any]


def _default_factory(callback: Callable[..., None], device: Optional[Any]) -> Any:
    import sounddevice as sd           # lazy: importing the hub must not touch PortAudio
    return sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                          blocksize=FRAME_SAMPLES, device=device, callback=callback)


def _default_publish(evt: Any) -> None:
    from modules.event_bus import get_bus
    get_bus().publish_threadsafe(evt)


class AudioHub:
    def __init__(self, stream_factory: Optional[StreamFactory] = None, *,
                 publish: Optional[Callable[[Any], None]] = None,
                 device: Optional[Any] = None,
                 backoff_initial_s: float = 1.0, backoff_max_s: float = 30.0,
                 stale_after_s: float = 1.5, publish_levels: bool = True,
                 is_speaking: Optional[Callable[[], bool]] = None,
                 speech_hold_s: float = 0.5,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._factory = stream_factory or _default_factory
        # WP-4.8 run 214046: the floor tracked every frame up to 3x itself, so
        # his own voice through the speaker ("Yes, sir?" ramping up) dragged it
        # up, the next capture's onset threshold went with it, and the owner's
        # command fell under it: a silent TIMEOUT. While he speaks (and for
        # `speech_hold_s` after, the room's tail) the floor is frozen.
        self._is_speaking = is_speaking
        self._speech_hold_s = float(speech_hold_s)
        self._clock = clock
        self._floor_frozen_until = 0.0
        self._publish = publish or _default_publish
        self._device_override = device
        self._backoff_initial = backoff_initial_s
        self._backoff_max = backoff_max_s
        self._stale_after = stale_after_s
        self._publish_levels = publish_levels

        self._ring = np.zeros(RING_SECONDS * SAMPLE_RATE, dtype=np.int16)
        self._ring_pos = 0             # next write index
        self._ring_filled = 0
        self._ring_lock = threading.Lock()
        self._taps: dict[str, queue.Queue] = {}
        self._taps_lock = threading.Lock()
        self._floor = 0.0
        self._floor_init = False
        self._last_frame_t = 0.0
        self._frames = 0
        self._lost = threading.Event()
        self._last_error = ""
        self._pending = np.zeros(0, dtype=np.int16)   # remainder if a backend delivers odd block sizes

        self._state = "stopped"        # stopped | running | lost
        self._stream: Any = None
        self._ctl = threading.RLock()
        self._wake = threading.Event()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._restores = 0

    # ── callback (PortAudio thread) ─────────────────────────────────────────
    def _callback(self, indata: Any, frames: int, time_info: Any = None, status: Any = None) -> None:
        try:
            if status:
                # An input overflow is routine under CPU load (a few dropped
                # samples), not a lost device. Reopening the stream for it would
                # cut the mic far more than the overflow did, so count it and keep
                # going. A real unplug still trips the stale-frame watchdog or a
                # stream error.
                text = str(status)
                overflow_only = bool(getattr(status, "input_overflow", False)) or text.strip() == "input overflow"
                if overflow_only:
                    self._overflows = getattr(self, "_overflows", 0) + 1
                else:
                    self._last_error = f"stream status: {status}"
                    self._lost.set()
                    self._wake.set()
            block = np.asarray(indata, dtype=np.int16).reshape(-1)
            if self._pending.size:
                block = np.concatenate((self._pending, block))
                self._pending = self._pending[:0]
            n = block.size // FRAME_SAMPLES
            for i in range(n):
                self._ingest(block[i * FRAME_SAMPLES:(i + 1) * FRAME_SAMPLES])
            if block.size % FRAME_SAMPLES:
                self._pending = block[n * FRAME_SAMPLES:].copy()
        except Exception as exc:       # noqa: BLE001 -- never raise into PortAudio
            self._last_error = f"callback: {exc}"

    def _ingest(self, frame: np.ndarray) -> None:
        frame = frame.copy()           # own the data; the backend reuses its buffer
        size = self._ring.size
        with self._ring_lock:
            p = self._ring_pos
            end = p + FRAME_SAMPLES
            if end <= size:
                self._ring[p:end] = frame
            else:
                k = size - p
                self._ring[p:] = frame[:k]
                self._ring[:end - size] = frame[k:]
            self._ring_pos = end % size
            self._ring_filled = min(size, self._ring_filled + FRAME_SAMPLES)
        rms = float(np.sqrt(np.mean(np.square(frame.astype(np.float32))))) / 32768.0
        if not self._floor_init:
            self._floor, self._floor_init = rms, True
        elif self.floor_frozen():
            pass                                       # his own voice is not the room
        elif rms <= max(self._floor * 3.0, 1e-4):     # non-speech frame: track the floor
            self._floor += 0.05 * (rms - self._floor)
        self._last_frame_t = time.monotonic()
        self._frames += 1
        with self._taps_lock:
            taps = list(self._taps.values())
        for q in taps:
            while True:
                try:
                    q.put_nowait(frame)
                    break
                except queue.Full:
                    try:
                        q.get_nowait()         # drop oldest
                    except queue.Empty:
                        pass

    # ── public API ──────────────────────────────────────────────────────────
    def start(self) -> None:
        with self._ctl:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._lost.clear()
            self._wake.clear()
            self._open()               # failure leaves state "lost"; the supervisor retries
            self._thread = threading.Thread(target=self._supervise, name="audio-hub", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._ctl:
            self._stop_evt.set()
            self._wake.set()
            t, self._thread = self._thread, None
            self._close()
            self._state = "stopped"
        if t is not None and t is not threading.current_thread():
            t.join(3.0)

    def tap(self, name: str, maxframes: int = 500) -> "queue.Queue[np.ndarray]":
        q: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=max(1, int(maxframes)))
        with self._taps_lock:
            self._taps[name] = q       # re-tapping a name replaces its queue
        return q

    def untap(self, name: str) -> None:
        with self._taps_lock:
            self._taps.pop(name, None)

    def recent(self, seconds: float) -> np.ndarray:
        want = max(0, int(seconds * SAMPLE_RATE))
        with self._ring_lock:
            n = min(want, self._ring_filled)
            if n == 0:
                return np.zeros(0, dtype=np.int16)
            end = self._ring_pos
            start = end - n
            if start >= 0:
                return self._ring[start:end].copy()
            return np.concatenate((self._ring[start:], self._ring[:end]))

    def noise_floor(self) -> float:
        return self._floor

    def set_speaking_probe(self, fn: Optional[Callable[[], bool]]) -> None:
        """Install the "is JARVIS speaking right now" probe (None removes it)."""
        self._is_speaking = fn

    def floor_frozen(self) -> bool:
        """True while JARVIS speaks and for `speech_hold_s` after: no floor updates."""
        now = self._clock()
        probe = self._is_speaking
        if probe is not None:
            try:
                if probe():
                    self._floor_frozen_until = now + self._speech_hold_s
            except Exception:  # noqa: BLE001 -- a probe fault must not stop the floor
                pass
        return now < self._floor_frozen_until

    def health(self) -> dict[str, Any]:
        return {"state": self._state, "frames": self._frames, "noise_floor": round(self._floor, 6),
                "last_error": self._last_error, "restores": self._restores,
                "taps": sorted(self._taps)}

    @property
    def state(self) -> str:
        return self._state

    # ── stream lifecycle ────────────────────────────────────────────────────
    def _device(self) -> Optional[Any]:
        if self._device_override is not None:
            return self._device_override
        try:
            dev = get_settings().jarvis_audio_in_device
        except Exception:              # noqa: BLE001
            dev = ""
        if dev == "":
            return None
        return int(dev) if str(dev).lstrip("-").isdigit() else dev

    def _open(self) -> bool:
        try:
            stream = self._factory(self._callback, self._device())
            stream.start()
        except Exception as exc:       # noqa: BLE001 -- PortAudioError et al.
            self._last_error = f"open: {exc}"
            self._state = "lost"
            return False
        self._stream = stream
        self._lost.clear()
        self._last_frame_t = time.monotonic()
        self._state = "running"
        self._announce_device()
        return True

    def _announce_device(self) -> None:
        """Say which microphone the hub is actually bound to, once per open.

        "He cannot hear me" has two causes that look identical from the desk: the
        stop grammar missing the phrase, or the hub listening to a different
        input than the one he is speaking into. This line settles which, in the
        log, without a debugger. Real PortAudio streams only - an injected
        factory (the tests) has no device to describe.
        """
        if self._factory is not _default_factory:
            return
        try:
            import sounddevice as sd
            chosen = self._device()
            info = sd.query_devices(chosen, "input") if chosen is not None else sd.query_devices(kind="input")
            default = sd.query_devices(kind="input")
            is_default = info.get("name") == default.get("name")
            how = ("the system default input" if chosen is None
                   else f"JARVIS_AUDIO_IN_DEVICE={chosen!r}"
                        + ("" if is_default else f" - NOT the system default ({default.get('name')!r})"))
            print(f"[AUDIO HUB] microphone bound: {info.get('name')!r} ({how}).", flush=True)
        except Exception as exc:       # noqa: BLE001 -- a log line must never cost the stream
            print(f"[AUDIO HUB] microphone bound (device name unavailable: {exc}).", flush=True)

    def _close(self) -> None:
        s, self._stream = self._stream, None
        if s is None:
            return
        for op in ("stop", "close"):
            try:
                getattr(s, op)()
            except Exception:          # noqa: BLE001
                pass

    def report_error(self, exc: Any) -> None:
        """Thread-safe: a backend (or finished-callback) tells the hub the input died."""
        self._last_error = str(exc)
        self._lost.set()
        self._wake.set()

    # ── supervisor thread ───────────────────────────────────────────────────
    def _alert(self, level: str, title: str, message: str = "") -> None:
        try:
            from modules.contracts import AlertPayload, Ev, Source, make_event
            self._publish(make_event(Ev.SYS_ALERT, Source.SYSTEM,
                                     AlertPayload(level=level, title=title, message=message)))
        except Exception:              # noqa: BLE001
            pass

    def _level_event(self) -> None:
        block = self.recent(1.0 / LEVEL_HZ)
        if block.size < 64:
            return
        x = block.astype(np.float32) / 32768.0
        rms = min(1.0, float(np.sqrt(np.mean(x * x))))
        peak = min(1.0, float(np.max(np.abs(x))))
        spec = np.abs(np.fft.rfft(x * np.hanning(x.size)))
        edges = np.unique(np.geomspace(2, max(3, spec.size - 1), N_BANDS + 1).astype(int))
        bands = []
        for i in range(N_BANDS):
            lo = edges[min(i, len(edges) - 1)]
            hi = max(lo + 1, edges[min(i + 1, len(edges) - 1)])
            bands.append(min(1.0, float(np.mean(spec[lo:hi])) / max(1.0, x.size / 8)))
        from modules.contracts import Ev, LevelPayload, Source, make_event
        self._publish(make_event(Ev.VOICE_LEVEL, Source.VOICE,
                                 LevelPayload(rms=rms, peak=peak, bands=bands)))

    def _supervise(self) -> None:
        backoff = self._backoff_initial
        next_retry = 0.0
        was_lost = self._state == "lost"
        if was_lost:
            _log.warn("input lost", error=self._last_error)
            self._alert("warn", "Microphone lost", self._last_error)
        period = 1.0 / LEVEL_HZ
        while not self._stop_evt.is_set():
            self._wake.wait(period)
            self._wake.clear()
            if self._stop_evt.is_set():
                break
            try:
                with self._ctl:
                    if self._stop_evt.is_set():
                        break
                    now = time.monotonic()
                    if self._state == "running":
                        stale = (now - self._last_frame_t) > self._stale_after
                        if self._lost.is_set() or stale:
                            if stale and not self._last_error:
                                self._last_error = "no audio frames"
                            self._close()
                            self._state = "lost"
                            was_lost = True
                            backoff = self._backoff_initial
                            next_retry = now + backoff
                            _log.warn("input lost", error=self._last_error)
                            self._alert("warn", "Microphone lost", self._last_error)
                        elif self._publish_levels:
                            self._level_event()
                    elif self._state == "lost" and now >= next_retry:
                        if self._open():
                            self._restores += 1
                            self._last_error = ""
                            backoff = self._backoff_initial
                            if was_lost:
                                _log.info("input restored")
                                self._alert("info", "Microphone restored")
                                was_lost = False
                        else:
                            backoff = min(self._backoff_max, backoff * 2)
                            next_retry = now + backoff
                            was_lost = True
            except Exception as exc:   # noqa: BLE001 -- the supervisor never dies
                self._last_error = f"supervisor: {exc}"
