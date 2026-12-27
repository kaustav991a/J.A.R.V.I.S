import edge_tts
import pygame
import asyncio
import contextvars
import os
import struct
import threading
from collections import deque
import re
import uuid 
import time # --- NEW: Needed for file lock release ---
import glob
import io
import wave
import dataclasses
import logging
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from typing import AsyncIterator, Optional

from modules import kokoro_tts, reasoning_guard, speech_level, speech_sanitizer
from modules import turn_timing as _turn_timing
from modules.contracts import Ev, JarvisEvent, Priority, Source, SpeechLevelPayload, SpeechPayload

# ==========================================
# PHASE 8: LOCAL TTS TOGGLE
# Set to True to use Piper (100% offline, ~250ms latency)
# Set to False to use Edge TTS (cloud, higher quality)
# ==========================================
USE_LOCAL_TTS = False

# WP-2.4: the in-memory, cancellable engine is the default. Set True to run the
# pre-WP-2.4 temp-file pipeline (`_speak_cloud_legacy`) instead - it keeps the
# ", " lead-in and cannot be flushed mid-sentence; a kill-switch, not a mode.
USE_LEGACY_PIPELINE = False

VOICE = "en-GB-RyanNeural"

# ==========================================
# §3.5 EMOTIONAL PROSODY
# The detected emotion (set per turn by brain.classify_intent via set_emotion)
# shifts the BASELINE pitch/rate of synthesis, so J.A.R.V.I.S. sounds somber when
# you're somber, brisk when things are urgent, etc. Inline [pitch:]/[rate:] tags
# still override per-segment. A higher Sass Index nudges a touch livelier.
# ==========================================
_EMOTION_PROSODY = {
    # emotion      : (pitch,    rate)
    # CASUAL is the default register: Ryan a touch lower and a touch brisker than
    # stock, which reads as composed rather than chatty (2026-11-15, his request).
    "CASUAL":        ("-2Hz",   "+4%"),
    "INQUISITIVE":   ("+3Hz",   "+3%"),
    "URGENT":        ("+6Hz",   "+12%"),
    "FRUSTRATED":    ("-3Hz",   "+6%"),
    "SOMBER":        ("-12Hz",  "-12%"),
}
_current_emotion = "CASUAL"
_current_sass = 50


def set_emotion(emotion: str, sass_index: int = 50) -> None:
    """Set the prosody baseline for upcoming speech (called once per turn)."""
    global _current_emotion, _current_sass
    _current_emotion = (emotion or "CASUAL").upper()
    try:
        _current_sass = int(sass_index)
    except (TypeError, ValueError):
        _current_sass = 50


def _emotion_baseline() -> tuple[str, str]:
    """Return (pitch, rate) for the current emotion, nudged slightly by Sass Index."""
    pitch, rate = _EMOTION_PROSODY.get(_current_emotion, _EMOTION_PROSODY["CASUAL"])
    # High sass on a casual mood → a touch brighter/quicker.
    if _current_emotion == "CASUAL" and _current_sass >= 70:
        pitch, rate = "+4Hz", "+6%"
    return pitch, rate

# ==========================================
# §1.3 AEC REFERENCE BUFFER
# The full-duplex pipeline's echo canceller needs the "far-end" signal — i.e. the
# PCM J.A.R.V.I.S. is currently playing — to subtract it from the mic. Playback code
# pushes decoded PCM here; the AEC pulls the most-recent samples. If nothing is
# pushed (e.g. cloud MP3 path not tapped), the reference is silence and the AEC is a
# safe no-op (degrades to headphone mode).
# ==========================================
from collections import deque as _deque
_REF_SR = 16000
_ref_buffer = _deque(maxlen=_REF_SR * 5)   # ~5 s of int16 reference samples
_ref_lock = threading.Lock()
_ref_end_t = 0.0        # time.monotonic() when the newest sample is over, if pushed early


def push_reference_pcm(samples, sounds_t=None) -> None:
    """Playback feeds the int16 mono @16k PCM it is sending to the speakers. `sounds_t`:
    the moment the first of it can sound, for PCM that is pushed ahead of that."""
    global _ref_end_t
    try:
        with _ref_lock:
            _ref_buffer.extend(int(s) for s in samples)
            _ref_end_t = 0.0 if sounds_t is None else sounds_t + len(samples) / _REF_SR
    except Exception:
        pass


def _ref_ahead() -> int:
    """How many of the newest samples have not sounded yet. Call it under _ref_lock."""
    return max(0, int((_ref_end_t - time.monotonic()) * _REF_SR))


def pull_reference_pcm(n: int):
    """AEC pulls the n reference samples up to now (int16 list), newest last. What was
    pushed ahead of its sound is left out until it sounds."""
    with _ref_lock:
        ahead = _ref_ahead()
        buf = list(islice(reversed(_ref_buffer), ahead, ahead + n))
    buf.reverse()
    return [0] * (n - len(buf)) + buf


def _cut_reference() -> None:
    """He was stopped: what has not sounded yet never will."""
    global _ref_end_t
    with _ref_lock:
        for _ in range(min(_ref_ahead(), len(_ref_buffer))):
            _ref_buffer.pop()
        _ref_end_t = 0.0

# Global Kill Switch for Barge-In
stop_speaking_flag = threading.Event()

# Global state flag to prevent self-interruption
is_system_speaking = False 

# --- Cleanup leftover audio files from previous sessions/crashes ---
for f in glob.glob("temp_speech_*.mp3") + glob.glob("temp_sigh_*.mp3") + glob.glob("temp_local_*.wav"):
    try:
        os.remove(f)
    except Exception:
        pass

# Initialize pygame mixer globally to prevent thread deadlocks
try:
    pygame.mixer.init()
except pygame.error as e:
    print(f"[SPEAKER WARNING] Primary audio driver failed: {e}. Falling back to DirectSound...")
    os.environ["SDL_AUDIODRIVER"] = "directsound"
    try:
        pygame.mixer.init()
    except pygame.error as e2:
        print(f"[SPEAKER WARNING] DirectSound failed: {e2}. Falling back to dummy driver (No Audio)...")
        os.environ["SDL_AUDIODRIVER"] = "dummy"
        pygame.mixer.init()

# Ensure speech happens in order without interrupting
speech_lock = asyncio.Lock()

# Phase 4 regression: ring buffer of utterances passed to speak_text (when enabled via env).
_REGRESSION_UTTERANCES: deque[str] = deque(maxlen=120)


def regression_append_utterance(text: str) -> None:
    if os.getenv("JARVIS_REGRESSION_ROUTES") != "1":
        return
    t = (text or "").strip()
    if t:
        _REGRESSION_UTTERANCES.append(t)


def regression_get_spoken(*, clear: bool = False) -> list[str]:
    """Snapshot of recent TTS lines for persona / leak regression tests."""
    out = list(_REGRESSION_UTTERANCES)
    if clear:
        _REGRESSION_UTTERANCES.clear()
    return out

# --- Phase 8: Lazy-load local TTS model only when needed ---
_local_tts_instance = None
def _get_local_tts():
    global _local_tts_instance
    if _local_tts_instance is None:
        from modules.local_tts import get_tts
        _local_tts_instance = get_tts()
    return _local_tts_instance

# ==========================================
# WP-2.4 SPEECH ENGINE — streamed, cancellable, in-memory TTS
#
# One owner of the speakers. `stop_audio()` bumps a GENERATION counter; every
# utterance remembers the generation it was queued under, and anything queued,
# synthesised or prefetched under an older one is discarded (D6: nothing
# resurrects after a stop). Audio never touches the disk: edge_tts streams MP3
# bytes into memory, the `tts-play` thread plays them and polls the stop state
# every 10 ms, and the decoded PCM goes to the AEC reference buffer.
# ==========================================
from modules.jlog import get_logger as _get_logger

_slog = _get_logger("SPEAKER")
_tts_log = _get_logger("TTS")

_generation = 0
_gen_lock = threading.Lock()
_active: Optional["_Utterance"] = None
_last_stop_reason = "voice"
_lock_loop = None
_PLAY_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-play")
_POLL_S = 0.010
_MP3_BYTES_PER_S = 6000.0     # edge-tts is 48 kbit/s mono; only used when PCM is unavailable
_TAG_RE = re.compile(r'(\[.*?\])')
_SENT_RE = re.compile(r'(?<=[.!?])\s+')
_CLAUSE_RE = re.compile(r'(?:[,;:](?=\s)|—)')
_STOP_REASONS = ("voice", "gesture", "hud", "preempt", "shutdown", "error")
_decode_warned = False


