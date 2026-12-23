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
D5  "Names him" means token CO-OCCURRENCE, not the contiguous phrase "jarvis stop".
    D4 as first written demanded the exact phrase, and on the desk the same night
    (2026-11-15 03:16-03:54) that cost him his interrupt: the log holds 167 bare
    stop-word hits, most of them out of the Bluetooth speaker, against 3 clean
    "jarvis stop"/"jarvis cancel" and 5 "hey jarvis". Between
    his "jarvis" and his "stop" the speaker put a syllable, the grammar turned it
    into "enough", and the longest-phrase match reported the bare word. So: a name
    word ("jarvis", "hey") and a stop word within MAX_BLEED_WORDS of each other, in
    either order, anywhere in the tail of the rolling partial, is a stop. The same
    pairing is made ACROSS results inside ROLLING_WINDOW_S, because the recogniser
    may finalise between the two words. A bare stop word alone is still ignored,
    and D3 still applies: a pairing his own sentence contains is his own echo.
D6  A barge-in sets LISTENING only inside a voice turn (`TURN_STATES`). On a
    proactive line spoken from STANDBY nobody is waiting to capture, so the
    state goes back to what it was. See `TURN_STATES`.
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


#: D5 vocabulary. A name word and a stop word that CO-OCCUR are a stop.
NAME_WORDS = frozenset({"jarvis", "hey"})
STOP_WORDS = frozenset({"stop", "cancel", "enough", "quiet", "shut", "silence"})
#: speaker syllables allowed between the two ("jarvis <bleed> <bleed> stop")
MAX_BLEED_WORDS = 2
#: only the tail of a rolling partial counts: a "jarvis" from ten words ago and a
#: "stop" now are two separate noises, not one sentence
ROLLING_TOKENS = 8
#: a name and a stop word split across two recogniser results still pair up
ROLLING_WINDOW_S = 2.5
#: a bare "hey jarvis" this soon after he starts speaking is the wake phrase's tail
WAKE_TAIL_S = 1.2

#: D6 -- voice states that mean a voice TURN is running. After a barge-in in
#: one of these the session's loop is about to capture, so LISTENING is true.
#: Anything else (STANDBY, OFFLINE, AUTH...) means he interrupted a proactive
#: line nobody is waiting to answer: the state goes back to what it was.
#: WP-4.8 run 214046: "jarvis stop" on the proactive "stepped away" line
#: (D:531-534) left the state on LISTENING with no capture behind it, and the
#: orchestrator showed every later proactive line HUD-only, the return
#: greeting included.
TURN_STATES = frozenset({VoiceState.LISTENING, VoiceState.THINKING,
                         VoiceState.EXECUTING, VoiceState.SPEAKING})


def addressed_stop(words: "list[str]", *, name_first: bool = False) -> Optional[str]:
    """The stop this utterance amounts to, as "jarvis <stop word>", or None.

    Token co-occurrence, not a contiguous phrase (D5): a name word and a stop
    word anywhere in the last ROLLING_TOKENS words, in either order, with at most
    MAX_BLEED_WORDS words between them. "jarvis enough stop", "hey [unk] stop"
    and "stop stop jarvis" all qualify; a lone "stop" and a lone "jarvis" do not.

    `name_first` demands the order he actually speaks it in - name, then stop.
    It is used when the two words come from DIFFERENT recogniser results: live
    (2026-11-15 13:05) a bleed "silence" followed by a bleed "jarvis" paired
    into a stop and cut off the instructions for leaving a lock.
    """
    tail = [w for w in words if w][-ROLLING_TOKENS:]
    names = [i for i, w in enumerate(tail) if w in NAME_WORDS]
    stops = [i for i, w in enumerate(tail) if w in STOP_WORDS]
    best = None
    for i in names:
        for j in stops:
            if name_first and j < i:
                continue
            gap = abs(i - j) - 1
            if gap <= MAX_BLEED_WORDS and (best is None or gap < best[0]):
                best = (gap, tail[j])
    return f"jarvis {best[1]}" if best else None


def _is_addressed(words: list) -> bool:
    """True for a stop that names him: name + stop word co-occurring, or "hey jarvis"."""
    return addressed_stop(words) is not None or words[:2] == ["hey", "jarvis"]


