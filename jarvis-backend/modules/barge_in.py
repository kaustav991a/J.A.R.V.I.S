"""barge_in.py -- barge-in controller (blueprint WP-2.5).

While he speaks, the keyword spotter listens for the STOP grammar; a stop word, a
"stop" gesture or a HUD stop command silences him and hands the audio that follows
to the next `listen_to_mic` as pre-roll.

Decisions
---------
D1  SPEECH_INTERRUPTED is NOT published here. `speaker.stop_audio()` marks the
    utterance stopped and `speaker._end_utterance` publishes exactly one
    SPEECH_INTERRUPTED per utterance. We call `stop_fn` once per utterance (a second
    trigger before the next SPEECH_START is a no-op), so the count stays at one.
D2  Only a spoken stop word can be his own echo. Gesture and HUD triggers skip the
    self-echo guard.
D3  Self-echo guard: a stop phrase that appears in a recent sentence is ignored while
    the clock is within +/-ECHO_WINDOW_S of that sentence's playback window.
D4  While he is speaking, a SPOKEN stop must name him: "jarvis stop", "jarvis cancel",
    "jarvis enough", "jarvis quiet", or "hey jarvis". A bare "stop" / "enough" is
    ignored. This used to depend on whether an AEC reference was configured, and
    `jarvis_aec` being on was taken as proof that echo was being cancelled. On the
    desk (2026-11-15) it was not: he plays through a Bluetooth speaker into an open
    headset microphone, and the spotter matched "stop" 9.6 s into a briefing and
    "enough" inside "Yes, sir?" — both out of his own voice. A small grammar forces
    every sound onto one of its few words, so a one-syllable match is not evidence.
    The bare words stay IN the grammar on purpose: they give the recogniser somewhere
    to put a near-miss other than "jarvis stop". The open-palm gesture and the HUD
    stop are unaffected and instant.
"""
from __future__ import annotations

import re
import time
from collections import deque
from typing import Any, Awaitable, Callable, Optional

from modules.config import get_settings
from modules.contracts import Ev, VoiceState
from modules.jlog import get_logger

_log = get_logger("BARGE")

ECHO_WINDOW_S = 1.5
PREROLL_MAX_S = 8.0
_REASONS = {"voice", "gesture", "hud"}


def _norm(text: str) -> str:
    return " " + re.sub(r"\W+", " ", (text or "").lower()).strip() + " "


def _is_addressed(words: list) -> bool:
    """True for a stop phrase that names him: "jarvis <word>" or "hey jarvis"."""
    return len(words) >= 2 and (words[0] == "jarvis" or words[:2] == ["hey", "jarvis"])