class _Interrupted(Exception):
    pass


@dataclasses.dataclass
class _Clip:
    mp3: bytes             # encoded audio; MP3 from edge_tts, WAV from the other voices
    pcm: object            # int16 mono @16 kHz (numpy array / sequence) or None
    duration: float
    fmt: str = "mp3"       # pygame namehint for `mp3`: "mp3" | "wav"
    local: bool = False    # made by modules/kokoro_tts


@dataclasses.dataclass
class _Item:
    text: str
    pitch: str
    rate: str
    counted: bool = True   # False for the [sigh] vocalisation: not part of the spoken text


class _Utterance:
    def __init__(self, uid: str, gen: int, priority) -> None:
        self.id = uid
        self.gen = gen
        self.priority = priority
        self.loop = asyncio.get_running_loop()
        self.stop_evt = asyncio.Event()
        self.index = 0
        self.done_chars = 0
        self.cur_len = 0
        self.cur_frac = 0.0
        self.cur_text = ""
        self.spoken: list[str] = []
        self.first_split = True
        self.on_first_audio = None      # set by speak_stream; fired once, on the tts-play thread
        self.first_audio_t = None       # time.monotonic() when the first clip started playing

    def stopped(self) -> bool:
        return _generation != self.gen

    @property
    def spoken_chars(self) -> int:
        return self.done_chars + int(self.cur_len * self.cur_frac)

    @property
    def spoken_text(self) -> str:
        out = list(self.spoken)
        if self.cur_len and self.cur_frac > 0:
            out.append(self.cur_text[: int(self.cur_len * self.cur_frac)].strip())
        return " ".join(p for p in out if p)


class _PygameOutput:
    """The real speaker owner: speech on the music stream, effects on mixer channels."""

    # A Bluetooth speaker powers its amplifier down after a few seconds of
    # silence and takes 100-200 ms to come back, which swallows the first word
    # of a sentence. After an idle gap, a quiet sub-audible tone is played for
    # at least `jarvis_tts_prepad_ms` first. Pure digital silence would not do it:
    # the mixer already sends that, and it is exactly what puts the speaker to sleep.
    #
    # WP-4.8 run 222558: the tone played its 150 ms when the voice was asked for,
    # and 0.6 to 2.7 s of silence followed until the voice came. The first word of
    # nearly every reply was lost, but not the "Yes" of a cached "Yes, sir?", which
    # follows the tone at once. So the tone now lasts until the clip starts.
    _PREPAD_IDLE_S = 2.0
    #: the tone fades out under the clip, which begins with some silence of its own
    _TONE_FADE_MS = 300
    #: the cloud hangs: stop holding the speaker awake for it
    _TONE_MAX_MS = 20_000

    def __init__(self) -> None:
        self._last_audio = 0.0          # time.monotonic() when speech last played
        self._prepad_end = 0.0          # before this the speaker is not awake yet; 0 = it is
        self._tone = None               # (channel, sound) of the tone, while it is held
        self._tone_t = 0.0              # when it began

    def _prepad_ms(self) -> int:
        try:
            from modules.config import get_settings
            return int(get_settings().jarvis_tts_prepad_ms)
        except Exception:  # noqa: BLE001
            return 150

    def _idle(self, now: float) -> bool:
        return now - self._last_audio >= self._PREPAD_IDLE_S

    def _start_tone(self) -> bool:
        """Start the sub-audible tone; end_prepad() ends it. False if it cannot play."""
        try:
            import numpy as np
            freq, size, channels = pygame.mixer.get_init()
            if abs(size) != 16:
                return False
            tone = (np.sin(2 * np.pi * 30.0 * np.arange(freq) / freq) * 40).astype(np.int16)   # ~-58 dBFS, 30 Hz
            sound = pygame.mixer.Sound(buffer=np.repeat(tone[:, None], channels, axis=1).tobytes())
            ch = pygame.mixer.find_channel(True)
            ch.play(sound, loops=-1, maxtime=self._TONE_MAX_MS)      # one second: 30 whole waves, no seam
            self._tone, self._tone_t = (ch, sound), time.monotonic()
            return True
        except Exception as e:  # noqa: BLE001 -- a failed pre-pad must never cost the sentence
            _slog.warn("speaker pre-pad failed", err=f"{type(e).__name__}: {e}")
            return False

    def _tone_on(self) -> bool:
        tone = self._tone
        return tone is not None and tone[0].get_sound() is tone[1]

    def begin_prepad(self) -> None:
        """Wake the speaker while a clip is still synthesising, and keep it awake.

        WP-4.8 run 000541: the tone played only once the clip was ready, then
        slept its 150 ms before the first word. Started here it plays inside the
        synthesis, and start() waits only for what is left of the 150 ms. A speaker
        that just talked is awake: the tone keeps it so, and nothing waits for it.
        Never blocks; called from the event loop.
        """
        ms = self._prepad_ms()
        if ms <= 0 or not pygame.mixer.get_init() or self._tone_on():
            return
        now = time.monotonic()
        if self._start_tone():
            self._prepad_end = now + ms / 1000.0 if self._idle(now) else 0.0

    def end_prepad(self, fade_ms: int = 0) -> None:
        """End the tone: the clip has started, or there will be none."""
        tone, on = self._tone, self._tone_on()
        self._tone, self._prepad_end = None, 0.0
        if on:
            tone[0].fadeout(fade_ms) if fade_ms else tone[0].stop()

    def _prepad(self) -> None:
        """The last step before a clip: the speaker is awake, or is woken now."""
        if not self._tone_on():
            if not self._idle(time.monotonic()):
                return                  # he was just talking: the speaker is awake
            self.begin_prepad()
        rest = self._prepad_end - time.monotonic()
        if rest > 0:
            time.sleep(rest)
        if self._tone_on():
            _slog.info("speaker kept awake", tone_ms=round((time.monotonic() - self._tone_t) * 1000))

    def start(self, clip: _Clip) -> None:
        self._prepad()
        pygame.mixer.music.load(io.BytesIO(clip.mp3), getattr(clip, "fmt", "mp3"))
        pygame.mixer.music.play()
        self._last_audio = time.monotonic()
        self.end_prepad(self._TONE_FADE_MS)

    def start_live(self, live: "_LiveAudio") -> None:
        """Play a clip that is still arriving. SDL pulls the samples (_LiveWav)."""
        self._prepad()
        pygame.mixer.music.load(_LiveWav(live), "wav")
        pygame.mixer.music.play()
        self._last_audio = time.monotonic()
        self.end_prepad(self._TONE_FADE_MS)

    def busy(self) -> bool:
        playing = bool(pygame.mixer.music.get_busy())
        if playing:
            self._last_audio = time.monotonic()
        return playing

    def stop(self) -> None:
        if pygame.mixer.get_init():
            self.end_prepad()
            pygame.mixer.music.stop()

    def play_effect(self, sound) -> None:
        ch = pygame.mixer.find_channel(True)
        ch.play(sound)


_output = _PygameOutput()


def _get_output():
    return _output


def _prepad_step(name: str) -> None:
    """"begin_prepad" keeps the speaker awake while a clip synthesises, "end_prepad" lets
    it go. An output without them (a test fake) is left alone; a fault never costs speech."""
    try:
        fn = getattr(_get_output(), name, None)
        if fn is not None:
            fn()
    except Exception:  # noqa: BLE001
        pass


def _set_output(out) -> None:
    """Swap the device owner (tests inject a fake; None restores pygame)."""
    global _output
    _output = out if out is not None else _PygameOutput()


def play_effect(sound) -> bool:
    """SFX route through the same output owner as speech (modules/sfx_manager)."""
    try:
        _get_output().play_effect(sound)
        return True
    except Exception:
        return False


