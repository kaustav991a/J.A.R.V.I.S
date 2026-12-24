"""wake_kws.py -- vosk grammar keyword spotter on an AudioHub tap (blueprint 2.5, WP-2.2).

One thread drains a hub tap into a vosk recogniser restricted to a tiny grammar
(wake phrases or stop phrases + "[unk]"). A hit needs the phrase in a FINAL result
or a STABLE partial (same partial on 2 consecutive results) and speech energy
above noise floor + 6 dB; a refractory window debounces repeats.

Consumers: the event bus (`VOICE_WAKE {phrase, mode, kind}`, USER priority, when
a bus exists) and plain callbacks (`add_listener`) so wakeword.py works without it.
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from collections import deque
from typing import Any, Callable, Iterator, Optional

import numpy as np

from modules.config import BACKEND_DIR, get_settings
from modules.jlog import get_logger

_log = get_logger("KWS")

TAP_NAME = "kws"
REFRACTORY_S = 1.5
GATE_DB = 6.0
GATE_WINDOW_FRAMES = 25          # 0.5 s of 20 ms frames
STABLE_PARTIALS = 2
SCAN_FRAME = 320                 # scan() feeds the same 20 ms frames the microphone does
SCAN_TAIL = 8000                 # ...plus 0.5 s of silence, so the last word settles

Listener = Callable[[str, str, float], None]          # (phrase, mode, latency_ms)
RecognizerFactory = Callable[[str], Any]              # grammar_json -> recogniser


def default_model_path() -> str:
    env = os.getenv("JARVIS_VOSK_MODEL", "").strip()   # same override streaming_stt honours
    return env or os.path.join(str(BACKEND_DIR), "models", "vosk")


def _phrases_present(text: str, phrases: list[str]) -> Optional[str]:
    """Longest phrase that appears in `text` on word boundaries, else None."""
    t = f" {text.strip().lower()} "
    for p in sorted(phrases, key=len, reverse=True):
        if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", t):
            return p
    return None


class _VoskFactory:
    """Loads the model once (lazily); `available()` is False when it is missing."""

    def __init__(self, model_path: Optional[str] = None) -> None:
        self.model_path = model_path or default_model_path()
        self._model: Any = None
        self._error: Optional[str] = None
        self._tried = False

    def available(self) -> bool:
        if not self._tried:
            self._tried = True
            try:
                if not os.path.isdir(self.model_path):
                    self._error = f"vosk model not found at {self.model_path}"
                else:
                    from vosk import Model, SetLogLevel
                    SetLogLevel(-1)
                    self._model = Model(self.model_path)
            except Exception as exc:  # noqa: BLE001
                self._error = f"vosk unavailable: {exc}"
            if self._error:
                _log.warn("keyword spotter unavailable, legacy wake path stays", reason=self._error)
        return self._model is not None

    def __call__(self, grammar_json: str) -> Any:
        from vosk import KaldiRecognizer
        return KaldiRecognizer(self._model, 16000, grammar_json)


class KeywordSpotter:
    def __init__(self, hub: Any, *, recognizer_factory: Optional[RecognizerFactory] = None,
                 wake_phrases: Optional[list[str]] = None, stop_phrases: Optional[list[str]] = None,
                 publish: Optional[Callable[[Any], None]] = None,
                 clock: Callable[[], float] = time.monotonic,
                 refractory_s: float = REFRACTORY_S) -> None:
        s = get_settings()
        self._hub = hub
        self._vosk: Optional[_VoskFactory] = None
        if recognizer_factory is None:
            self._vosk = _VoskFactory()
            recognizer_factory = self._vosk
        self._factory = recognizer_factory
        self._phrases = {
            "wake": [p.lower() for p in (wake_phrases if wake_phrases is not None else s.csv("jarvis_kws_wake"))],
            "stop": [p.lower() for p in (stop_phrases if stop_phrases is not None else s.csv("jarvis_kws_stop"))],
        }
        # The admin-override phrase is deliberately never in a grammar.
        for mode in self._phrases:
            self._phrases[mode] = [p for p in self._phrases[mode] if "admin override" not in p]
        self._publish = publish if publish is not None else self._bus_publish
        self._clock = clock
        self._refractory = refractory_s
        self._mode = "wake"
        self._recs: dict[str, Any] = {}
        self._listeners: list[Listener] = []
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._tap: Optional["queue.Queue[np.ndarray]"] = None
        self._last_hit_t = -1e9
        self._last_addressed_t = -1e9
        self._last_bare_text = ""
        self._last_partial = ""
        self._partial_run = 0
        self._rms: deque[float] = deque(maxlen=GATE_WINDOW_FRAMES)
        self.hits = 0

    # ── availability / config ───────────────────────────────────────────────
    def available(self) -> bool:
        return self._vosk.available() if self._vosk is not None else True

    @property
    def mode(self) -> str:
        return self._mode

    def phrases(self, mode: str) -> list[str]:
        return list(self._phrases[mode])

    def set_mode(self, mode: str) -> None:
        if mode not in self._phrases:
            raise ValueError(f"unknown KWS mode {mode!r}")
        with self._lock:
            if mode == self._mode:
                return
            self._mode = mode
            self._reset_state()
            rec = self._recs.get(mode)
            if rec is not None and hasattr(rec, "Reset"):
                try:
                    rec.Reset()
                except Exception:  # noqa: BLE001
                    pass

    def add_listener(self, fn: Listener) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(fn)

        def remove() -> None:
            with self._lock:
                if fn in self._listeners:
                    self._listeners.remove(fn)
        return remove

    # ── lifecycle ───────────────────────────────────────────────────────────
    def start(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return True
        if not self.available():
            return False
        self._stop_evt.clear()
        self._tap = self._hub.tap(TAP_NAME)
        self._thread = threading.Thread(target=self._run, name="kws", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_evt.set()
        try:
            self._hub.untap(TAP_NAME)
        except Exception:  # noqa: BLE001
            pass
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(2.0)
        self._tap = None

    # ── internals ───────────────────────────────────────────────────────────
    def _reset_state(self) -> None:
        self._last_partial = ""
        self._partial_run = 0
        self._last_bare_text = ""

    def _recognizer(self, mode: str) -> Any:
        rec = self._recs.get(mode)
        if rec is None:
            rec = self._factory(json.dumps(self._phrases[mode] + ["[unk]"]))
            self._recs[mode] = rec
        return rec

    def _run(self) -> None:
        q = self._tap
        while not self._stop_evt.is_set() and q is not None:
            try:
                frame = q.get(timeout=0.1)
            except queue.Empty:
                continue
            batch = [frame]
            while len(batch) < 16:                  # drain a small batch, never block
                try:
                    batch.append(q.get_nowait())
                except queue.Empty:
                    break
            try:
                self.process(batch)
            except Exception as exc:  # noqa: BLE001 -- a recogniser fault must not kill the thread
                _log.warn("kws frame error", error=str(exc))

    def _floor(self) -> float:
        try:
            return float(self._hub.noise_floor())
        except Exception:  # noqa: BLE001
            return 0.0

    def process(self, frames: list[np.ndarray]) -> None:
        """Feed frames to the active recogniser; fire on a hit. Thread-callable."""
        for frame in frames:
            t0 = self._clock()
            f32 = frame.astype(np.float32)
            self._rms.append(float(np.sqrt(np.mean(f32 * f32))) / 32768.0 if frame.size else 0.0)
            mode = self._mode
            rec = self._recognizer(mode)
            final = bool(rec.AcceptWaveform(frame.tobytes()))
            if final:
                text = str(json.loads(rec.Result() or "{}").get("text", ""))
                stable = True
                self._reset_state()
            else:
                text = str(json.loads(rec.PartialResult() or "{}").get("partial", ""))
                if text and text == self._last_partial:
                    self._partial_run += 1
                else:
                    self._partial_run = 1 if text else 0
                self._last_partial = text
                stable = self._partial_run >= STABLE_PARTIALS
            if final:
                self._last_bare_text = ""                   # a new utterance starts clean
            if not text or not stable:
                continue
            # Stop mode, barge_in D5: a name word and a stop word CO-OCCURRING in
            # the rolling utterance are "jarvis <stop>", whatever the speaker put
            # between them. Checked BEFORE the longest-phrase match, which would
            # report "jarvis enough stop" as the bare word "enough".
            addressed = None
            if mode == "stop":
                from modules.barge_in import addressed_stop
                addressed = addressed_stop(text.lower().split())
            phrase = addressed or _phrases_present(text, self._phrases[mode])
            if phrase is None:
                continue
            if self._rms and max(self._rms) < max(self._floor(), 1e-5) * (10 ** (GATE_DB / 20)):
                continue                                    # not louder than the room
            now = self._clock()
            bare_stop = mode == "stop" and addressed is None and not phrase.startswith("hey ")
            if bare_stop:
                # A bare stop word interrupts nothing (D4), so it must not cost him
                # the utterance either: resetting the recogniser here is what threw
                # away the "jarvis" he had just said. Report it once per new text
                # and keep listening to the SAME utterance.
                if text == self._last_bare_text or now - self._last_hit_t < self._refractory:
                    continue
                self._last_bare_text = text
                self._last_hit_t = now
                self._fire(phrase, mode, (now - t0) * 1000.0)
                continue
            # An addressed stop is never debounced by a bare word that fired a
            # moment earlier - only by another addressed hit.
            last = self._last_addressed_t if addressed else self._last_hit_t
            if now - last < self._refractory:
                continue
            self._last_hit_t = now
            if addressed:
                self._last_addressed_t = now
            self._last_bare_text = ""
            self._reset_state()
            if hasattr(rec, "Reset"):
                try:
                    rec.Reset()
                except Exception:  # noqa: BLE001
                    pass
            self._fire(phrase, mode, (now - t0) * 1000.0)

    def scan(self, pcm: Any) -> Iterator[tuple[float, str]]:
        """Yield (seconds, word) for every stop-grammar word heard in `pcm`
        (int16 mono, 16 kHz).

        For barge_in's own-voice map (D7): his clip goes through the SAME grammar
        before the room hears it, so a sound of his that the spotter takes for a
        stop word is known in advance. `process` reports what should fire. This
        reports every word the running text shows, stable or not, because the copy
        that comes back through the room rarely settles on the same frame.

        It has a recogniser of its own, so the live one is untouched and this may
        run on another thread.
        """
        vocab = {w for p in self._phrases["stop"] for w in p.split()}
        rec = self._factory(json.dumps(self._phrases["stop"] + ["[unk]"]))
        x = np.concatenate([np.asarray(pcm, dtype=np.int16), np.zeros(SCAN_TAIL, dtype=np.int16)])
        last: list[str] = []
        for i in range(0, len(x) - SCAN_FRAME + 1, SCAN_FRAME):
            final = bool(rec.AcceptWaveform(x[i:i + SCAN_FRAME].tobytes()))
            res = json.loads((rec.Result() if final else rec.PartialResult()) or "{}")
            text = str(res.get("text" if final else "partial", "")).lower().split()
            same = 0
            while same < min(len(text), len(last)) and text[same] == last[same]:
                same += 1
            for w in text[same:]:
                if w in vocab:
                    yield (i + SCAN_FRAME) / 16000.0, w
            last = [] if final else text

    def _fire(self, phrase: str, mode: str, ms: float) -> None:
        self.hits += 1
        _log.info(f'wake phrase="{phrase}" ms={ms:.0f}', mode=mode)
        if mode == "wake":                 # WP-4.8: the next turn's wake_ms
            try:
                from modules import turn_timing
                turn_timing.note_wake(ms)
            except Exception:  # noqa: BLE001 - telemetry never blocks a wake
                pass
        with self._lock:
            listeners = list(self._listeners)
        for fn in listeners:
            try:
                fn(phrase, mode, ms)
            except Exception as exc:  # noqa: BLE001
                _log.warn("kws listener error", error=str(exc))
        try:
            from modules.contracts import Ev, Priority, Source, make_event
            self._publish(make_event(Ev.VOICE_WAKE, Source.VOICE,
                                     {"phrase": phrase, "mode": mode,
                                      "kind": "stop" if mode == "stop" else "wake"},
                                     priority=Priority.USER))
        except Exception as exc:  # noqa: BLE001
            _log.warn("kws publish failed", error=str(exc))

    @staticmethod
    def _bus_publish(evt: Any) -> None:
        from modules.event_bus import get_bus
        try:
            get_bus().publish_threadsafe(evt)
        except RuntimeError:                                # no bus (legacy run): callbacks still fired
            pass


# ── process-wide wiring (main registers the hub; wakeword asks for the spotter) ──
_HUB: Any = None
_SPOTTER: Optional[KeywordSpotter] = None
_SP_LOCK = threading.Lock()


def set_hub(hub: Any) -> None:
    """Register the AudioHub. None tears down any running spotter."""
    global _HUB, _SPOTTER
    with _SP_LOCK:
        _HUB = hub
        if _SPOTTER is not None:
            _SPOTTER.stop()
            _SPOTTER = None


def get_spotter() -> Optional[KeywordSpotter]:
    """The running shared spotter, or None (no hub, flag off, model missing)."""
    global _SPOTTER
    with _SP_LOCK:
        if _HUB is None or not get_settings().jarvis_kws:
            return None
        if _SPOTTER is None:
            _SPOTTER = KeywordSpotter(_HUB)
        if not _SPOTTER.start():
            return None
        return _SPOTTER
