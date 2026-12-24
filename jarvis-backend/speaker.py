import edge_tts
import pygame
import asyncio
import os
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
from typing import AsyncIterator, Optional

from modules import reasoning_guard, speech_sanitizer
from modules import turn_timing as _turn_timing
from modules.contracts import Ev, JarvisEvent, Priority, Source, SpeechPayload, LevelPayload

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


def push_reference_pcm(samples) -> None:
    """Playback feeds the int16 mono @16k PCM it is sending to the speakers."""
    try:
        with _ref_lock:
            _ref_buffer.extend(int(s) for s in samples)
    except Exception:
        pass


def pull_reference_pcm(n: int):
    """AEC pulls the n most-recent reference samples (int16 list), newest last."""
    with _ref_lock:
        if not _ref_buffer:
            return [0] * n
        buf = list(_ref_buffer)
    if len(buf) >= n:
        return buf[-n:]
    return [0] * (n - len(buf)) + buf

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

_generation = 0
_gen_lock = threading.Lock()
_active: Optional["_Utterance"] = None
_last_stop_reason = "voice"
_lock_loop = None
_PLAY_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-play")
_POLL_S = 0.010
_LEVEL_EVERY_S = 0.05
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
    mp3: bytes             # encoded audio; MP3 from edge_tts, WAV from the offline voice
    pcm: object            # int16 mono @16 kHz (numpy array / sequence) or None
    duration: float
    fmt: str = "mp3"       # pygame namehint for `mp3`: "mp3" | "wav"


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
    # `jarvis_tts_prepad_ms` first. Pure digital silence would not do it: the
    # mixer already sends that, and it is exactly what puts the speaker to sleep.
    _PREPAD_IDLE_S = 2.0

    def __init__(self) -> None:
        self._last_audio = 0.0          # time.monotonic() when speech last played
        self._prepad_end = 0.0          # when a tone begin_prepad started ends; 0 = none

    def _prepad_ms(self) -> int:
        try:
            from modules.config import get_settings
            return int(get_settings().jarvis_tts_prepad_ms)
        except Exception:  # noqa: BLE001
            return 150

    def _idle(self, now: float) -> bool:
        return now - self._last_audio >= self._PREPAD_IDLE_S

    def _play_tone(self, ms: int) -> bool:
        """Start the sub-audible tone without waiting for it. False if it cannot play."""
        try:
            import numpy as np
            freq, size, channels = pygame.mixer.get_init()
            if abs(size) != 16:
                return False
            n = int(freq * ms / 1000)
            tone = (np.sin(2 * np.pi * 30.0 * np.arange(n) / freq) * 40).astype(np.int16)   # ~-58 dBFS, 30 Hz
            buf = np.repeat(tone[:, None], channels, axis=1).tobytes()
            pygame.mixer.find_channel(True).play(pygame.mixer.Sound(buffer=buf))
            return True
        except Exception as e:  # noqa: BLE001 -- a failed pre-pad must never cost the sentence
            _slog.warn("speaker pre-pad failed", err=f"{type(e).__name__}: {e}")
            return False

    def begin_prepad(self) -> None:
        """Wake a sleeping speaker while the first clip is still synthesising.

        WP-4.8 run 000541: the tone played only once the clip was ready, then
        slept its 150 ms before the first word. first_audio - first_sentence -
        tts_synth was 151-152 ms on every stream turn. Started here it plays
        inside the synthesis, and start() waits only for what is left of it.
        Never blocks; called from the event loop.
        """
        ms = self._prepad_ms()
        if ms <= 0 or not pygame.mixer.get_init():
            return
        now = time.monotonic()
        if not self._idle(now):
            return                      # he was just talking: the speaker is awake
        if self._play_tone(ms):
            self._prepad_end = now + ms / 1000.0

    def _prepad(self) -> None:
        early, self._prepad_end = self._prepad_end, 0.0
        now = time.monotonic()
        if early and now - early < self._PREPAD_IDLE_S:
            # begin_prepad already woke it: wait out only the rest of that tone,
            # which is nothing once synthesis took longer than the tone.
            if early > now:
                time.sleep(early - now)
            return
        ms = self._prepad_ms()
        if ms <= 0 or not pygame.mixer.get_init():
            return
        if not self._idle(now):
            return                      # he was just talking: the speaker is awake
        if self._play_tone(ms):
            time.sleep(ms / 1000.0)

    def start(self, clip: _Clip) -> None:
        self._prepad()
        pygame.mixer.music.load(io.BytesIO(clip.mp3), getattr(clip, "fmt", "mp3"))
        pygame.mixer.music.play()
        self._last_audio = time.monotonic()

    def busy(self) -> bool:
        playing = bool(pygame.mixer.music.get_busy())
        if playing:
            self._last_audio = time.monotonic()
        return playing

    def stop(self) -> None:
        if pygame.mixer.get_init():
            pygame.mixer.music.stop()

    def play_effect(self, sound) -> None:
        ch = pygame.mixer.find_channel(True)
        ch.play(sound)


_output = _PygameOutput()


def _get_output():
    return _output


def _begin_prepad() -> None:
    """Wake a sleeping speaker while the first clip synthesises (begin_prepad).
    An output without it (a test fake) is left alone; a fault never costs speech."""
    try:
        fn = getattr(_get_output(), "begin_prepad", None)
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