def stop_audio(reason: str = "voice") -> None:
    """Silence everything: in-flight playback, prefetched sentences and queued
    utterances. Thread-safe and idempotent (a repeat just bumps the generation)."""
    global is_system_speaking, _generation, _last_stop_reason
    with _gen_lock:
        _generation += 1
        _last_stop_reason = reason
    _meter.close()                        # first: the HUD goes dark with the sound, not after it
    stop_speaking_flag.set()
    u = _active
    if u is not None:
        try:
            u.loop.call_soon_threadsafe(u.stop_evt.set)
        except RuntimeError:        # loop already closed
            pass
    try:
        _get_output().stop()
    except Exception:
        pass
    if is_system_speaking:
        print("[SPEAKER] Audio interrupted immediately.")
    is_system_speaking = False


def _speech_lock():
    """`speech_lock`, rebuilt when the running loop changes (an asyncio.Lock binds
    to the loop that first contends it)."""
    global speech_lock, _lock_loop
    loop = asyncio.get_running_loop()
    if _lock_loop is not loop:
        speech_lock = asyncio.Lock()
        _lock_loop = loop
    return speech_lock


def _bus():
    try:
        from modules.event_bus import get_bus
        return get_bus()
    except Exception:
        return None


def _publish(ev, u: "_Utterance", *, priority=None, **kw) -> None:
    bus = _bus()
    if bus is None:
        return
    try:
        payload = SpeechPayload(utterance_id=u.id, **kw).model_dump(mode="json", exclude_none=True)
        bus.publish_threadsafe(JarvisEvent(
            type=ev, source=Source.VOICE,
            priority=u.priority if priority is None else priority,
            corr=u.id, payload=payload))
    except Exception:
        pass


def _publish_level(uid: str, levels: dict, closing: bool) -> None:
    """One speech.level frame. The closing one is a stop: it does not wait in the bus."""
    bus = _bus()
    if bus is None:
        return
    bus.publish_threadsafe(JarvisEvent(
        type=Ev.SPEECH_LEVEL, source=Source.VOICE, corr=uid,
        priority=Priority.SAFETY if closing else Priority.AMBIENT,
        payload=SpeechLevelPayload(**levels).model_dump(mode="json")))


_meter = speech_level.SpeechMeter(_publish_level)


def _aec_on() -> bool:
    try:
        from modules.config import get_settings
        return bool(get_settings().jarvis_aec)
    except Exception:
        return True


def _begin_utterance(gen: int, priority, utterance_id, text: str = "") -> "_Utterance":
    global _active
    u = _Utterance(utterance_id or uuid.uuid4().hex[:12], gen, priority)
    _active = u
    _meter.open(u.id)
    _publish(Ev.SPEECH_START, u, text=text)
    return u


async def _end_utterance(u: "_Utterance") -> None:
    global _active, is_system_speaking
    _meter.close(u.id)                    # no-op when a stop closed it already
    try:
        if u.stopped():
            reason = _last_stop_reason if _last_stop_reason in _STOP_REASONS else "voice"
            _publish(Ev.SPEECH_INTERRUPTED, u, priority=Priority.SAFETY, reason=reason,
                     text=u.spoken_text, spoken_chars=u.spoken_chars)
        else:
            _publish(Ev.SPEECH_END, u, text=u.spoken_text, spoken_chars=u.spoken_chars)
            if not _aec_on():
                await asyncio.sleep(0.25)   # one tail per utterance, only without echo cancellation
    finally:
        if _active is u:
            _active = None
        is_system_speaking = False


async def speak_text(text, *, priority=Priority.USER, utterance_id=None):
    global is_system_speaking

    # Last line of defence before anything is audible in the room. Session 4:
    # the desk spoke a model's monologue aloud ("Here's a thinking process: 1.
    # **Analyze User Input** …"), which carries whatever was in the prompt out
    # with it. The router now asks each provider to withhold reasoning and the
    # callers guard their own text, but every spoken line in the process funnels
    # through here, so this is the one place that cannot be bypassed by a new
    # caller. See modules/reasoning_guard.py.
    # `guard_spoken` returns its own spoken admission when an answer is
    # entirely reasoning ("I lost the thread of that one, Sir…"), so a non-empty
    # answer never arrives here empty. An empty one means the CALLER meant
    # silence - a status frame with no message, a keepalive - and narrating that
    # would put a sentence where the code deliberately put none.
    #
    # A guard was briefly added here for the row 10.9 silence and removed the
    # same hour: it could not fire, and a guard that cannot fire is the claim
    # this goal exists to stop. The real silence was upstream, in the callers
    # that blank their own text with `fallback=""` - see `answer_or_admission`.
    text = reasoning_guard.guard_spoken(text)
    if not text:
        return
    # Code and markup are never read aloud (desk 2026-11-15: forty seconds of
    # `<!DOCTYPE html>` through the speaker). See modules/speech_sanitizer.py.
    _clean = speech_sanitizer.sanitize_spoken(text)
    if _clean != text:
        print(f"[SPEAKER] code/markup withheld from speech "
              f"({len(text)} chars -> {len(_clean)}).", flush=True)
        text = _clean
    if not text:
        return

    # The generation this line was queued under: a stop_audio() that lands while
    # it waits for the lock cancels it too (D6).
    gen = _generation

    async with _speech_lock():
        if gen != _generation:
            return
        is_system_speaking = True

        print(f"[JARVIS] {text}")
        regression_append_utterance(text)

        stop_speaking_flag.clear()
        u = _begin_utterance(gen, priority, utterance_id, text)

        try:
            if USE_LOCAL_TTS:
                await _speak_local(text)
            else:
                await _speak_cloud(text)
        except Exception as e:
            # G5.7: a TTS failure must never crash the turn or silently vanish as
            # an unhandled asyncio task exception (speak_text is often fired via
            # create_task). Log it loudly and stay silent for this line — the
            # conversation continues; only this utterance is lost.
            print(f"[SPEAKER] speak_text failed — staying silent this line: "
                  f"{type(e).__name__}: {e}", flush=True)
        finally:
            await _end_utterance(u)


async def speak_stream(sentences: AsyncIterator[str], *, priority=Priority.USER,
                       utterance_id=None, on_first_audio=None) -> str:
    """Speak sentences as an async iterator yields them; returns what was actually
    spoken (shorter than the input when stop_audio() cut it off).

    `on_first_audio()` (optional) is called exactly once, when the first clip of the
    utterance starts playing (on the tts-play thread: keep it to recording a timestamp)."""
    global is_system_speaking
    gen = _generation

    _code = speech_sanitizer.StreamSanitizer()

    async def _guarded():
        async for s in sentences:
            g = reasoning_guard.guard_spoken(s)
            if g:
                g = _code.feed(g)       # fences/markup span sentences: stateful
            if g:
                print(f"[JARVIS] {g}")
                regression_append_utterance(g)
                yield g

    async with _speech_lock():
        if gen != _generation:
            return ""
        is_system_speaking = True
        stop_speaking_flag.clear()
        u = _begin_utterance(gen, priority, utterance_id)
        u.on_first_audio = on_first_audio
        try:
            await _run_pieces(u, _guarded())
        except Exception as e:
            print(f"[SPEAKER] speak_stream failed — staying silent: "
                  f"{type(e).__name__}: {e}", flush=True)
        finally:
            await _end_utterance(u)
    return u.spoken_text


def _split_first_clause(sentence: str) -> list[str]:
    """Cut at the first , ; : — that follows >= 4 words, so audio can start sooner."""
    for m in _CLAUSE_RE.finditer(sentence):
        head = sentence[:m.end()]
        if len(head.split()) >= 4:
            tail = sentence[m.end():].strip()
            if len(tail.strip(' ,.-!?')) >= 2:
                return [head.strip(), tail]
            break
    return [sentence]


