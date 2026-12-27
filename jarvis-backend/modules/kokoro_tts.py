"""kokoro_tts.py - a British voice made on this machine: Kokoro-82M on the CPU (M1B.2).

It needs no network, but about 600 MB of RAM and six cores for a moment, so it is only
loaded when ram_budget agrees. Since M1B.3 it stands in for the cloud voice: nothing is loaded
until that one fails. Whenever this one is not there or fails too, Windows speaks.

JARVIS_TTS_ENGINE    edge    (default) the cloud voice; this one is loaded when that fails
                     auto    this voice as soon as it is loaded, the cloud voice until then
                     kokoro  the same, but his first line waits for the load
                     sapi    the Windows voice only
JARVIS_KOKORO_VOICE  bm_george (default), bm_daniel, bm_lewis, or another b?_ voice in the file
JARVIS_KOKORO_SPEED  1.0; the mood of the turn is applied on top, as it is with the cloud voice
JARVIS_KOKORO_PRONUNCIATIONS   "Word=Respelling; Other=Respelling", for names it gets wrong

Files, not in git, from github.com/thewh1teagle/kokoro-onnx, release model-files-v1.1, into
models/kokoro/: kokoro-v1.0.onnx and voices-v1.0.bin. Not the int8 model: this processor has
no fast path for it, and "Good evening, Sir." took 4.6 s instead of 0.5 s.
"""
from __future__ import annotations

import asyncio
import functools
import gc
import io
import os
import re
import time
import wave
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional

import numpy as np

from modules import ram_budget
from modules.jlog import get_logger

_log = get_logger("TTS")