class BargeIn:
    def __init__(self, bus: Any, *, stop_fn: Callable[[str], None], spotter: Any = None,
                 interrupt_flag: Any = None,
                 set_state: Optional[Callable[..., Awaitable[None]]] = None,
                 hub: Any = None, clock: Callable[[], float] = time.monotonic,
                 has_reference: Optional[Callable[[], bool]] = None,
                 register_preroll: Optional[Callable[[Any], None]] = None,
                 enabled: Optional[bool] = None,
                 voice_state: Optional[Callable[[], Any]] = None) -> None:
        self._bus = bus
        #: D6: the orchestrator's current state. None keeps the old behaviour
        #: (always LISTENING after a barge-in).
        self._voice_state = voice_state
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
        self._heard: deque[tuple] = deque(maxlen=12)        # (t, [words]) unaddressed hits, D5
        self._start_t = -1e9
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
        self._start_t = self._clock()
        self._sentences.clear()
        self._heard.clear()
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
        now = self._clock()
        if now - self._start_t < WAKE_TAIL_S:
            # The words that summoned him are still in the recogniser when he
            # begins to answer, so in this first moment a NAME word proves
            # nothing: it is the summons. Desk 2026-11-15: "hey jarvis" cut his
            # "Yes, sir?" off after 3 characters (03:42, 12:5x), and at 13:0x the
            # same tail paired with a speaker-bleed "enough"/"stop" into a full
            # "jarvis stop" after 7. Nothing spoken is a stop until the tail has
            # passed, and nothing heard in it is kept for pairing. The gesture and
            # the HUD stop are not voice and are unaffected.
            self.ignored += 1
            _log.info("stop ignored: inside the wake-phrase tail", phrase=phrase)
            return False
        if not _is_addressed(words):
            # D5: pair it with what was heard in the last ROLLING_WINDOW_S. His
            # "jarvis" and his "stop" may arrive as two results.
            while self._heard and now - self._heard[0][0] > ROLLING_WINDOW_S:
                self._heard.popleft()
            rolling = [w for _t, ws in self._heard for w in ws] + words
            self._heard.append((now, words))
            paired = addressed_stop(rolling, name_first=True)
            if paired is None:
                # D4: a bare stop word never interrupts him, AEC reference or not.
                self.ignored += 1
                _log.info("bare stop word ignored while he is speaking; say 'jarvis stop'",
                          phrase=phrase)
                return False
            _log.info("stop paired across results", phrase=phrase, heard=" ".join(rolling))
            words = paired.split()
        # D3, on tokens: a pairing his own sentence contains is his own echo.
        heard = set(words)
        names, stops = heard & NAME_WORDS, heard & STOP_WORDS
        for text, t0, t1 in self._sentences:
            end = now if t1 is None else t1
            if not (t0 - ECHO_WINDOW_S <= now <= end + ECHO_WINDOW_S):
                continue
            his = set(text.split())
            # a name word AND a stop word of his own ("hey jarvis" has no stop word:
            # then both of its words)
            if (names & his and stops & his) if stops else heard <= his:
                self.ignored += 1
                _log.info("stop word ignored: his own sentence", phrase=phrase)
                return False
        self._heard.clear()
        return True

    async def trigger(self, reason: str) -> bool:
        """Silence him. No-op (False) when nothing is being spoken or it already stopped."""
        if reason not in _REASONS:
            reason = "voice"
        if not self._active or self._interrupted:
            return False
        resume = self._resume_state()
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
            if resume == VoiceState.LISTENING:
                await self._set_state(VoiceState.LISTENING, reason="barge-in")
            else:
                _log.info("barge-in outside a voice turn; state restored",
                          state=resume.value, reason=reason)
                await self._set_state(resume, reason="barge-in:no-turn")
        return True

    def _resume_state(self) -> VoiceState:
        """D6: LISTENING inside a voice turn; otherwise the state he was in."""
        if self._voice_state is None:
            return VoiceState.LISTENING
        try:
            cur = VoiceState(self._voice_state())
        except Exception:  # noqa: BLE001 -- an unreadable state keeps the old answer
            return VoiceState.LISTENING
        if cur in TURN_STATES:
            return VoiceState.LISTENING
        if cur == VoiceState.INTERRUPTED:
            return VoiceState.STANDBY
        return cur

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
