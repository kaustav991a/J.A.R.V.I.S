"""config.py — one typed view of .env. New code reads settings; it never calls os.getenv."""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import BeforeValidator, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent      # every path anchors here, never on cwd


FOLLOWUP_WINDOW_MS = 14000


def _followup_ms(value: Any) -> int:
    """0..30000. A typo in .env must not cost him the boot: it gives the default."""
    try:
        return int(max(0.0, min(30000.0, float(value))))
    except (TypeError, ValueError):
        return FOLLOWUP_WINDOW_MS


STT_LANG = "en-IN"


def _stt_lang(value: Any) -> str:
    """A language tag. A typo in .env must not cost him his hearing: it gives the default."""
    tag = str(value or "").strip()
    return tag if re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", tag) else STT_LANG


TTS_ENGINES = ("auto", "kokoro", "edge", "sapi")


def _tts_engine(value: Any) -> str:
    name = str(value or "").strip().lower()
    return name if name in TTS_ENGINES else "edge"


def _kokoro_voice(value: Any) -> str:
    """A British voice of Kokoro. modules/kokoro_tts.py checks that the file has it."""
    name = str(value or "").strip().lower()
    return name if re.fullmatch(r"b[fm]_[a-z]+", name) else "bm_george"


def _kokoro_speed(value: Any) -> float:
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return 1.0
    return min(2.0, max(0.5, speed)) if speed == speed else 1.0      # a NaN is no speed


STT_ENGINES = ("auto", "google", "whisper")
WHISPER_PORT = 8178


def _stt_engine(value: Any) -> str:
    name = str(value or "").strip().lower()
    return name if name in STT_ENGINES else "auto"


def _whisper_port(value: Any) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return WHISPER_PORT
    return port if 1024 <= port <= 65535 else WHISPER_PORT


QUIET_HOURS = "00:30-08:00"