RATE = 24000
FOLDER = Path(__file__).resolve().parent.parent / "models" / "kokoro"
MODEL, VOICES = FOLDER / "kokoro-v1.0.onnx", FOLDER / "voices-v1.0.bin"
DEFAULT_VOICE = "bm_george"
#: Measured 2026-12-27: 406 MB once loaded, 613 MB after clips of MAX_CHARS. It keeps what
#: its longest clip needed (782 MB after 280 characters), so longer lines are cut up.
NEED_RAM_MB = 650
MAX_CHARS = 100
#: One per real core, and none of them waits in a busy loop. Four were 15 % slower.
THREADS = max(1, min(6, (os.cpu_count() or 2) // 2))
#: This many failures in a row, and the cloud voice speaks until the next start.
MAX_FAILS = 3
#: A load that begins because the cloud voice failed takes 3 s when Windows still has the file
#: in memory, and 9 to 16 s when it comes from the hard disk. The first is worth waiting for.
#: So: is the file read after READ_WAIT_S, he waits for the load, WAIT_S in all. If not, the
#: Windows voice speaks until it is done.
READ_WAIT_S, WAIT_S = 1.0, 6.0
#: After a load that was refused or failed, not before this.
RETRY_S = 300.0
#: The cloud voice is asked again at his next line, unless finding out that it is down was slow:
#: then only after ten times as long, and after this many seconds at the latest.
HOLD_MAX_S = 120.0
#: The model's own silence is cut off its clips. A pause belongs after a sentence.
_PAUSE_S = {".": 0.25, "!": 0.25, "?": 0.25, ",": 0.1, ";": 0.1, ":": 0.1, "—": 0.1}
#: What espeak would spell out letter by letter.
_SAID = (("J.A.R.V.I.S.", "Jarvis"), ("J.A.R.V.I.S", "Jarvis"), ("km/h", "kilometres an hour"))
#: The "chh" of Indian names is a ch. espeak says k, or reads out the letters. Writing "ch" for
#: it is not enough after a vowel ("Accha", "Pichola" still have a k): there it takes "tch".
_CHH_AFTER_VOWEL, _CHH = re.compile(r"(?<=[aeiou])c?chh", re.I), re.compile(r"chh", re.I)


@functools.lru_cache(maxsize=4)
def _respellings(setting: str) -> tuple:
    """JARVIS_KOKORO_PRONUNCIATIONS as (pattern, respelling). A piece without "=" is skipped."""
    pairs = [[side.strip() for side in piece.split("=", 1)] for piece in setting.split(";") if "=" in piece]
    return tuple((re.compile(rf"(?<!\w){re.escape(word)}(?!\w)", re.I), said.replace("\\", ""))
                 for word, said in pairs if word and said)


def spoken(text: str) -> str:
    """`text` as this voice has to read it. Only for its own ears: what is logged and shown
    keeps the real spelling."""
    try:
        from modules.config import get_settings
        own = _respellings(get_settings().jarvis_kokoro_pronunciations)
    except Exception:  # noqa: BLE001 -- another broken setting must not make him mute
        own = ()
    for pattern, said in own:
        text = pattern.sub(said, text)
    for written, said in _SAID:
        text = text.replace(written, said)
    text = _CHH_AFTER_VOWEL.sub(lambda m: "TCH" if m[0].isupper() else "tch", text)
    return _CHH.sub(lambda m: m[0][0] + m[0][-1], text)


def engine() -> str:
    """auto, kokoro, edge or sapi; legacy = the old pipeline, which cannot use this voice."""
    try:
        from modules.config import get_settings
        s = get_settings()
        return "legacy" if s.jarvis_tts_legacy else s.jarvis_tts_engine
    except Exception:  # noqa: BLE001 -- another broken setting must not make him mute
        return "edge"


def _speed(rate: str) -> float:
    """JARVIS_KOKORO_SPEED with the mood's "+4%" on top. It has no pitch to set."""
    from modules.config import get_settings
    try:
        more = float(str(rate).strip().rstrip("%")) / 100.0
    except ValueError:
        more = 0.0
    return min(2.0, max(0.5, get_settings().jarvis_kokoro_speed * (1.0 + more)))


class Stopped(Exception):
    """He was interrupted: nobody wants this clip any more."""


class _Job:
    """One clip. `stop()` may come from any thread, before or while it is made."""

    def __init__(self) -> None:
        self.stopped = False
        self._options: Any = None

    def stop(self) -> None:
        self.stopped = True
        if self._options is not None:
            self._options.terminate = True

    def options(self, new) -> Any:
        self._options = new()
        if self.stopped:                    # it came just before
            raise Stopped()
        return self._options


class _Engine:
    """Kokoro with a brake. It is handed to Kokoro as the session, so that each run gets the
    options of its job: a stop then ends the run in about 50 ms instead of after 2 s."""

    def __init__(self) -> None:
        import onnxruntime as rt
        from kokoro_onnx import Kokoro
        o = rt.SessionOptions()
        o.intra_op_num_threads = THREADS
        o.add_session_config_entry("session.intra_op.allow_spinning", "0")
        o.add_session_config_entry("session.dynamic_block_base", "4")
        self._options, self._new = None, rt.RunOptions
        self._session = rt.InferenceSession(str(MODEL), o, providers=["CPUExecutionProvider"])
        self._kokoro = Kokoro.from_session(self, str(VOICES))
        self.voices = set(self._kokoro.get_voices())

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__") or name == "_session":
            raise AttributeError(name)
        return getattr(self._session, name)

    def run(self, names, inputs):
        return self._session.run(names, inputs, self._options)

    def create(self, job: _Job, text: str, voice: str, speed: float) -> np.ndarray:
        self._options = job.options(self._new)
        return self._kokoro.create(text, voice, speed, "en-gb")[0]

    def close(self) -> None:
        """Let go of the memory now: Kokoro and this object hold each other."""
        self._kokoro = self._session = self._options = None


def _into_cache(path: Path) -> None:
    """Read the file once, so that Windows has it in memory. Loading the model stops every
    other Python thread, the microphone's too: 6.5 s when it also had to come from the disk,
    1.1 s after this. Reading stops nobody."""
    piece = bytearray(1 << 22)
    with open(path, "rb", buffering=0) as f:
        while f.readinto(piece):
            pass


def _wav(audio: Any, text: str) -> bytes:
    x = np.nan_to_num(np.asarray(audio, dtype=np.float32).reshape(-1))
    if x.size == 0:
        raise RuntimeError("no audio")
    pause = np.zeros(int(RATE * _PAUSE_S.get(text.rstrip()[-1:], 0.0)), dtype=np.int16)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(x, -1.0, 1.0) * 32767).astype("<i2").tobytes() + pause.tobytes())
    return out.getvalue()


def join(wavs: list[bytes]) -> bytes:
    """Clips of say() as one."""
    if len(wavs) == 1:
        return wavs[0]
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(clip[44:] for clip in wavs))
    return out.getvalue()


