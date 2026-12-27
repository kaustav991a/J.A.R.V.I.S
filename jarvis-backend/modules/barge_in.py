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
    "jarvis enough" or "jarvis quiet". A bare "stop" / "enough" is ignored. This
    used to depend on whether an AEC reference was configured, and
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
D7  Own-voice map (`OwnVoice`). WP-4.8 run 004205: the spotter hears him through
    the open microphone and took his own "Sir" for "silence" on 7 of 9 "Yes,
    sir?", and the briefing ended at "at your service, Sir" on a "jarvis silence"
    nobody said. D3 cannot see that. It compares the hit with the text of his
    sentence, and a misheard word is not in the text. So every clip goes through
    the same stop grammar as soon as it is decoded (`KeywordSpotter.scan`), and a
    live hit is his own echo when the clip gave its DECIDING word at that moment.
    The stop word decides, never the name: "jarvis stop" over a line where he is
    only misheard as "jarvis" still cuts him off. Name words decide only when the
    hit has no stop word ("hey jarvis" then needs both, a bare "jarvis" itself).
    The clip is scanned twice, clean and `_as_in_a_room`, because the room changes
    what the grammar makes of him. Offline, on lines from the desk logs in two
    Windows voices and three simulated rooms: 19 of 480 lines still cut themselves
    off, 75 before. The cost: of 672 real stops spoken over him, 584 cut him at the
    first try, 626 before.
D8  The wake tail (WAKE_TAIL_S) runs from his first SOUND, not from SPEECH_START.
    WP-4.8 run 170819: the speaker publishes SPEECH_START before it asks the cloud
    for the audio, and the audio takes about a second, so the guard was over when
    he became audible. "hey jarvis" cut him off three times 6 to 15 characters in,
    and a "jarvis" from before his first sound paired with a "shut up" from after
    it while nobody was at the desk. The speaker reports the sound
    (`OwnVoice.clip_started`); without that report the guard runs from
    SPEECH_START as before. Until the sound comes he is silent, so a whole "jarvis
    stop" cannot be his echo and still cancels the line. The cost: a real spoken
    stop in the first 1.2 s of his voice is ignored. Palm and HUD stops are not.
D9  Calling him is not a stop: "hey jarvis" needs a stop word like any other name.
    WP-4.8 run 222558: it came out of his own voice 1.4 s and 1.7 s after his first
    sound, past the wake tail, and cut him off. D3 and D7 could not see it, because
    neither his text nor the map of his clip had both words. From 19 to 25 December
    the spotter reported it 23 times while he spoke, and 20 of those cut him off. It
    still pairs with a stop word that follows it (D5). Offline, with a real
    recogniser and 32 mixes of his voice and a call: without the pairing, "Hey
    Jarvis ... stop" cut him 11 times instead of 24, and a plain "Hey Jarvis"
    followed by a misheard word of his own 8 times instead of 10. The cost: "Hey
    Jarvis" no longer silences him. "Jarvis, stop", the palm and the HUD do.
D10 Across two results a name pairs with "stop" and with no other word. WP-4.8 run
    011449: a false "hey jarvis" paired with a false "quiet" 2.4 s later, and with a
    false "enough" 1.9 s later, and nobody had spoken. Of the 14 paired cuts from 19
    to 26 December only two ended in "stop". Whole phrases ("jarvis quiet") are
    still heard in one result.
D11 A spoken stop must leave something behind. WP-4.8 run 011449: a false "jarvis
    stop" out of his own voice cut him off after 21 characters, and D7 did not see
    it, because the scan of that clip had no "stop" there. So his own sound is taken
    out of the last seconds of the microphone (`modules/left_over.py`), and a stop
    after which less than LEFT_OVER_DB is left is his own echo. Offline, with a real
    recogniser over simulated rooms: none of 471 hits out of his own voice passed,
    and 276 of 280 real "Jarvis, stop" did. It fails OPEN: without a recording, the
    samples of what he plays or an answer, the stop counts as before. A whole stop
    said again within SECOND_TRY_S counts whatever is left, so a room this check
    cannot handle never locks Kaustav out. Every candidate logs its `left_db`.
    Palm and HUD stops never come here (D2).