def parse_quiet(text: Any) -> "tuple[int, int] | None":
    """"00:30-08:00" as two minutes of the day. None when it is not a span of time."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    if not m:
        return None
    h1, m1, h2, m2 = map(int, m.groups())
    if h1 > 23 or h2 > 23 or m1 > 59 or m2 > 59 or (h1, m1) == (h2, m2):
        return None
    return h1 * 60 + m1, h2 * 60 + m2


def _quiet_hours(value: Any) -> str:
    """"HH:MM-HH:MM", or "off". A typo gives the default: the safe mistake is silence."""
    text = str(value if value is not None else "").strip().lower()
    if text in ("", "off", "none", "0"):
        return ""
    return text if parse_quiet(text) else QUIET_HOURS


def _whole(default: int, low: int, high: int):
    """A whole number in a range. Again a typo costs the setting, never the boot."""
    def read(value: Any) -> int:
        try:
            return min(high, max(low, int(value)))
        except (TypeError, ValueError):
            return default
    return read


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(BACKEND_DIR / ".env"), extra="ignore",
                                      case_sensitive=False)

    # server
    jarvis_host: str = "127.0.0.1"
    jarvis_port: int = 8000
    # voice — the three STT timings are accessibility floors (F-33). Do not lower the defaults.
    jarvis_stt_pause_s: float = Field(2.5, ge=1.5)
    jarvis_stt_phrase_limit_s: float = Field(30.0, ge=10.0)
    jarvis_stt_start_timeout_s: float = Field(12.0, ge=5.0)
    jarvis_stt_provisional_s: float = Field(0.7, ge=0.3)   # silence that starts speculative work
    # what Google is told it hears. en-IN: his English, and names such as Kaustav or Ichhapur
    jarvis_stt_lang: Annotated[str, BeforeValidator(_stt_lang)] = STT_LANG
    # after a reply he may go on without the wake word for this long; 0 = never (modules/followup.py)
    jarvis_followup_window_ms: Annotated[int, BeforeValidator(_followup_ms)] = FOLLOWUP_WINDOW_MS
    jarvis_kws: bool = True
    jarvis_kws_wake: str = "wake up,hey jarvis,hello jarvis,jarvis"
    # Only the phrases that name him interrupt speech (barge_in D4). The bare words
    # stay in the grammar as somewhere for the recogniser to put a near-miss.
    # barge_in D5: the match is token co-occurrence (a name word + a stop word within
    # two words of each other), so bare "jarvis" is here too - on its own it stops
    # nothing, but it lets his "jarvis" pair with a "stop" in the next result.
    jarvis_kws_stop: str = ("jarvis stop,jarvis cancel,jarvis enough,jarvis quiet,jarvis silence,"
                            "jarvis shut up,hey jarvis,jarvis,"
                            "stop,quiet,enough,silence,cancel,shut up")
    jarvis_tts_prepad_ms: int = Field(150, ge=0, le=1000)  # wake a sleeping (Bluetooth) speaker before the first word; 0 = off
    jarvis_barge_in: bool = True
    jarvis_aec: bool = True
    jarvis_speculative: bool = False
    jarvis_tts_legacy: bool = False                        # True = speaker.USE_LEGACY_PIPELINE at startup
    jarvis_voice_session: bool = True                      # WP-2.7: False = socket-owned voice loop (one release)
    jarvis_stream_turn: bool = True                        # WP-2.6: False = one-shot process_command on the voice door
    jarvis_tts_voice: str = "en-GB-RyanNeural"
    # M1B.2, modules/kokoro_tts.py: the voice made on this machine, and what stands in for it
    jarvis_tts_engine: Annotated[str, BeforeValidator(_tts_engine)] = "edge"
    jarvis_kokoro_voice: Annotated[str, BeforeValidator(_kokoro_voice)] = "bm_george"
    jarvis_kokoro_speed: Annotated[float, BeforeValidator(_kokoro_speed)] = 1.0
    jarvis_kokoro_pronunciations: str = ""                 # "Word=Respelling; Other=Respelling"
    # M1B.3, modules/whisper_stt.py: speech recognition on the graphics card
    jarvis_stt_engine: Annotated[str, BeforeValidator(_stt_engine)] = "auto"
    jarvis_whisper_port: Annotated[int, BeforeValidator(_whisper_port)] = WHISPER_PORT
    jarvis_whisper_prompt: str = ""                        # empty = one sentence with the owner and the city
    # how long Whisper lets the embedder have the disk first; it starts as soon as that is done
    jarvis_whisper_after_embedder_s: Annotated[int, BeforeValidator(_whole(600, 0, 3600))] = 600
    jarvis_audio_in_device: str = ""                       # empty = system default
    # eyes
    jarvis_cam_sources: str = ""
    jarvis_cam: str = "0"
    jarvis_gesture: bool = True
    jarvis_ambient_vision: bool = True
    jarvis_perception_proc: bool = False                   # True = P2 process, False = thread fallback
    jarvis_gesture_target: str = "os"                      # "os" | "hud"
    jarvis_auto_lock: bool = True
    jarvis_lock_after: float = 60.0
    jarvis_never_lock: bool = False
    # context
    jarvis_screen_context: bool = True
    jarvis_screen_exclude: str = "password,keepass,bitwarden,1password,incognito,inprivate,bank"
    # proactive
    jarvis_greet_after_s: float = 600.0
    jarvis_greet_cooldown_s: float = 1800.0
    # M3A, modules/interruption_budget.py: when he may speak without being asked
    jarvis_quiet_hours: Annotated[str, BeforeValidator(_quiet_hours)] = QUIET_HOURS   # "off" = none
    jarvis_proactive_hourly_cap: Annotated[int, BeforeValidator(_whole(2, 0, 60))] = 2
    jarvis_proactive_gap_s: Annotated[int, BeforeValidator(_whole(600, 0, 7200))] = 600
    jarvis_late_night_max: Annotated[int, BeforeValidator(_whole(1, 0, 10))] = 1      # a night
    # M4A, modules/worker_loop.py: how long one step of a queued task may take, in seconds.
    # The long tools (modules/task_control.py: LONG_TOOLS) have a limit of their own.
    jarvis_worker_step_timeout_secs: Annotated[int, BeforeValidator(_whole(90, 5, 3600))] = 90
    jarvis_worker_long_step_timeout_secs: Annotated[int, BeforeValidator(_whole(1800, 60, 14400))] = 1800
    # hands
    jarvis_tv_ip: str = ""                                 # no default: an absent TV is absent
    jarvis_city: str = ""
    # brain — see modules/brain_mode.py
    jarvis_brain_mode: str = "hybrid"                      # "cloud" | "hybrid" | "local"
    jarvis_local_num_ctx: int = Field(4096, ge=1024)       # context JARVIS asks Ollama for; a bigger prompt goes to the cloud
    jarvis_local_cold_wait: bool = False                   # True = wait for a cold local model instead of using the cloud that turn
    # governor
    jarvis_cpu_high: float = 85.0
    jarvis_loop_lag_high_ms: float = 100.0
    # logging
    jarvis_log_dir: str = str(BACKEND_DIR / "logs")
    jarvis_log_jsonl: bool = True

    def csv(self, name: str) -> list[str]:
        return [part.strip() for part in str(getattr(self, name)).split(",") if part.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()