class LocalVoice:
    """One clip at a time, on its own thread. Until start() is called it touches no file and
    says that it is not there, which is what a test gets."""

    def __init__(self) -> None:
        self.name = DEFAULT_VOICE
        self._pool: Optional[ThreadPoolExecutor] = None
        self._loading: Optional[Future] = None
        self._engine: Optional[_Engine] = None
        self._job: Optional[_Job] = None
        self._allowed = self._closed = self._read = False
        self._fails = 0
        self._begun_t = self._hold_t = float("-inf")     # last load; the cloud voice rests until

    # -- loading ----------------------------------------------------------------
    def start(self) -> None:
        """The server boots. Load it in the background when it is his voice; when it only
        stands in, allow stand_in() to do that. Returns at once."""
        choice = engine()
        self._closed, self._fails = False, 0
        self._allowed = choice in ("auto", "kokoro", "edge")
        if choice in ("auto", "kokoro"):
            self._begin()

    def _begin(self) -> None:
        """Load it, unless that is done, going on, or was tried a moment ago."""
        if self._engine is not None or (self._loading is not None and not self._loading.done()) \
                or time.monotonic() - self._begun_t < RETRY_S:
            return
        self._begun_t, self._read = time.monotonic(), False
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-kokoro")
        self._loading = self._pool.submit(self._load)

    def _load(self) -> None:
        try:
            missing = [p.name for p in (MODEL, VOICES) if not p.is_file()]
            if missing:
                print(f"[TTS] kokoro not used: {', '.join(missing)} not in models/kokoro.", flush=True)
                return
            if not ram_budget.can_load_local_model(NEED_RAM_MB):       # it has said why
                return
            t = time.monotonic()
            _into_cache(MODEL)
            self._read = True
            if self._closed:
                return
            made = _Engine()
            from modules.config import get_settings
            name = get_settings().jarvis_kokoro_voice
            if name not in made.voices:
                print(f"[TTS] kokoro has no voice {name!r}: {DEFAULT_VOICE} is used.", flush=True)
                name = DEFAULT_VOICE
            self._job = _Job()
            made.create(self._job, "All systems are ready.", name, 1.0)    # the first run is slow
            if self._closed:
                return
            self.name, self._engine = name, made
            _log.info(f"kokoro {name} ready", load_ms=round((time.monotonic() - t) * 1000))
        except Exception as e:  # noqa: BLE001 -- he has two other voices
            print(f"[TTS] kokoro not used ({type(e).__name__}: {str(e)[:120]}).", flush=True)
        finally:
            self._job = None

    async def settled(self, timeout_s: float = 20.0) -> None:
        """Wait until the load has ended, well or badly. At once when there is none."""
        if timeout_s > 0 and self._loading is not None and not self._loading.done():
            await asyncio.wait({asyncio.wrap_future(self._loading)}, timeout=timeout_s)

    async def stand_in(self, lost_s: float = 0.0) -> bool:
        """The cloud voice failed, after `lost_s` seconds. Can this one say it? Loads it if
        nobody has. False = not now; it may be ready for the next sentence."""
        if not self._allowed or self._closed or self._fails >= MAX_FAILS:
            return False
        if self._engine is None:
            self._begin()
            await self.settled(self._begun_t + READ_WAIT_S - time.monotonic())
            if self._read:
                await self.settled(self._begun_t + WAIT_S - time.monotonic())
        if self._engine is None or self._closed:
            return False
        self._hold_t = time.monotonic() + min(HOLD_MAX_S, 10.0 * lost_s)
        return True

    def leads(self) -> bool:
        """Does a line that starts now begin with this voice: chosen, or while the cloud voice
        is left alone because asking it takes too long?"""
        return self.wanted() or (self._engine is not None and self._fails < MAX_FAILS
                                 and time.monotonic() < self._hold_t)

    def wanted(self) -> bool:
        """Is this the voice he is meant to have, and is it there?"""
        choice = engine()
        if choice not in ("auto", "kokoro") or self._closed or self._fails >= MAX_FAILS:
            return False
        if self._engine is not None:
            return True
        return choice == "kokoro" and self._loading is not None and not self._loading.done()

    # -- speaking ---------------------------------------------------------------
    async def say(self, text: str, rate: str = "+0%") -> bytes:
        """`text` as WAV, 24 kHz mono. Raises when it cannot, and the next voice has the
        line. Cancelling it ends the work, not only the wait."""
        await self.settled()
        if self._engine is None or self._pool is None:
            raise RuntimeError("the local voice is not loaded")
        job = _Job()
        try:
            return await asyncio.wrap_future(self._pool.submit(self._make, job, text, _speed(rate)))
        except asyncio.CancelledError:
            job.stop()
            raise

    def _make(self, job: _Job, text: str, speed: float) -> bytes:
        made = self._engine
        if made is None or job.stopped:
            raise Stopped()
        self._job = job
        out = None
        try:
            out = _wav(made.create(job, spoken(text), self.name, speed), text)
        except Exception as e:  # noqa: BLE001
            if not job.stopped:
                # A ValueError is about this text: there was nothing in it to pronounce.
                self._fails += not isinstance(e, ValueError)
                if self._fails == MAX_FAILS:
                    print(f"[TTS] kokoro failed {MAX_FAILS} times in a row ({type(e).__name__}): "
                          f"the cloud voice speaks from here on.", flush=True)
                raise
        finally:
            self._job = None
        if out is None:
            raise Stopped()                 # its own error would keep the whole model in memory
        self._fails = 0
        return out

    # -- the end ----------------------------------------------------------------
    def unload(self) -> None:
        """The server stops: end what is running and give the memory back. Blocks for as
        long as a load that has begun needs."""
        self._closed = True
        job, pool = self._job, self._pool
        if job is not None:
            job.stop()
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
        made, self._engine = self._engine, None
        self._pool = self._loading = None
        self._begun_t = float("-inf")
        if made is not None:
            made.close()
        gc.collect()


voice = LocalVoice()