class BargeIn:
    def __init__(self, bus: Any, *, stop_fn: Callable[[str], None], spotter: Any = None,
                 interrupt_flag: Any = None,
                 set_state: Optional[Callable[..., Awaitable[None]]] = None,
                 hub: Any = None, clock: Callable[[], float] = time.monotonic,
                 has_reference: Optional[Callable[[], bool]] = None,
                 register_preroll: Optional[Callable[[Any], None]] = None,
                 enabled: Optional[bool] = None) -> None:
        self._bus = bus
        self._stop_fn = stop_fn
        self._spotter = spotter
        self._flag = interrupt_flag
        self._set_state = set_state
        self._hub = hub
        self._clock = clock
        self._has_ref = has_reference if has_reference is not None else self._settings_aec
        self._register_preroll = register_preroll
        self._enabled = get_settings().jarvis_barge_in if enabled is None else bool(enabled)
        self._unsubs: list[Callable[[], None]] = []
        self._active = False
        self._utt: Optional[str] = None
        self._interrupted = False
        self._sentences: deque[list] = deque(maxlen=4)      # [norm_text, t_start, t_end|None]
        self._trigger_t = 0.0
        self.triggers = 0
        self.ignored = 0

    @staticmethod
    def _settings_aec() -> bool:
        return bool(get_settings().jarvis_aec)

    # ── lifecycle ───────────────────────────────────────────────────────────
    def start(self) -> bool:
        """Subscribe on the loop thread. Returns False (and subscribes nothing) when disabled."""
        if not self._enabled or self._unsubs:
            return bool(self._unsubs)
        for ev, fn, name in ((Ev.SPEECH_START, self._on_start, "barge.start"),
                             (Ev.SPEECH_SENTENCE, self._on_sentence, "barge.sentence"),
                             (Ev.SPEECH_END, self._on_end, "barge.end"),
                             (Ev.SPEECH_INTERRUPTED, self._on_end, "barge.interrupted"),
                             (Ev.VOICE_WAKE, self._on_wake, "barge.wake"),
                             (Ev.GESTURE_INTENT, self._on_gesture, "barge.gesture"),
                             (Ev.HUD_COMMAND, self._on_hud, "barge.hud")):
            self._unsubs.append(self._bus.subscribe(ev, fn, name=name))
        return True

    def stop(self) -> None:
        unsubs, self._unsubs = self._unsubs, []
        for u in unsubs:
            u()

    # ── speech lifecycle ────────────────────────────────────────────────────
    def _mode(self, mode: str) -> None:
        if self._spotter is None:
            return
        try:
            self._spotter.set_mode(mode)
        except Exception as exc:  # noqa: BLE001
            _log.warn("spotter mode switch failed", mode=mode, error=str(exc))

    def _on_start(self, evt: Any) -> None:
        self._active = True
        self._interrupted = False
        self._utt = (evt.payload or {}).get("utterance_id")
        self._sentences.clear()
        self._mode("stop")

    def _on_sentence(self, evt: Any) -> None:
        now = self._clock()
        if self._sentences and self._sentences[-1][2] is None:
            self._sentences[-1][2] = now
        self._sentences.append([_norm((evt.payload or {}).get("text", "")), now, None])

    def _on_end(self, evt: Any) -> None:
        now = self._clock()
        if self._sentences and self._sentences[-1][2] is None:
            self._sentences[-1][2] = now
        self._active = False
        self._mode("wake")

    # ── triggers ────────────────────────────────────────────────────────────
    async def _on_wake(self, evt: Any) -> None:
        p = evt.payload or {}
        if p.get("mode") != "stop":
            return
        if not self._accept_voice(str(p.get("phrase", ""))):
            return
        await self.trigger("voice")

    async def _on_gesture(self, evt: Any) -> None:
        if (evt.payload or {}).get("intent") == "stop":
            await self.trigger("gesture")

    async def _on_hud(self, evt: Any) -> None:
        if (evt.payload or {}).get("cmd") == "stop":
            await self.trigger("hud")

    def _accept_voice(self, phrase: str) -> bool:
        if not self._active:
            return True                      # trigger() will no-op it
        words = _norm(phrase).split()
        if not _is_addressed(words):
            # D4: a bare stop word never interrupts him, AEC reference or not.
            self.ignored += 1
            _log.info("bare stop word ignored while he is speaking; say 'jarvis stop'",
                      phrase=phrase)
            return False
        needle = " " + " ".join(words) + " "
        now = self._clock()
        for text, t0, t1 in self._sentences:
            end = now if t1 is None else t1
            if t0 - ECHO_WINDOW_S <= now <= end + ECHO_WINDOW_S and needle in text:
                self.ignored += 1
                _log.info("stop word ignored: his own sentence", phrase=phrase)
                return False
        return True

    async def trigger(self, reason: str) -> bool:
        """Silence him. No-op (False) when nothing is being spoken or it already stopped."""
        if reason not in _REASONS:
            reason = "voice"
        if not self._active or self._interrupted:
            return False
        self._interrupted = True
        self._active = False
        self.triggers += 1
        self._trigger_t = self._clock()
        self._stop_fn(reason)                # publishes the one SPEECH_INTERRUPTED (D1)
        if self._flag is not None:
            self._flag.set()
        self._mode("wake")
        self._handoff_preroll()
        if self._set_state is not None:
            await self._set_state(VoiceState.INTERRUPTED, reason=f"barge-in:{reason}")
            await self._set_state(VoiceState.LISTENING, reason="barge-in")
        return True

    # ── pre-roll hand-off ───────────────────────────────────────────────────
    def _handoff_preroll(self) -> None:
        t_trig = self._trigger_t

        def provider(hub: Any):
            h = self._hub if self._hub is not None else hub
            secs = self._clock() - t_trig + 0.05
            if h is None or secs > PREROLL_MAX_S:
                return None
            return h.recent(secs)

        reg = self._register_preroll
        if reg is None:
            try:
                import recorder
                reg = recorder.set_preroll_provider
            except Exception as exc:  # noqa: BLE001
                _log.warn("pre-roll hand-off unavailable", error=str(exc))
                return
        reg(provider)
