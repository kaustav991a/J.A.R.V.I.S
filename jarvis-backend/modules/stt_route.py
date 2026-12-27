"""One transcription rule for both microphones.

Live-gate finding F-38. Cloud STT was the only transcriber in this build
(`USE_LOCAL_STT = False` in `wakeword.py` and `recorder.py` alike), so when the
machine lost DNS mid-session — `[BRIDGE] link down ([Errno 11001] getaddrinfo
failed)`, weather and calendar failing alongside it — every spoken word became
`[STT] Heard: ''`. The owner said "hello jarvis" repeatedly to a system that
could not hear him and could not tell him why. Since M1B.3 the local model is
`modules/whisper_stt.py` on the graphics card: 0.5 s for a sentence. After it
comes the small offline Vosk model.

**The fallback fires on a NETWORK failure and not on a rejected utterance.**
That distinction is the whole design:

  * cloud timed out / refused / could not be reached → the audio was never
    judged, so ask the local model. This is the outage case.
  * cloud answered "I could not understand that" (`UnknownValueError`) → the
    audio WAS judged, by the better model, and found unintelligible. A second
    opinion on audio the big model rejected is where whisper hallucinates —
    "Thank you." on silence is its signature failure — and this text can approve
    a CONFIRM-tier action or wake an admin session. A guess is not worth that.
    The same goes for the local model: when it found no speech, Vosk is not asked.

`JARVIS_STT_ENGINE=whisper` turns the order round: the local model first, the
cloud when it is not there. `google` leaves the local model out.

Both doors call this, because "which other door reaches this verb" is the
question this project keeps having to ask itself late.
"""

from __future__ import annotations

import concurrent.futures
from typing import Optional

import speech_recognition as sr

from modules import whisper_stt

# Shared pool: a per-call `with ThreadPoolExecutor()` waits for the hung call on
# __exit__, defeating cloud_timeout (WP-1.8).
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="stt")

#: With the local model ready, the cloud gets this long, and more for a long clip. 95 % of 138
#: real turns were answered within 1.5 s, the slowest took 15 s.
CLOUD_PATIENCE_S, CLOUD_PATIENCE_PER_S = 2.5, 0.15

_local = None


def _get_local():
    global _local
    if _local is None:
        from modules.local_stt import get_stt
        _local = get_stt()
    return _local


def _local_transcribe(audio) -> Optional[str]:
    """None when there is no local model to ask, "" when it heard nobody speak."""
    try:
        text = _get_local().transcribe_audio_data(
            audio.get_raw_data(), sample_rate=audio.sample_rate)
        return (text or "").strip()
    except Exception as e:  # noqa: BLE001 — a dead fallback must not raise
        print(f"[STT] Local fallback unavailable: {e}", flush=True)
        return None


def _patience(audio, cloud_timeout: float) -> float:
    if not whisper_stt.server.ready():
        return cloud_timeout
    seconds = len(audio.get_raw_data()) / (2.0 * audio.sample_rate)
    return min(cloud_timeout, CLOUD_PATIENCE_S + CLOUD_PATIENCE_PER_S * seconds)


# Vosk offline leg (WP-2.3). Reuses the streaming recogniser's model path; no new
# dependency. `_vosk_factory` is injectable so harnesses never load a model.
def _default_vosk():
    from modules.streaming_stt import get_streaming_stt
    return get_streaming_stt()


_vosk_factory = _default_vosk


def _vosk_transcribe(audio) -> str:
    """One-shot final from the offline vosk recogniser; '' when unavailable. Never raises."""
    try:
        stt = _vosk_factory()
        if stt is None or not stt.is_available():
            return ""
        stt.reset()
        raw = audio.get_raw_data()
        step = 3200  # 100 ms of 16 kHz int16
        final = ""
        for i in range(0, len(raw), step):
            r = stt.accept(raw[i:i + step])
            if r.get("final"):
                final = (final + " " + r["final"]).strip()
        tail = stt.flush()
        if tail:
            final = (final + " " + tail).strip()
        stt.reset()
        return final
    except Exception as e:  # noqa: BLE001 — a dead fallback must not raise
        print(f"[STT] Vosk fallback unavailable: {e}", flush=True)
        return ""


def language() -> str:
    """JARVIS_STT_LANG. It was the library's own en-US until 2026-12-27."""
    from modules.config import STT_LANG, get_settings
    try:
        return get_settings().jarvis_stt_lang
    except Exception as e:  # noqa: BLE001 -- another broken setting must not make him deaf
        print(f"[STT] settings not readable ({type(e).__name__}): language {STT_LANG}.", flush=True)
        return STT_LANG


def transcribe_pcm(pcm: bytes, sample_rate: int = 16000, *, tag: str = "STT",
                   cloud_timeout: float = 7.0, prefer_local: bool = False) -> tuple[str, str]:
    """PCM int16 entry point (blueprint 5 WP-2.3). Never raises."""
    try:
        audio = sr.AudioData(pcm, sample_rate, 2)
        return transcribe(sr.Recognizer(), audio, cloud_timeout=cloud_timeout,
                          prefer_local=prefer_local, tag=tag)
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] transcribe_pcm failed ({type(e).__name__}: {e})", flush=True)
        return "", ""


def transcribe(recognizer, audio, *, cloud_timeout: float = 5.0,
               prefer_local: bool = False, tag: str = "STT") -> tuple[str, str]:
    """Return `(text, engine)` — engine is 'cloud', 'local' or '' on failure.

    Never raises. `UnknownValueError` comes back as `("", "cloud")`: the cloud
    was reachable and rejected the audio, which is a real answer and not an
    outage.
    """
    if prefer_local:
        return _local_transcribe(audio) or "", "local"
    local_first = whisper_stt.engine() == "whisper"
    if local_first:
        text = _local_transcribe(audio)
        if text is not None:
            return text, "local"

    future = None
    cloud_timeout = _patience(audio, cloud_timeout)
    try:
        try:
            recognizer.operation_timeout = cloud_timeout
        except Exception:  # noqa: BLE001
            pass
        future = _POOL.submit(recognizer.recognize_google, audio, language=language())
        return future.result(timeout=cloud_timeout).strip(), "cloud"
    except sr.UnknownValueError:
        # Heard, judged, rejected. Not an outage — do not guess.
        return "", "cloud"
    except concurrent.futures.TimeoutError:
        if future is not None:
            future.cancel()  # never wait on the hung call
        print(f"[{tag}] Cloud STT timed out ({cloud_timeout:.1f}s) — "
              f"falling back to the local model.", flush=True)
    except sr.RequestError as e:
        print(f"[{tag}] Cloud STT unreachable ({e}) — "
              f"falling back to the local model.", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"[{tag}] Cloud STT failed ({type(e).__name__}: {e}) — "
              f"falling back to the local model.", flush=True)

    text = None if local_first else _local_transcribe(audio)
    if text:
        print(f"[{tag}] Local STT heard: '{text}'", flush=True)
    elif text is None:
        vtext = _vosk_transcribe(audio)
        if vtext:
            print(f"[{tag}] Vosk offline STT heard: '{vtext}'", flush=True)
            return vtext, "vosk"
        print(f"[{tag}] Local STT could not make it out either — "
              f"the microphone is working, the network is not.", flush=True)
    return text or "", "local"