def _publish_level(u: "_Utterance", samples) -> None:
    bus = _bus()
    if bus is None:
        return
    try:
        import numpy as np
        a = np.asarray(samples, dtype=np.float32) / 32768.0
        if a.size == 0:
            return
        rms = min(1.0, float(np.sqrt(np.mean(a * a))))
        peak = min(1.0, float(np.max(np.abs(a))))
        bus.publish_threadsafe(JarvisEvent(
            type=Ev.SPEECH_LEVEL, source=Source.VOICE, priority=Priority.AMBIENT, corr=u.id,
            payload=LevelPayload(rms=rms, peak=peak).model_dump(mode="json")))
    except Exception:
        pass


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
    _publish(Ev.SPEECH_START, u, text=text)
    return u


async def _end_utterance(u: "_Utterance") -> None:
    global _active, is_system_speaking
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


async def _synth_mp3(text: str, pitch: str, rate: str) -> bytes:
    """edge_tts → MP3 bytes, entirely in memory."""
    async def _once(**kw) -> bytes:
        buf = bytearray()
        async for ch in edge_tts.Communicate(text, VOICE, **kw).stream():
            if ch.get("type") == "audio":
                buf.extend(ch["data"])
        if not buf:
            raise RuntimeError("edge_tts returned no audio")
        return bytes(buf)

    try:
        return await _once(rate=rate, pitch=pitch)
    except Exception as e:
        print(f"[SPEAKER WARNING] TTS synthesis failed for segment, retrying with defaults: {e}")
        return await _once()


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
# line. When the cloud voice fails, the same sentence is synthesised by the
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


def _offline_wav(text: str) -> bytes:
    with _offline_lock:                              # one SAPI synthesis at a time
        return _sapi_wav(text)


def _note_offline_voice(err: Exception) -> None:
    global _offline_warned
    if _offline_warned:
        return
    _offline_warned = True
    print(f"[SPEAKER] ❌ CLOUD VOICE UNAVAILABLE ({type(err).__name__}: {str(err)[:90]}). "
          f"Speaking with the offline Windows voice instead. If this is HTTP 403, "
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
    """`listener` gets clip_ready(clip, text) and clip_started(clip, monotonic_t).
    None detaches it."""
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
    return time.monotonic() - _voiced_t


# ── Wake acknowledgement, from memory ──────────────────────────────────────
# WP-4.8 run 214046: "Yes, sir?" was synthesised by the cloud voice on EVERY
# wake, and capture only opens once it has played, so whatever he said in the
# synthesis wait was lost. These fixed lines are synthesised once (at boot, by
# `prewarm_phrases`) and replayed from memory afterwards. Only a CLOUD clip is
# kept: an offline-voice stand-in made during an outage is not frozen in.
CACHED_PHRASES = ("Yes, sir?", "Yes, Madam?")
_PHRASE_CACHE: dict = {}


def phrase_cached(text: str) -> bool:
    """True when `text` would play from memory. Keyed on the text alone: the
    acknowledgement keeps the prosody it was cached with whatever the mood."""
    return text in _PHRASE_CACHE


async def prewarm_phrases(phrases=CACHED_PHRASES) -> int:
    """Synthesise the wake acknowledgements once. Returns how many are cached.
    Never raises: a failed prewarm only means the first wake waits as before."""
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
    """`timed` = this is a voice turn's first clip: record tts_net_ms / tts_decode_ms."""
    if text in CACHED_PHRASES:
        hit = _PHRASE_CACHE.get(text)
        if hit is not None:
            _tell_own_voice("clip_ready", hit, text)
            return hit
    clip = await _synth_clip_uncached(text, pitch, rate, timed)
    if text in CACHED_PHRASES and clip.fmt == "mp3":
        _PHRASE_CACHE[text] = clip
    _tell_own_voice("clip_ready", clip, text)
    return clip


async def _synth_clip_uncached(text: str, pitch: str, rate: str, timed: bool = False) -> _Clip:
    fmt = "mp3"
    _net_ms = _turn_timing.stopwatch()
    try:
        audio = await _synth_mp3(text, pitch, rate)
        _note_cloud_voice_ok()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        # Raises too when there is no offline voice either; the caller then
        # reports the segment as skipped, as before.
        audio = await asyncio.to_thread(_offline_wav, text)
        fmt = "wav"
        _note_offline_voice(e)
    if timed:
        _turn_timing.note_step("tts_net_ms", _net_ms(), first_only=True)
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
    out.start(clip)
    t0 = time.monotonic()
    _tell_own_voice("clip_started", clip, t0)
    _mark_first_audio(u, t0)
    pushed = 0
    last_level = 0.0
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
                if elapsed - last_level >= _LEVEL_EVERY_S:
                    last_level = elapsed
                    _publish_level(u, chunk)
                pushed = target
        else:
            _voiced_t = time.monotonic()      # no PCM to judge, so all of it counts
        if not out.busy():
            break
        time.sleep(_POLL_S)
    if n and pushed < n:
        push_reference_pcm(clip.pcm[pushed:n])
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

    def spawn(item: _Item):
        first = first_synth[0]
        aw = _synth_clip(item.text, item.pitch, item.rate, timed=first)
        if first:
            # A voice turn's tts_synth_ms: the first clip's synthesis. A no-op
            # outside a turn (turn_timing drops it). The pre-pad tone plays
            # during that synthesis instead of after it.
            first_synth[0] = False
            _begin_prepad()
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
        prod.cancel()
        for t in synth_tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(prod, *synth_tasks, return_exceptions=True)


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