def _split_long(piece: str, limit: int) -> list[str]:
    """Pieces of at most `limit` characters, cut after a , ; : — or else between words. The
    local voice makes a clip whole before it can play, so a long one would be late."""
    out = []
    while len(piece) > limit:
        cut = max((m.end() for m in _CLAUSE_RE.finditer(piece, 0, limit) if m.end() >= limit // 3),
                  default=0) or piece.rfind(" ", 0, limit)
        rest = piece[cut:].strip()
        if cut <= 0 or len(rest.strip(' ,.-!?')) < 2:
            break
        out.append(piece[:cut].strip())
        piece = rest
    return out + [piece]


#: {"local": bool} for the utterance being spoken: one voice says all of it, except that the
#: other takes over for the rest when it fails. None outside an utterance.
_line_voice: contextvars.ContextVar = contextvars.ContextVar("tts_line_voice", default=None)

#: The _LiveAudio the running synthesis also reports its bytes to, or None.
_live_sink: contextvars.ContextVar = contextvars.ContextVar("tts_live_sink", default=None)


# ── Where the wait for the cloud voice goes ─────────────────────────────────
# WP-4.8 run 170819: tts_net_ms was about 1 s, and nothing said how much of it is the
# connection. edge_tts opens a new WebSocket for every clip and does not say when it is
# up. It does read its own `partial_text` to write the request, and that is the first
# thing it does on an open socket. Measured only: no request, byte or wait changes.
# No connection can be kept: edge_tts 7.3.1 takes a `connector` and closes it after one clip.
class _WatchedState(dict):
    """edge_tts.Communicate.state, which remembers when the request was written."""
    opened_t: Optional[float] = None

    def __getitem__(self, key):
        if key == "partial_text" and self.opened_t is None:
            self.opened_t = time.monotonic()
        return super().__getitem__(key)


#: The running synthesis puts its {"connect_ms", "first_byte_ms"} here.
_net_split: contextvars.ContextVar = contextvars.ContextVar("tts_net_split", default=None)


def _watch_connect(com) -> Optional[_WatchedState]:
    """None when this edge_tts keeps no such state: the split is then not known."""
    if type(getattr(com, "state", None)) is not dict:
        return None
    com.state = _WatchedState(com.state)
    return com.state


def _note_net_split(asked_t: float, watched: Optional[_WatchedState], first_t: float) -> None:
    """connect_ms = DNS, TCP, TLS and the WebSocket handshake. first_byte_ms = from there
    to the first audio byte: the voice at work. A guess is never logged."""
    if watched is None or watched.opened_t is None:
        return
    split = {"connect_ms": round((watched.opened_t - asked_t) * 1000.0, 1),
             "first_byte_ms": round((first_t - watched.opened_t) * 1000.0, 1)}
    _slog.info("tts net", **split)
    into = _net_split.get()
    if into is not None:
        into.update(split)


#: No byte from the cloud voice for this long, connecting included: it is down. The slowest of
#: 470 logged clips began after 4.3 s. edge_tts itself waits for ever once it is connected.
_EDGE_SILENT_S = 8.0


async def _synth_mp3(text: str, pitch: str, rate: str) -> bytes:
    """edge_tts → MP3 bytes, entirely in memory."""
    live = _live_sink.get()
    now = asyncio.get_running_loop().time

    async def _once(**kw) -> bytes:
        buf = bytearray()
        com = edge_tts.Communicate(text, VOICE, **kw)
        watched, asked_t = _watch_connect(com), time.monotonic()
        async with asyncio.timeout(_EDGE_SILENT_S) as silent:
            async for ch in com.stream():
                silent.reschedule(now() + _EDGE_SILENT_S)
                if ch.get("type") == "audio":
                    first_t = None if buf else time.monotonic()
                    buf.extend(ch["data"])
                    if live is not None:
                        live.received(buf)
                    if first_t is not None:
                        _note_net_split(asked_t, watched, first_t)     # playback has it already
        if not buf:
            raise RuntimeError("edge_tts returned no audio")
        return bytes(buf)

    try:
        return await _once(rate=rate, pitch=pitch)
    except Exception as e:
        if live is not None and live.mp3:
            # Its start may be playing already: ask for the same audio again and
            # go on where it broke off (_LiveAudio.received).
            print(f"[SPEAKER WARNING] TTS stream broke off mid-segment, asking again: {e}")
            return await _once(rate=rate, pitch=pitch)
        if isinstance(e, TimeoutError):
            raise                         # asking again would only double the silence
        print(f"[SPEAKER WARNING] TTS synthesis failed for segment, retrying with defaults: {e}")
        return await _once()


# ── A clip that plays while it arrives ──────────────────────────────────────
# WP-4.8 run 004205: first audio waited for the whole MP3 (tts_net_ms 1148 ms at
# p50). edge_tts sends it in small pieces, so playback starts on the first
# playable one. Every decode is of the MP3 from its beginning, which costs about
# 1 ms per second of speech and gives the same samples as decoding it whole. SDL
# pulls the samples through _LiveWav, 93 ms at a time (measured on this desk; a
# smaller block loses more sound when Python is busy). The whole block goes into the
# AEC reference before SDL gets it, with the moment it can sound, so the canceller
# is never late and pull_reference_pcm still gives it only what is sounding.
_LIVE_START_S = 0.4           # decoded speech that must be there before he starts
_LIVE_STEP_S = 0.25           # new speech that is worth another decode
_LIVE_REFILL_S = 0.2          # after running dry, wait for this much
_LIVE_TAIL_S = 0.01           # the end of a partial decode is not final yet
_LIVE_STALL_S = 0.03          # SDL asked this much too late: a hole in the sound
_CHARS_PER_S = 14.0           # rough length of a clip that is not complete


def _decode_native(audio: bytes):
    """MP3/WAV bytes → int16 frames (n, channels) in the mixer's own format."""
    import pygame.sndarray
    arr = pygame.sndarray.array(pygame.mixer.Sound(file=io.BytesIO(audio)))
    return arr.reshape(-1, 1) if arr.ndim == 1 else arr


class _LiveAudio:
    """Speech that is still downloading. The event loop feeds it, SDL's audio
    thread takes from it, the tts-play thread watches it."""

    def __init__(self) -> None:
        import numpy as np
        self.freq, _size, self.channels = pygame.mixer.get_init()
        self.mp3 = bytearray()
        self.more = asyncio.Event()       # new bytes, or the download ended
        self.ready = asyncio.Event()      # `clip` can start playing
        self.clip: Optional[_Clip] = None
        self.task: Optional[asyncio.Task] = None
        self.asked_ms = _turn_timing.stopwatch()    # from before the request, which is part of net_ms
        self.net_ms = self.dec_ms = 0.0
        self.native = np.zeros((0, self.channels), dtype=np.int16)
        self.ref = np.zeros(0, dtype=np.int16)      # the same speech, mono @16 kHz
        self.done = False                 # nothing more will arrive
        self.closed = False               # nobody listens any more
        self.taken = 0                    # frames of speech SDL has taken
        self.dry = 0                      # frames of silence it got while waiting
        self.sounds_t = 0.0               # when the next block can sound
        self.stall = 0.0                  # seconds of holes: Python was too busy for SDL
        self._starved = False

    def received(self, buf: bytearray) -> None:
        """The segment's MP3 so far. A second attempt starts again from zero, and
        only what goes past the first one is new."""
        if len(buf) > len(self.mp3):
            self.mp3 += buf[len(self.mp3):]
            self.more.set()

    def grow(self, native) -> None:
        import numpy as np
        have = len(self.ref)
        want = int(len(native) * 16000 / self.freq)
        if want > have:
            lo = max(0, int(have * self.freq / 16000) - 1)
            mono = native[lo:].astype(np.float32).mean(axis=1)
            at = np.arange(have, want) * self.freq / 16000.0 - lo
            new = np.interp(at, np.arange(len(mono)), mono)
            self.ref = np.concatenate([self.ref, np.clip(new, -32768, 32767).astype(np.int16)])
        self.native = native              # last: take() reads up to its length

    def ref_at(self, frames: int) -> int:
        return min(len(self.ref), int(frames * 16000 / self.freq))

    def _before_sdl(self, ref, frames: int) -> None:
        """SDL gets these frames next. `ref` is the same sound for the AEC: all of it is in
        the reference before any of it can be heard. Also marks when he is last audible."""
        global _voiced_t
        import numpy as np
        now = time.monotonic()
        if self.sounds_t and now - self.sounds_t > _LIVE_STALL_S:
            self.stall += now - self.sounds_t
        t = max(now, self.sounds_t)       # SDL asks when the block before is used up
        push_reference_pcm(ref, t)
        self.sounds_t = t + frames / self.freq
        loud = np.flatnonzero(ref > _QUIET_PCM)
        if len(loud):
            _voiced_t = t + int(loud[-1]) / _REF_SR

    def take(self, frames: int) -> bytes:
        """The next block for the speaker; b"" = the end. Runs on SDL's thread."""
        import numpy as np
        if self.closed:
            return b""
        done, native = self.done, self.native          # in this order: done is set last
        left = len(native) - self.taken
        if left <= 0 and done:
            return b""
        if not done and (left <= 0 or (self._starved and left < _LIVE_REFILL_S * self.freq)):
            self._starved = True
            self.dry += frames
            self._before_sdl(np.zeros(int(frames * 16000 / self.freq), dtype=np.int16), frames)
            return bytes(frames * self.channels * 2)
        self._starved = False
        block = native[self.taken:self.taken + frames]
        a = self.taken
        self._before_sdl(self.ref[self.ref_at(a):self.ref_at(a + len(block))], len(block))
        self.taken = a + len(block)
        return np.ascontiguousarray(block).tobytes()


class _LiveWav:
    """A _LiveAudio as the endless WAV file SDL_mixer streams from."""
    _HEAD = 44
    _DATA = 0x7FFFFF00

    def __init__(self, live: _LiveAudio) -> None:
        self._live, self._pos = live, 0
        self._frame = live.channels * 2
        self._head = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", self._DATA + 36, b"WAVE", b"fmt ", 16, 1,
                                 live.channels, live.freq, live.freq * self._frame, self._frame, 16,
                                 b"data", self._DATA)

    def read(self, n: int = -1) -> bytes:
        try:
            if self._pos < self._HEAD:
                out = self._head[self._pos:self._pos + n] if n >= 0 else self._head[self._pos:]
            elif n < self._frame or self._pos >= self._HEAD + self._DATA:
                return b""                # SDL looks for another chunk after the data
            else:
                out = self._live.take(n // self._frame)
        except Exception as e:  # noqa: BLE001 -- SDL's thread: end the clip, never raise
            _slog.warn("live clip read failed", err=f"{type(e).__name__}: {e}")
            return b""
        self._pos += len(out)
        return out

    def seek(self, offset: int, whence: int = 0) -> int:
        base = (0, self._pos, self._HEAD + self._DATA)[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def tell(self) -> int:
        return self._pos

    def close(self) -> None:
        pass


def _new_live(text: str) -> Optional[_LiveAudio]:
    """A live clip for `text`, or None where it must be synthesised whole: a line
    that is cached, an output that cannot stream, a mixer that is not signed 16-bit."""
    if text in CACHED_PHRASES or not hasattr(_get_output(), "start_live"):
        return None
    init = pygame.mixer.get_init()
    return _LiveAudio() if init and init[1] == -16 else None


async def _pump_live(live: _LiveAudio, fetch: "asyncio.Task", text: str) -> None:
    """Decode what has arrived until the download ends. Owns `fetch`."""
    seen, scanned = 0, 0.0
    try:
        while True:
            live.more.clear()
            ended, n = fetch.done(), len(live.mp3)
            step = _LIVE_STEP_S if live.clip is not None else _LIVE_START_S
            if not ended and n - seen < step * _MP3_BYTES_PER_S:
                await live.more.wait()
                continue
            if ended and live.clip is None:
                return                    # it all came at once: the caller plays it whole
            if live.clip is None:
                live.net_ms = live.asked_ms()
            seen, dec_ms = n, _turn_timing.stopwatch()
            try:
                native = await asyncio.to_thread(_decode_native, bytes(live.mp3))
            except Exception as e:  # noqa: BLE001 -- too little of it yet, or damaged
                _slog.warn("partial decode failed", bytes=n, err=f"{type(e).__name__}: {e}")
                native = live.native
            if not ended:
                native = native[:max(0, len(native) - int(_LIVE_TAIL_S * live.freq))]
            if len(native) > len(live.native):
                live.grow(native)
            if ended:
                await _finish_live(live, fetch, text)
                return
            have = len(live.native) / live.freq
            if live.clip is None and have < _LIVE_REFILL_S:
                continue                  # too short to start on: a header, the decoder's delay
            length = max(have, len(text) / _CHARS_PER_S)
            if live.clip is None:
                live.dec_ms = dec_ms()
                live.clip = _Clip(b"", live.ref, length)
                live.clip.live = live
            else:
                live.clip.pcm, live.clip.duration = live.ref, length
            if have >= 2 * scanned:       # each scan starts over, so not on every piece
                scanned = have
                _tell_own_voice("clip_grew", live.clip, text, False)
            live.ready.set()
    except Exception as e:  # noqa: BLE001 -- he ends where the audio ends; never silently
        _slog.warn("live clip failed", text=text[:40], err=f"{type(e).__name__}: {e}")
        raise
    finally:
        fetch.cancel()
        live.done = True


async def _finish_live(live: _LiveAudio, fetch: "asyncio.Task", text: str) -> None:
    """The download ended: complete the clip, or say the line with another voice."""
    import numpy as np
    clip = live.clip
    try:
        clip.mp3 = fetch.result()
        _note_cloud_voice_ok()
    except Exception as e:  # noqa: BLE001 -- both attempts broke off after he had begun
        mine = await _stand_in(text, _emotion_baseline()[1], False, 0.0)
        _note_offline_voice(e, mine is not None)
        try:
            wav = mine.mp3 if mine is not None else await asyncio.to_thread(_offline_wav, text)
            rest = await asyncio.to_thread(_decode_native, wav)
            live.grow(np.concatenate([live.native, rest]))
        except Exception as e2:  # noqa: BLE001
            print(f"[SPEAKER WARNING] Segment cut short: '{text[:40]}' ({type(e2).__name__})")
    clip.pcm, clip.duration = live.ref, max(len(live.native) / live.freq, 0.001)
    _tell_own_voice("clip_grew", clip, text, True)


def _drop_live(clip) -> Optional["asyncio.Task"]:
    """Nobody will play this clip any further: end its download. Returns the task."""
    live = getattr(clip, "live", None)
    if live is None:
        return None
    live.closed = True
    if live.task is not None and not live.task.done():
        live.task.cancel()
    return live.task


def _decode_pcm16k(mp3: bytes):
    """Decode once → int16 mono @16 kHz for the AEC reference; None if this pygame
    build cannot decode MP3 in Sound (logged once; playback is unaffected)."""
    global _decode_warned
    try:
        import numpy as np
        import pygame.sndarray
        snd = pygame.mixer.Sound(file=io.BytesIO(mp3))
        arr = pygame.sndarray.array(snd)
        freq = pygame.mixer.get_init()[0]
        x = (arr.mean(axis=1) if arr.ndim == 2 else arr).astype(np.float32)
        n = int(len(x) * 16000 / freq)
        if n <= 0:
            return None
        y = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
        return np.clip(y, -32768, 32767).astype(np.int16)
    except Exception as e:
        if not _decode_warned:
            _decode_warned = True
            _slog.warn("cannot decode MP3 for the AEC reference; continuing without one",
                       err=f"{type(e).__name__}: {e}")
        return None


# ── Offline voice ───────────────────────────────────────────────────────────
# 2026-11-15: the first live desk run was SILENT for its whole length. Microsoft's
# endpoint answered every edge_tts request with HTTP 403 (edge-tts 7.2.8 was out
# of date), each segment was "skipped (unsynthesisable)", and the turn carried on
# as if it had been spoken. A voice assistant with no voice must not be a log
# line. When the cloud voice fails, the same sentence is synthesised on this
# machine: by modules/kokoro_tts, which is loaded for it then, or else by the
# Windows speech engine (SAPI) — worse voice, but audible — and the reason is
# printed once per outage, loudly.
_SAPI_RATE_HZ = 22050
_offline_warned = False
_offline_lock = threading.Lock()


def _sapi_wav(text: str) -> bytes:
    """Windows SAPI → WAV bytes, in memory. Raises if SAPI is unavailable."""
    import wave
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    try:
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        stream = win32com.client.Dispatch("SAPI.SpMemoryStream")
        fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
        fmt.Type = 22                                # SAFT22kHz16BitMono
        stream.Format = fmt
        try:                                         # a British voice if one is installed
            voices = voice.GetVoices()
            for i in range(voices.Count):
                desc = voices.Item(i).GetDescription()
                if "Great Britain" in desc or "United Kingdom" in desc or "George" in desc:
                    voice.Voice = voices.Item(i)
                    break
        except Exception:  # noqa: BLE001 -- the default voice is fine
            pass
        voice.AudioOutputStream = stream
        voice.Speak(text, 0)
        pcm = bytes(stream.GetData())
    finally:
        pythoncom.CoUninitialize()
    if not pcm:
        raise RuntimeError("SAPI returned no audio")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SAPI_RATE_HZ)
        w.writeframes(pcm)
    return out.getvalue()


class _SapiChosen(Exception):
    """JARVIS_TTS_ENGINE=sapi: no outage, he is meant to sound like this."""


def _offline_wav(text: str) -> bytes:
    with _offline_lock:                              # one SAPI synthesis at a time
        return _sapi_wav(text)


def _note_offline_voice(err: Exception, local: bool = False) -> None:
    global _offline_warned
    if _offline_warned:
        return
    _offline_warned = True
    print(f"[SPEAKER] ❌ CLOUD VOICE UNAVAILABLE ({type(err).__name__}: {str(err)[:90]}). "
          f"Speaking with the {'local Kokoro' if local else 'offline Windows'} voice instead. If this is HTTP 403, "
          f"edge-tts is out of date: venv\\Scripts\\python.exe -m pip install -U edge-tts",
          flush=True)
    _slog.warn("cloud voice unavailable; offline voice in use",
               err=f"{type(err).__name__}: {str(err)[:200]}")


def _note_cloud_voice_ok() -> None:
    global _offline_warned
    if _offline_warned:
        _offline_warned = False
        print("[SPEAKER] ✅ Cloud voice is answering again.", flush=True)


# ── Own-voice map for barge-in ─────────────────────────────────────────────
# WP-4.8 run 004205: the stop spotter heard him through the microphone, took his
# own "Sir" for "silence" and cut him off. barge_in.OwnVoice scans each clip with
# the same grammar. It needs two facts only this module has: the clip as soon as
# it is decoded, and the moment it starts to play.
_own_voice = None


def set_own_voice(listener) -> None:
    """`listener` gets clip_ready(clip, text) and clip_started(clip, monotonic_t), and
    clip_grew(clip, text, done) for a clip that plays while it arrives. None detaches it.
    The first clip_started of an utterance is also what the wake tail counts from (D8)."""
    global _own_voice
    _own_voice = listener


def _tell_own_voice(method: str, *args) -> None:
    """Report to the own-voice map. A fault there never costs speech."""
    listener = _own_voice
    if listener is None:
        return
    try:
        getattr(listener, method)(*args)
    except Exception as e:  # noqa: BLE001
        _slog.warn("own-voice map failed", step=method, err=f"{type(e).__name__}: {e}")


# ── When he was last audible ───────────────────────────────────────────────
# WP-4.8 run 004205: a capture that opened right after a barge-in recorded the end
# of his own line, and the turn ended on an empty transcript. The recorder asks this
# before it takes a sound for Kaustav's.
_QUIET_PCM = 300                  # int16 peak; under it is the silence a clip ends in
_voiced_t = float("-inf")         # time.monotonic() when his voice last played


def quiet_for() -> float:
    """Seconds since his voice was last playing; inf before his first word."""
    return max(0.0, time.monotonic() - _voiced_t)


# ── Wake acknowledgement, from memory ──────────────────────────────────────
# WP-4.8 run 214046: "Yes, sir?" was synthesised by the cloud voice on EVERY
# wake, and capture only opens once it has played, so whatever he said in the
# synthesis wait was lost. These fixed lines are synthesised once (at boot, by
# `prewarm_phrases`) and replayed from memory afterwards. Only a clip in the voice
# he is meant to have is kept: a stand-in made during an outage is not frozen in.
CACHED_PHRASES = ("Yes, sir?", "Yes, Madam?")
_PHRASE_CACHE: dict = {}


def phrase_cached(text: str) -> bool:
    """True when `text` would play from memory. Keyed on the text alone: the
    acknowledgement keeps the prosody it was cached with whatever the mood."""
    return text in _PHRASE_CACHE


async def prewarm_phrases(phrases=CACHED_PHRASES) -> int:
    """Synthesise the wake acknowledgements once. Returns how many are cached.
    Never raises: a failed prewarm only means the first wake waits as before."""
    await kokoro_tts.voice.settled()      # in the voice that will say the rest
    pitch, rate = _emotion_baseline()
    n = 0
    for text in phrases:
        try:
            await _synth_clip(text, pitch, rate)
        except Exception as e:  # noqa: BLE001
            _slog.warn("phrase prewarm failed", text=text, err=f"{type(e).__name__}: {e}")
        if text in _PHRASE_CACHE:
            n += 1
    print(f"[SPEAKER] wake acknowledgements cached: {n}/{len(phrases)}", flush=True)
    return n


async def _synth_clip(text: str, pitch: str, rate: str, timed: bool = False) -> _Clip:
    """`timed` = this is a voice turn's first clip: record tts_net_ms, its two parts, and
    tts_decode_ms."""
    if text in CACHED_PHRASES:
        hit = _PHRASE_CACHE.get(text)
        if hit is not None and hit.local == kokoro_tts.voice.wanted():
            _tell_own_voice("clip_ready", hit, text)
            return hit
    clip = await _synth_clip_uncached(text, pitch, rate, timed)
    if getattr(clip, "live", None) is not None:
        return clip                       # _pump_live reports it as it grows
    if text in CACHED_PHRASES and (clip.fmt == "mp3" or (clip.local and kokoro_tts.voice.wanted())):
        _PHRASE_CACHE[text] = clip
    _tell_own_voice("clip_ready", clip, text)
    return clip


async def _synth_local(text: str, rate: str, timed: bool) -> _Clip:
    """The clip from modules/kokoro_tts. It is complete, and goes the way a cloud clip goes
    that came whole: decoded once by the mixer that plays it, before it plays."""
    ms = _turn_timing.stopwatch()
    wav = kokoro_tts.join([await kokoro_tts.voice.say(part, rate)
                           for part in _split_long(text, kokoro_tts.MAX_CHARS)])
    dec_ms = _turn_timing.stopwatch()
    pcm = await asyncio.to_thread(_decode_pcm16k, wav)
    if timed:
        _turn_timing.note_step("tts_decode_ms", dec_ms(), first_only=True)
        _tts_log.info(f"kokoro {kokoro_tts.voice.name}", first_clip=f"{ms():.0f}ms")
    return _Clip(wav, pcm, max((len(wav) - 44) / (2.0 * kokoro_tts.RATE), 0.001), "wav", local=True)


async def _stand_in(text: str, rate: str, timed: bool, lost_s: float) -> Optional[_Clip]:
    """The cloud voice failed after `lost_s`: the clip from the local voice, or None."""
    try:
        if await kokoro_tts.voice.stand_in(lost_s):
            return await _synth_local(text, rate, timed)
    except Exception as e:  # noqa: BLE001 -- the Windows voice says it
        _slog.warn("local voice failed; the Windows voice goes on", err=type(e).__name__)
    return None


async def _synth_clip_uncached(text: str, pitch: str, rate: str, timed: bool = False) -> _Clip:
    line = _line_voice.get()
    tried = line["local"] if line is not None else kokoro_tts.voice.leads()
    if tried:
        try:
            return await _synth_local(text, rate, timed)
        except Exception as e:  # noqa: BLE001 -- the cloud voice says it
            if line is not None:
                line["local"] = False
            _slog.warn("local voice failed; the cloud voice goes on", err=type(e).__name__)
    fmt = "mp3"
    split: dict = {}
    _net_split.set(split)

    def _note_net(ms: float) -> None:
        _turn_timing.note_step("tts_net_ms", ms, first_only=True)
        for part, part_ms in split.items():
            _turn_timing.note_step("tts_" + part, part_ms, first_only=True)

    _net_ms = _turn_timing.stopwatch()
    try:
        if kokoro_tts.engine() == "sapi":
            raise _SapiChosen()
        live, audio = await _fetch(text, pitch, rate)
        if line is not None:
            line["local"] = False
        if live is not None:
            if timed:
                _note_net(live.net_ms)
                _turn_timing.note_step("tts_decode_ms", live.dec_ms, first_only=True)
            return live.clip
        _note_cloud_voice_ok()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        if not (tried or isinstance(e, _SapiChosen)):
            lost_ms = _net_ms()
            mine = await _stand_in(text, rate, timed, lost_ms / 1000.0)
            if line is not None:
                line["local"] = mine is not None
            if mine is not None:
                if timed:
                    _note_net(lost_ms)
                _note_offline_voice(e, True)
                return mine
        # Raises too when there is no offline voice either; the caller then
        # reports the segment as skipped, as before.
        audio = await asyncio.to_thread(_offline_wav, text)
        fmt = "wav"
        if not isinstance(e, _SapiChosen):
            _note_offline_voice(e)
    if timed:
        _note_net(_net_ms())
    # The decode stays BEFORE playback: the AEC reference must hold the clip's
    # PCM from its first sample, or barge-in hears his opening syllable as a
    # stranger's voice. Only its cost is measured here.
    _dec_ms = _turn_timing.stopwatch()
    pcm = await asyncio.to_thread(_decode_pcm16k, audio)
    if timed:
        _turn_timing.note_step("tts_decode_ms", _dec_ms(), first_only=True)
    if pcm is not None:
        dur = len(pcm) / 16000.0
    elif fmt == "wav":
        dur = len(audio) / (_SAPI_RATE_HZ * 2.0)
    else:
        dur = len(audio) / _MP3_BYTES_PER_S
    return _Clip(audio, pcm, max(dur, 0.001), fmt)


async def _fetch(text: str, pitch: str, rate: str):
    """(live, None) once the first piece can play, or (None, mp3) if it came whole."""
    live = _new_live(text)
    if live is None:
        return None, await _synth_mp3(text, pitch, rate)

    async def _reporting():
        _live_sink.set(live)              # this task's own context
        return await _synth_mp3(text, pitch, rate)

    fetch = asyncio.ensure_future(_reporting())
    fetch.add_done_callback(lambda _t: live.more.set())
    live.task = asyncio.ensure_future(_pump_live(live, fetch, text))
    ready = asyncio.ensure_future(live.ready.wait())
    try:
        await asyncio.wait({ready, live.task}, return_when=asyncio.FIRST_COMPLETED)
        if live.clip is not None:
            return live, None
        await live.task
        return None, await fetch
    except asyncio.CancelledError:
        live.task.cancel()
        fetch.cancel()
        await asyncio.gather(live.task, fetch, return_exceptions=True)
        raise
    finally:
        ready.cancel()


def _mark_first_audio(u: "_Utterance", t: float) -> None:
    """Stamp the first moment audio plays and fire the caller's callback exactly once.
    A callback fault never reaches playback."""
    if u.first_audio_t is not None:
        return
    u.first_audio_t = t
    cb = u.on_first_audio
    if cb is None:
        return
    try:
        cb()
    except Exception as e:  # noqa: BLE001
        _slog.warn("on_first_audio callback failed", err=f"{type(e).__name__}: {e}")


def _play_clip_blocking(clip: _Clip, u: "_Utterance") -> bool:
    """Runs on the `tts-play` thread. True = played to the end, False = stopped."""
    global _voiced_t
    out = _get_output()
    if u.stopped():
        return False
    live = getattr(clip, "live", None)
    if live is not None and not (live.done and clip.mp3):     # no mp3: it broke off
        return _play_live_blocking(clip, live, u, out)
    out.start(clip)                       # complete: a clip that arrived in time plays whole
    t0 = time.monotonic()
    _tell_own_voice("clip_started", clip, t0)
    _mark_first_audio(u, t0)
    pushed = 0
    n = len(clip.pcm) if clip.pcm is not None else 0
    while True:
        if u.stopped():
            try:
                out.stop()
            except Exception:
                pass
            return False
        elapsed = time.monotonic() - t0
        u.cur_frac = min(1.0, elapsed / clip.duration)
        if n:
            target = min(n, int(elapsed * 16000))
            if target > pushed:
                chunk = clip.pcm[pushed:target]
                push_reference_pcm(chunk)
                if max(chunk) > _QUIET_PCM:
                    _voiced_t = time.monotonic()
                pushed = target
                if _meter.due():          # after the AEC has it
                    _meter.offer(u.id, clip.pcm[max(0, target - speech_level.WINDOW):target])
        else:
            _voiced_t = time.monotonic()      # no PCM to judge, so all of it counts
        if not out.busy():
            break
        time.sleep(_POLL_S)
    if n and pushed < n:
        push_reference_pcm(clip.pcm[pushed:n])
    u.cur_frac = 1.0
    return True


def _play_live_blocking(clip: _Clip, live: _LiveAudio, u: "_Utterance", out) -> bool:
    """_play_clip_blocking for a clip that is still arriving. The AEC reference is not fed
    here but by _LiveAudio.take, so a stall of this thread cannot make it late."""
    global _voiced_t
    out.start_live(live)
    t0 = time.monotonic()
    _tell_own_voice("clip_started", clip, t0)
    _mark_first_audio(u, t0)
    dry = seen = 0
    while True:
        if u.stopped():
            live.closed = True
            try:
                out.stop()                # SDL asks for nothing more once this returns
            except Exception:
                pass
            _cut_reference()
            _voiced_t = min(_voiced_t, time.monotonic())
            return False
        taken = live.taken
        u.cur_frac = min(1.0, taken / live.freq / clip.duration)
        if taken > seen and live.dry > dry:
            # he paused for the network and goes on: his next words play that much
            # later. Told once per pause, because the map keeps only a few clips.
            dry = live.dry
            _tell_own_voice("clip_started", clip, t0 + dry / live.freq)
        seen = taken
        if _meter.due():
            _meter.offer(u.id, pull_reference_pcm(speech_level.WINDOW))
        if not out.busy():
            break
        time.sleep(_POLL_S)
    if live.dry or live.stall:
        _slog.info("speech paused", network_ms=round(live.dry * 1000 / live.freq),
                   stall_ms=round(live.stall * 1000))
    u.cur_frac = 1.0
    return True


async def _interruptible(aw, u: "_Utterance"):
    """Await `aw`, but raise _Interrupted the moment stop_audio() fires."""
    if u.stopped():
        if asyncio.iscoroutine(aw):
            aw.close()
        raise _Interrupted()
    t = asyncio.ensure_future(aw)
    s = asyncio.ensure_future(u.stop_evt.wait())
    try:
        await asyncio.wait({t, s}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        t.cancel()
        s.cancel()
        raise
    s.cancel()
    if t.done():
        return t.result()
    t.cancel()
    raise _Interrupted()


async def _run_pieces(u: "_Utterance", pieces) -> None:
    """Synthesise sentence N+1 while N plays; abandon everything on a stop."""
    loop = asyncio.get_running_loop()
    slots = asyncio.Semaphore(2)          # the one playing + one prefetched
    q: asyncio.Queue = asyncio.Queue()
    synth_tasks: list = []
    first_synth = [True]
    line = {"local": kokoro_tts.voice.leads()}
    _line_voice.set(line)                 # before the tasks below, which copy it

    def spawn(item: _Item):
        first = first_synth[0]
        aw = _synth_clip(item.text, item.pitch, item.rate, timed=first)
        if first:
            # A voice turn's tts_synth_ms: the first clip's synthesis. A no-op
            # outside a turn (turn_timing drops it). The pre-pad tone plays
            # during that synthesis instead of after it.
            first_synth[0] = False
            _prepad_step("begin_prepad")
            aw = _turn_timing.timed(aw, "tts_synth_ms")
        t = asyncio.ensure_future(aw)
        synth_tasks.append(t)
        return t

    async def producer():
        pitch, rate = _emotion_baseline()
        try:
            async for piece in pieces:
                for seg in _TAG_RE.split(piece):
                    seg = seg.strip()
                    if not seg:
                        continue
                    if seg.startswith('[') and seg.endswith(']'):
                        tag = seg[1:-1].lower()
                        if tag.startswith('pause:'):
                            try:
                                q.put_nowait(("pause", int(tag.split(':')[1])))
                            except ValueError:
                                pass
                        elif tag == "sigh":
                            await slots.acquire()
                            item = _Item("Haaaah.", "-15Hz", "-20%", counted=False)
                            q.put_nowait(("speech", item, spawn(item)))
                        elif tag.startswith('pitch:') or tag.startswith('rate:'):
                            val = seg[1:-1].split(':', 1)[1].strip()   # keep case: "Hz" must stay "Hz"
                            if not val.startswith('+') and not val.startswith('-'):
                                val = '+' + val
                            if tag.startswith('pitch:'):
                                pitch = val
                            else:
                                rate = val
                        continue
                    for sent in _SENT_RE.split(seg):
                        sent = sent.strip()
                        if len(sent.strip(' ,.-!?')) < 2:
                            continue
                        parts = _split_first_clause(sent) if u.first_split else [sent]
                        u.first_split = False
                        if line["local"]:
                            parts = [p for part in parts
                                     for p in _split_long(part, kokoro_tts.MAX_CHARS)]
                        for part in parts:
                            await slots.acquire()
                            item = _Item(part, pitch, rate)
                            q.put_nowait(("speech", item, spawn(item)))
        finally:
            q.put_nowait(None)

    prod = asyncio.ensure_future(producer())
    try:
        while True:
            entry = await _interruptible(q.get(), u)
            if entry is None:
                break
            if entry[0] == "pause":
                try:
                    await asyncio.wait_for(u.stop_evt.wait(), entry[1] / 1000.0)
                except asyncio.TimeoutError:
                    pass
                if u.stopped():
                    raise _Interrupted()
                continue
            _, item, task = entry
            if not task.done():
                _prepad_step("begin_prepad")          # the next sentence is late as well
            try:
                clip = await _interruptible(task, u)
            except _Interrupted:
                raise
            except Exception as e:
                print(f"[SPEAKER WARNING] Segment skipped (unsynthesisable): "
                      f"'{item.text[:40]}' ({type(e).__name__})")
                slots.release()
                continue
            if u.stopped():
                raise _Interrupted()
            if item.counted:
                u.cur_text, u.cur_len, u.cur_frac = item.text, len(item.text), 0.0
                _publish(Ev.SPEECH_SENTENCE, u, text=item.text, index=u.index)
                u.index += 1
            else:
                u.cur_text, u.cur_len, u.cur_frac = "", 0, 0.0
            ok = await loop.run_in_executor(_PLAY_POOL, _play_clip_blocking, clip, u)
            if not ok:
                raise _Interrupted()
            if item.counted:
                u.done_chars += len(item.text)
                u.spoken.append(item.text)
            u.cur_text, u.cur_len, u.cur_frac = "", 0, 0.0
            slots.release()
    except _Interrupted:
        pass
    finally:
        _prepad_step("end_prepad")                    # stopped, or the voice never came
        _line_voice.set(None)
        prod.cancel()
        downloads = []
        for t in synth_tasks:
            if not t.done():
                t.cancel()
            elif not t.cancelled() and t.exception() is None:
                downloads.append(_drop_live(t.result()))
        await asyncio.gather(prod, *synth_tasks, *(d for d in downloads if d is not None),
                             return_exceptions=True)


async def _speak_cloud(text):
    """Edge TTS through the in-memory engine (WP-2.4)."""
    if USE_LEGACY_PIPELINE:
        return await _speak_cloud_legacy(text)
    u = _active if _active is not None else _Utterance(uuid.uuid4().hex[:12], _generation, Priority.USER)

    async def _one():
        yield text

    await _run_pieces(u, _one())


async def _speak_local(text):
    """Phase 8: Synthesize speech using local Piper TTS → pygame playback."""
    unique_id = uuid.uuid4().hex[:6]
    segments = re.split(r'(\[.*?\])', text)
    
    tts = _get_local_tts()
    
    for i, segment in enumerate(segments):
        if stop_speaking_flag.is_set():
            break
            
        segment = segment.strip()
        if not segment:
            continue
            
        # Handle control tags
        if segment.startswith('[') and segment.endswith(']'):
            tag = segment[1:-1].lower()
            if tag.startswith('pause:'):
                try:
                    ms = int(tag.split(':')[1])
                    await asyncio.sleep(ms / 1000.0)
                except ValueError:
                    pass
            elif tag == "sigh":
                # Local TTS doesn't support expressive sighs — use a brief pause instead
                await asyncio.sleep(0.5)
            # pitch/rate tags are ignored for Piper (single-voice model)
            continue
        
        # Synthesize text to WAV via BytesIO buffer
        audio_file = f"temp_local_{unique_id}_{i}.wav"
        try:
            buf = io.BytesIO()
            with wave.open(buf, 'wb') as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(tts.sample_rate)
                for chunk in tts.voice.synthesize(segment):
                    wav_file.writeframes(chunk.audio_int16_bytes)
            
            # Write buffer to temp file for pygame (pygame can't play BytesIO directly)
            buf.seek(0)
            with open(audio_file, 'wb') as f:
                f.write(buf.read())
            
            await asyncio.to_thread(_play_audio, audio_file)
        except Exception as e:
            print(f"[LOCAL TTS] Synthesis error: {e}. Falling back to cloud TTS for this segment.")
            # Fallback: use Edge TTS for this one segment
            fallback_file = f"temp_speech_{unique_id}_{i}.mp3"
            try:
                communicate = edge_tts.Communicate(segment, VOICE)
                await communicate.save(fallback_file)
                await asyncio.to_thread(_play_audio, fallback_file)
            except Exception as e2:
                print(f"[SPEAKER] Both local and cloud TTS failed: {e2}")

async def _speak_cloud_legacy(text):
    """Pre-WP-2.4 Edge TTS synthesis through temp mp3 files (USE_LEGACY_PIPELINE)."""
    unique_id = uuid.uuid4().hex[:6]
    
    # --- FIX: Audio Clipping ---
    # Prepend a comma to force a tiny ~200ms silence at the start of the audio file.
    text = ", " + text
    
    segments = re.split(r'(\[.*?\])', text)

    # §3.5: start from the emotion-driven baseline (inline tags still override).
    current_pitch, current_rate = _emotion_baseline()

    for i, segment in enumerate(segments):
        if stop_speaking_flag.is_set():
            break 
            
        segment = segment.strip()
        if not segment:
            continue
            
        if segment.startswith('[') and segment.endswith(']'):
            tag = segment[1:-1].lower()
            
            if tag.startswith('pause:'):
                try:
                    ms = int(tag.split(':')[1])
                    await asyncio.sleep(ms / 1000.0)
                except ValueError:
                    pass
                    
            elif tag == "sigh":
                audio_file = f"temp_sigh_{unique_id}_{i}.mp3"
                comm = edge_tts.Communicate("Haaaah.", VOICE, rate="-20%", pitch="-15Hz")
                await comm.save(audio_file)
                await asyncio.to_thread(_play_audio, audio_file)
                
            elif tag.startswith('pitch:'):
                val = tag.split(':')[1]
                if not val.startswith('+') and not val.startswith('-'):
                    val = '+' + val
                current_pitch = val
                
            elif tag.startswith('rate:'):
                val = tag.split(':')[1]
                if not val.startswith('+') and not val.startswith('-'):
                    val = '+' + val
                current_rate = val
        
        else:
            # Skip segments that are too short for TTS (e.g. lone punctuation from the clipping fix)
            if len(segment.strip(' ,.-!?')) < 2:
                continue
                
            audio_file = f"temp_speech_{unique_id}_{i}.mp3"
            try:
                communicate = edge_tts.Communicate(segment, VOICE, rate=current_rate, pitch=current_pitch)
                await communicate.save(audio_file)
            except Exception as e:
                print(f"[SPEAKER WARNING] TTS synthesis failed for segment, retrying with defaults: {e}")
                try:
                    communicate = edge_tts.Communicate(segment, VOICE)
                    await communicate.save(audio_file)
                except Exception as e2:
                    print(f"[SPEAKER WARNING] Segment skipped (unsynthesizable): '{segment[:40]}'")
                    continue
                
            await asyncio.to_thread(_play_audio, audio_file)

def _play_audio(audio_file):
    try:
        pygame.mixer.music.load(audio_file)
        pygame.mixer.music.play()
        _tell_own_voice("clip_started", None, time.monotonic())   # barge_in D8: he is audible
        
        while pygame.mixer.music.get_busy():
            if stop_speaking_flag.is_set():
                pygame.mixer.music.stop()
                break
            pygame.time.Clock().tick(10)
            
    except Exception as e:
        print(f"[SPEAKER] Audio playback error: {e}")
    finally:
        try:
            # Force Windows to release the file lock
            pygame.mixer.music.unload()
        except AttributeError:
            pass # Failsafe for older Pygame versions
            
        # Give the OS a breather to process the unlock
        time.sleep(0.05)
        
        if os.path.exists(audio_file):
            for _ in range(5): # Retry up to 5 times (0.5 seconds)
                try:
                    os.remove(audio_file)
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                print(f"[SPEAKER DEBUG] Could not delete {audio_file} after retries. File locked.")