D12 In his first EARLY_S more must be left. WP-4.8 run 122215: "I notice you've
    stepped away" ended on a false "jarvis stop" 1.9 s after his first sound, and
    -5.3 dB were left. The false one of run 011449 came after 1.3 s. Kaustav's own
    stops in that room left -0.4 to -1.1 dB, his other two false ones -16. So until
    EARLY_S the limit is EARLY_LEFT_OVER_DB. The cost, offline: 197 of 264 real
    stops in those seconds pass at the first try, 260 with the limit of D11. The
    second try passes as in D11, also after a first one heard in two pieces. The
    next sentence of the same answer is not a new start (FOLLOW_ON_S). The log
    line says `early` and which limit it was.
"""
from __future__ import annotations

import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Awaitable, Callable, Iterable, Optional

import numpy as np

from modules.config import get_settings
from modules.contracts import Ev, VoiceState
from modules.jlog import get_logger
from modules.left_over import MAX_DELAY_S, RATE, WINDOW_S, left_over_db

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
#: a spoken stop this soon after his first sound is the wake phrase's tail (D8)
WAKE_TAIL_S = 1.2
#: a line that starts this soon after the last one ended is the same answer going on
#: (a search answer is one utterance per sentence), so it gets no new wake tail
FOLLOW_ON_S = 1.0
#: D7: a live hit may come this much later than the same word in the clean clip
#: (speaker, room, microphone and recogniser delay) ...
OWN_LATE_S = 0.6
#: ... or this much earlier (the two recognisers settle on different frames)
OWN_EARLY_S = 0.3
#: D7: what the stop grammar is known to make of other words of his. Used at the
#: word's estimated place in the clip, so it also covers a clip with no PCM to scan.
MISHEARD_AS = {"sir": ("silence",)}
#: the estimate runs early (pauses are not in the text), so it holds this much longer
ESTIMATE_LATE_S = 0.3
#: D10: the only word a name from an EARLIER result pairs with
PAIR_WORDS = frozenset({"stop"})
#: D11: with less than this left of the microphone once he is taken out, it was him
LEFT_OVER_DB = -8.0
#: D12: until this long after his first sound ...
EARLY_S = 2.5
#: ... this much must be left
EARLY_LEFT_OVER_DB = -3.5
#: D11: a whole stop this long after one that was ignored for it counts (not sooner:
#: one sound can be reported twice)
SECOND_TRY_S = (0.8, 4.0)

#: D6 -- voice states that mean a voice TURN is running. After a barge-in in
#: one of these the session's loop is about to capture, so LISTENING is true.
#: Anything else (STANDBY, OFFLINE, AUTH...) means he interrupted a proactive
#: line nobody is waiting to answer: the state goes back to what it was.
#: WP-4.8 run 214046: "jarvis stop" on the proactive "stepped away" line
#: (D:531-534) left the state on LISTENING with no capture behind it, and the
#: orchestrator showed every later proactive line HUD-only, the return
#: greeting included.
TURN_STATES = frozenset({VoiceState.LISTENING, VoiceState.FOLLOWUP_LISTENING, VoiceState.THINKING,
                         VoiceState.EXECUTING, VoiceState.SPEAKING})


def addressed_stop(words: "list[str]", *, name_first: bool = False,
                   stop_words: frozenset = STOP_WORDS) -> Optional[str]:
    """The stop this utterance amounts to, as "jarvis <stop word>", or None.

    Token co-occurrence, not a contiguous phrase (D5): a name word and a stop
    word anywhere in the last ROLLING_TOKENS words, in either order, with at most
    MAX_BLEED_WORDS words between them. "jarvis enough stop", "hey [unk] stop"
    and "stop stop jarvis" all qualify; a lone "stop" and a lone "jarvis" do not.

    `name_first` demands the order he actually speaks it in - name, then stop.
    It is used when the two words come from DIFFERENT recogniser results: live
    (2026-11-15 13:05) a bleed "silence" followed by a bleed "jarvis" paired
    into a stop and cut off the instructions for leaving a lock. `stop_words` is
    what counts as a stop there (PAIR_WORDS, D10).
    """
    tail = [w for w in words if w][-ROLLING_TOKENS:]
    names = [i for i, w in enumerate(tail) if w in NAME_WORDS]
    stops = [i for i, w in enumerate(tail) if w in stop_words]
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
    """True for a stop that names him: a name and a stop word, co-occurring (D5, D9)."""
    return addressed_stop(words) is not None


#: D7: clip scans run here, one at a time (the thread starts with the first scan)
_scans = ThreadPoolExecutor(max_workers=1, thread_name_prefix="own-voice")


def _as_in_a_room(pcm: Any) -> np.ndarray:
    """The clip once more as a microphone might get it: quieter, one reflection
    60 ms later, some hiss. Seeded, so the same clip always gives the same map."""
    x = np.asarray(pcm, dtype=np.float32) * 0.25
    y = x + np.random.default_rng(5).normal(0, 20, len(x)).astype(np.float32)
    y[960:] += 0.3 * x[:-960]
    return np.clip(y, -32768, 32767).astype(np.int16)


def _speech_extent(clip: Any) -> "tuple[float, float]":
    """Seconds into the clip where his speech starts and ends (a synthesised clip
    has silence around it). The whole clip when it could not be decoded."""
    if clip.pcm is not None and len(clip.pcm) >= 320:
        n = len(clip.pcm) // 320
        peak = np.abs(np.asarray(clip.pcm[:n * 320], dtype=np.int32).reshape(n, 320)).max(axis=1)
        on = np.flatnonzero(peak > 0.03 * peak.max())
        if len(on):
            return float(on[0]) * 0.02, float(on[-1] + 1) * 0.02
    return 0.0, float(clip.duration)


class OwnVoice:
    """D7: which stop-grammar words his own clips contain, and when each one plays.

    The speaker calls `clip_ready` when a clip is decoded and `clip_started` when it
    begins to play. The scan runs in the background, each pass about 26 times faster
    than the clip plays, so it adds nothing to the time before his first word. A hit
    it has not reached yet counts as Kaustav's: a slow scan must never cost him a stop.
    """

    def __init__(self, scan: Optional[Callable[[Any], Iterable[tuple[float, str]]]] = None, *,
                 submit: Callable[..., Any] = _scans.submit) -> None:
        self._scan = scan
        self._submit = submit
        #: (monotonic start, [(seconds into the clip, word)]); the list may still be filling
        self._played: deque[tuple[float, list]] = deque(maxlen=8)
        #: D11: (monotonic start, the clip itself), for `played`
        self._sounds: deque[tuple[float, Any]] = deque(maxlen=8)
        #: D8: when the first clip of this utterance began to sound; None until then
        self.sound_t: Optional[float] = None

    def clip_ready(self, clip: Any, text: str) -> None:
        if getattr(clip, "own_words", None) is not None:
            return                                   # a cached line, mapped the first time
        words = clip.own_words = self._from_text(text, *_speech_extent(clip))
        if self._scan is not None and clip.pcm is not None:
            self._submit(self._fill, clip.pcm, words)

    def clip_grew(self, clip: Any, text: str, done: bool) -> None:
        """More of a clip that plays while it still arrives. Until it is `done` its
        length is an estimate. Each scan covers the clip from its start and replaces
        the one before; what is known already counts until then."""
        start, end = _speech_extent(clip)
        said = getattr(clip, "own_words", None)
        if said is None:
            said = clip.own_words = []
        fresh = self._from_text(text, start, end if done else float(clip.duration))
        if self._scan is None or clip.pcm is None:
            said[:] = fresh
            return
        said.extend(fresh)
        self._submit(self._refill, clip.pcm, said, fresh)

    def _refill(self, pcm: Any, said: list, fresh: list) -> None:
        found: list = []
        self._fill(pcm, found)
        said[:] = fresh + found

    def clip_started(self, clip: Any, t: float) -> None:
        if self.sound_t is None:
            self.sound_t = t
        self._played.append((t, getattr(clip, "own_words", None) or []))
        self._sounds.append((t, clip))

    def played(self, now: float, seconds: float) -> Optional[np.ndarray]:
        """D11: what he sent to the speaker in the `seconds` before `now`, one int16
        signal with silence between the clips. None when any of it is not known."""
        t_from, out = now - seconds, np.zeros(int(seconds * RATE), dtype=np.int16)
        # a clip that paused for the network is reported again with its new start
        for t0, clip in {id(c): (t, c) for t, c in list(self._sounds)}.values():
            pcm = getattr(clip, "pcm", None)
            if pcm is None:
                if t0 < now and t0 + float(getattr(clip, "duration", None) or seconds) > t_from:
                    return None
                continue
            at = round((t0 - t_from) * RATE)
            part = np.asarray(pcm[max(0, -at):max(0, len(out) - at)], dtype=np.int16)
            at = max(0, at)
            out[at:at + len(part)] = part
        return out

    def near(self, now: float, within_s: float = 1.0) -> str:
        """For the log: what the map has around this moment, as "word@lag"."""
        return " ".join(f"{w}@{now - t0 - at:+.1f}" for t0, said in list(self._played)
                        for at, w in list(said) if abs(now - t0 - at) <= within_s) or "none"

    def lag(self, words: "list[str]", now: float) -> Optional[float]:
        """Seconds between his own clip giving this hit's deciding word and `now`;
        None when the clip does not give it near this moment (so it was not him)."""
        deciding = set(words) & STOP_WORDS or set(words) & NAME_WORDS
        near: dict[str, float] = {}
        for t0, said in list(self._played):
            for at, word in list(said):
                late = now - (t0 + at)
                if word in deciding and -OWN_EARLY_S <= late <= OWN_LATE_S:
                    near[word] = late
        return max(near.values()) if near and near.keys() == deciding else None

    def _fill(self, pcm: Any, words: list) -> None:
        try:
            for copy in (pcm, _as_in_a_room(pcm)):
                for hit in self._scan(copy):
                    words.append(hit)
        except Exception as exc:  # noqa: BLE001 -- the text map still stands
            _log.warn("own-voice scan failed", error=f"{type(exc).__name__}: {exc}")

    @staticmethod
    def _from_text(text: str, start: float, end: float) -> list:
        """Grammar words in his text, plus MISHEARD_AS, at their estimated times."""
        out = []
        for m in re.finditer(r"[a-z']+", (text or "").lower()):
            at = start + (end - start) * m.end() / len(text)
            w = m.group(0)
            own = ((w,) if w in STOP_WORDS | NAME_WORDS else ()) + MISHEARD_AS.get(w, ())
            out += [(t, heard) for heard in own for t in (at, at + ESTIMATE_LATE_S)]
        return out


class BargeIn:
    def __init__(self, bus: Any, *, stop_fn: Callable[[str], None], spotter: Any = None,
                 interrupt_flag: Any = None,
                 set_state: Optional[Callable[..., Awaitable[None]]] = None,
                 hub: Any = None, clock: Callable[[], float] = time.monotonic,
                 has_reference: Optional[Callable[[], bool]] = None,
                 register_preroll: Optional[Callable[[Any], None]] = None,
                 enabled: Optional[bool] = None,
                 voice_state: Optional[Callable[[], Any]] = None,
                 own_voice: Optional[OwnVoice] = None) -> None:
        self._bus = bus
        #: D7. The speaker reports its clips here (voice_session.start_barge_in).
        self.own_voice = own_voice if own_voice is not None else OwnVoice(getattr(spotter, "scan", None))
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
        self._end_t = -1e9                                  # when he last finished a line
        self._run_t: Optional[float] = None                 # D8: the tail of the line it follows on
        self._trigger_t = 0.0
        self._echo_t = -1e9                                 # D11: when a whole stop was left out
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
        if self._hub is not None:
            # D11: load what the check needs now, not at the first stop he hears
            _scans.submit(left_over_db, np.ones(RATE * 2, np.int16), np.ones(RATE * 3, np.int16))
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

    def _tail_from(self) -> float:
        """D8: the moment the wake tail is counted from."""
        if self._run_t is not None:
            return self._run_t
        sound = self.own_voice.sound_t
        return self._start_t if sound is None else sound

    def _on_start(self, evt: Any) -> None:
        now = self._clock()
        self._run_t = self._tail_from() if now - self._end_t < FOLLOW_ON_S else None
        self._active = True
        self._interrupted = False
        self._utt = (evt.payload or {}).get("utterance_id")
        self._start_t = now
        self.own_voice.sound_t = None
        self._sentences.clear()
        self._heard.clear()
        self._echo_t = -1e9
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
        self._end_t = now if evt.type == Ev.SPEECH_END else -1e9
        self._active = False
        self._mode("wake")

    # ── triggers ────────────────────────────────────────────────────────────
    async def _on_wake(self, evt: Any) -> None:
        p = evt.payload or {}
        if p.get("mode") != "stop":
            self._end_t = -1e9               # he was summoned: the next line answers that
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

    def _left_over(self, now: float) -> Optional[float]:
        """D11: dB left of the last second of the microphone without his own voice.
        None = cannot judge (no hub, no samples, a fault), and then the stop counts."""
        if self._hub is None:
            return None
        try:
            ref = self.own_voice.played(now, WINDOW_S + MAX_DELAY_S)
            return None if ref is None else left_over_db(self._hub.recent(WINDOW_S), ref)
        except Exception as exc:  # noqa: BLE001 -- this must never cost him his stop
            _log.warn("left-over check failed", error=f"{type(exc).__name__}: {exc}")
            return None

    def _measured(self, now: float) -> dict:
        """What the log says about a candidate stop, kept or not."""
        db = self._left_over(now)
        return {"left_db": "cannot judge" if db is None else round(db, 1),
                "his_words": self.own_voice.near(now)}

    def _accept_voice(self, phrase: str) -> bool:
        if not self._active:
            return True                      # trigger() will no-op it
        words = _norm(phrase).split()
        now = self._clock()
        sound = self.own_voice.sound_t
        if now - self._tail_from() < WAKE_TAIL_S:
            # The words that summoned him are still in the recogniser when he
            # begins to answer, so in this first moment a NAME word proves
            # nothing: it is the summons. Desk 2026-11-15: "hey jarvis" cut his
            # "Yes, sir?" off after 3 characters (03:42, 12:5x), and at 13:0x the
            # same tail paired with a speaker-bleed "enough"/"stop" into a full
            # "jarvis stop" after 7. Nothing spoken is a stop until the tail has
            # passed, and nothing heard in it is kept for pairing. The gesture and
            # the HUD stop are not voice and are unaffected.
            self.ignored += 1
            _log.info("stop ignored: inside the wake-phrase tail", phrase=phrase,
                      after_sound_ms="none yet" if sound is None else round((now - sound) * 1000))
            return False
        lag = self.own_voice.lag(words, now)
        if lag is not None:
            # D7: his own clip gives this word here. Not kept for pairing either: run
            # 004205 paired his own "jarvis" with his own "quiet" 2 s later.
            self.ignored += 1
            _log.info("stop word ignored: his own clip gives it here", phrase=phrase,
                      lag_ms=round(lag * 1000), **(self._measured(now) if _is_addressed(words) else {}))
            return False
        whole = _is_addressed(words)
        if not whole:
            # D5: pair it with what was heard in the last ROLLING_WINDOW_S. His
            # "jarvis" and his "stop" may arrive as two results. Never across his
            # first sound (D8): the two sides of it have nothing to do with each other.
            while self._heard and (now - self._heard[0][0] > ROLLING_WINDOW_S
                                   or (sound is not None and self._heard[0][0] < sound)):
                self._heard.popleft()
            rolling = [w for _t, ws in self._heard for w in ws] + words
            paired = None
            if PAIR_WORDS & set(words):          # D10, and it must be the word heard NOW
                paired = addressed_stop(rolling, name_first=True, stop_words=PAIR_WORDS)
            if paired is None:
                # D4: a bare stop word never interrupts him, AEC reference or not.
                self._heard.append((now, words))
                self.ignored += 1
                _log.info("not a stop while he is speaking; say 'jarvis stop'",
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
                _log.info("stop word ignored: his own sentence", phrase=phrase, **self._measured(now))
                return False
        # D11: his own echo leaves next to nothing once he is taken out.
        seen = self._measured(now)
        db = seen["left_db"]
        early = now - self._tail_from() < EARLY_S                                    # D12
        limit = EARLY_LEFT_OVER_DB if early else LEFT_OVER_DB
        again = whole and SECOND_TRY_S[0] <= now - self._echo_t <= SECOND_TRY_S[1]
        if isinstance(db, float) and db < limit and not again:
            if whole or early:
                self._echo_t = now
            self.ignored += 1
            _log.info("stop ignored: too little is left without his own voice" if db >= LEFT_OVER_DB else
                      "stop ignored: nothing is left without his own voice", phrase=phrase,
                      limit_db=limit, early=early, **seen)
            return False
        _log.info("voice stop", phrase=phrase, limit_db=limit, early=early, said_again=again, **seen)
        self._heard.clear()
        self._echo_t = -1e9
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
