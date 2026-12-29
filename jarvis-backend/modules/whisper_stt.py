"""whisper_stt.py - speech recognition on this machine: whisper.cpp on the graphics card (M1B.3).

It is a program of its own, whisper-server.exe, that answers on 127.0.0.1 only. It needs about
0.4 to 0.5 s for a sentence, so stt_route.py asks it as soon as Google fails or takes too long.

JARVIS_STT_ENGINE      auto     (default) Google; this one when Google fails or is slow
                       whisper  this one; Google when it is not there
                       google   Google only, this one is never started
JARVIS_WHISPER_PORT    8178
JARVIS_WHISPER_AFTER_EMBEDDER_S    600: how long the start waits for the embedder at most
JARVIS_WHISPER_PROMPT  instead of prompt()

It is faster than Google (0.7 to 0.8 s) and still not first. 45 real sentences, read by synthetic voices,
came back with one word in ten wrong ("yeah cancel" as "This is the Council"), and nobody has
measured the voice it is meant for.

Files, not in git, all in models/whisper/:
  bin/  whisper-server.exe, whisper.dll, ggml.dll, ggml-base.dll and ggml-cpu-*.dll from
        github.com/ggml-org/whisper.cpp, release b5907, whisper-bin-x64.zip;
        ggml-vulkan.dll from github.com/ggml-org/llama.cpp, release b12347,
        llama-b12347-bin-win-vulkan-x64.zip. whisper.cpp has no Vulkan build for Windows. These
        two fit because their ggml sources are the same: never replace only one of them.
  ggml-large-v3-turbo-q5_0.bin   from huggingface.co/ggerganov/whisper.cpp
  silero_vad.onnx                from the copy of silero-vad that wake_engine.py downloads
"""
from __future__ import annotations

import atexit
import io
import os
import re
import secrets
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any, Optional

import numpy as np

from modules import boot_disk, ram_budget
from modules.jlog import get_logger

_log = get_logger("STT")

RATE = 16000
HOST = "127.0.0.1"
FOLDER = Path(__file__).resolve().parent.parent / "models" / "whisper"
SERVER, MODEL, VAD = FOLDER / "bin" / "whisper-server.exe", FOLDER / "ggml-large-v3-turbo-q5_0.bin", FOLDER / "silero_vad.onnx"
#: Measured 2026-12-27 on the RX 7600: 320 to 401 MB of RAM and 907 to 925 MB on the card.
NEED_RAM_MB, NEED_VRAM_MB = 450, 1000
#: 1 s when Windows has the model in memory, 12 s from the hard disk.
START_S = 90.0
#: A clip takes 0.5 s. Something is wrong with the card when it takes this long.
ANSWER_S = 8.0
#: ...but the first one after a start may, while the driver builds its shaders and the disk is
#: busy. It failed at 8 s on a cold boot (desk-20261229-020631.log), and that was the end of it.
WARM_UP_S = 60.0
#: After a start that failed, or a server that died, it is tried again after this, by itself.
RETRY_S = 300.0
#: Less speech than this in a clip, and Whisper is not asked. "Yes" has 380 ms. It was 200,
#: and a clip with 192 ms, in which the wake word had just been heard, was not asked about
#: (desk-20261228-160246.log).
MIN_SPEECH_MS = 128
#: Silero hears nothing in very quiet speech, so a quiet clip is made this loud for it.
LOUD, MAX_GAIN = 0.3, 100.0
#: Shorter clips are filled up with silence.
MIN_CLIP_S = 1.1


def engine() -> str:
    """auto, google or whisper."""
    try:
        from modules.config import get_settings
        return get_settings().jarvis_stt_engine
    except Exception:  # noqa: BLE001 -- another broken setting must not make him deaf
        return "auto"


def after_embedder_s() -> float:
    """How long the start waits for the other big reader of the same disk. That took 88 s cold
    in one run and 374 s in another (desk-20261229-152246.log), where 240 s were not enough and
    the two read against each other for the last two and a half minutes."""
    try:
        from modules.config import get_settings
        return float(get_settings().jarvis_whisper_after_embedder_s)
    except Exception:  # noqa: BLE001
        return 600.0


def prompt() -> str:
    """What Whisper reads before it listens: names it would not know. One natural sentence. A
    bare list of the same words made it worse than nothing, and with a "yes" or an "okay" in
    the text every cough was one, which can approve something."""
    from modules.config import get_settings
    own = get_settings().jarvis_whisper_prompt.strip()
    if own:
        return own
    who = "Somebody"
    try:
        from background_monitor import OWNER_NAME
        who = (os.getenv("JARVIS_OWNER") or OWNER_NAME).strip().title() or who
        from sensors import home_city
        who += f" from {home_city().split(',')[0].strip()}"
    except Exception as e:  # noqa: BLE001 -- it hears without them too
        _log.warn("whisper prompt without the names", err=type(e).__name__)
    return f"{who} is talking to Jarvis about YouTube, Chrome, Terminal and VS Code."


_ASIDE = re.compile(r"\*[^*]*\*|\[[^\]]*\]|\([^)]*\)")            # *thud*, [Music], (laughs)
_MARKS = re.compile(r"[;!?…\"“”♪]|[.,:](?!\w)")                   # not in 1.7, 10:30, index.html


def plain(text: str) -> str:
    """As Google writes it, which is what every command is matched against: no punctuation,
    no descriptions of sounds, nothing at all when it is in another script."""
    text = " ".join(_MARKS.sub(" ", _ASIDE.sub(" ", text)).split())
    return text if re.search(r"[A-Za-z0-9]", text) else ""


def _raised(clip: np.ndarray) -> np.ndarray:
    """A quiet clip, louder. `clip` is int16. Never made quieter. The level is that of the
    loudest hundredth, so that one click does not pass for a loud voice."""
    x = clip.astype(np.float32)
    level = float(np.percentile(np.abs(x), 99)) / 32768.0 if len(x) else 0.0
    gain = min(MAX_GAIN, LOUD / level) if level > 0 else 1.0
    return clip if gain <= 1.0 else np.clip(x * gain, -32768, 32767).astype(np.int16)


class _Ears:
    """Silero: how much of a clip is speech. Whisper cannot tell. It turns silence, a cough or
    a key press into "Thank you" or "Bye", and this model's own no-speech value is always 0."""

    def __init__(self) -> None:
        import onnxruntime as rt
        o = rt.SessionOptions()
        o.intra_op_num_threads = o.inter_op_num_threads = 1
        self._session = rt.InferenceSession(str(VAD), o, providers=["CPUExecutionProvider"])

    def speech_ms(self, clip: np.ndarray) -> int:
        """`clip` is int16 at 16 kHz. About 7 ms of work for each second."""
        x = clip.astype(np.float32) / 32768.0
        state, before = np.zeros((2, 1, 128), np.float32), np.zeros(64, np.float32)
        rate, speech = np.array(RATE, np.int64), 0
        for i in range(0, len(x) - 511, 512):
            frame = x[i:i + 512]
            p, state = self._session.run(None, {"input": np.concatenate([before, frame])[None],
                                                "state": state, "sr": rate})
            before = frame[-64:]
            speech += p[0, 0] > 0.5
        return int(speech) * 32


def _wav(clip: np.ndarray) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(clip.astype("<i2").tobytes() + bytes(2 * max(0, int(MIN_CLIP_S * RATE) - len(clip))))
    return out.getvalue()


def _leash(process: subprocess.Popen) -> Any:
    """Windows ends the server as soon as this object is gone, so also when J.A.R.V.I.S. is
    killed or crashes and nothing of his own cleanup runs."""
    import win32job
    job = win32job.CreateJobObject(None, "")
    limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
    win32job.AssignProcessToJobObject(job, int(process._handle))
    return job


def _command(port: int, path: str) -> list[str]:
    """-nlp: without it every answer costs a second run for the language. -nf: no second guess
    at a higher temperature. The path is new each time, so that nothing else on this machine,
    a web page for example, can talk to it, and no other server is taken for ours."""
    return [str(SERVER), "-m", str(MODEL), "--host", HOST, "--port", str(port),
            "--request-path", path, "-l", "en", "-nlp", "-nf"]


class WhisperServer:
    """Starts, asks and ends the server. Until start() is called it touches no file and is not
    ready, which is what a test gets."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._allowed = self._ready = False
        self._process: Optional[subprocess.Popen] = None
        self._job: Any = None
        self._thread: Optional[threading.Thread] = None
        self._timer: Optional[threading.Timer] = None
        self._ears: Optional[_Ears] = None
        self._url = ""
        self._begun_t = float("-inf")

    # -- its life ---------------------------------------------------------------
    def start(self, after: Optional[threading.Thread] = None) -> None:
        """J.A.R.V.I.S. boots. Returns at once; ready() says when it can be asked. The model is
        read once `after` has ended: two programs reading one hard disk take longer than both in turn."""
        if engine() == "google":
            return
        self._allowed = True
        atexit.register(self.stop)
        self._begin(after)

    def _begin(self, after: Optional[threading.Thread] = None) -> None:
        """Start it, unless it is there, coming, or was tried a moment ago."""
        with self._lock:
            if not self._allowed or self._ready or (self._thread is not None and self._thread.is_alive()) \
                    or time.monotonic() - self._begun_t < RETRY_S:
                return
            self._begun_t = time.monotonic()
            self._thread = threading.Thread(target=self._launch, args=(after,), name="stt-whisper", daemon=True)
            self._thread.start()

    def _launch(self, after: Optional[threading.Thread] = None) -> None:
        begun, most = time.monotonic(), after_embedder_s()
        while after is not None and after.is_alive() and self._allowed and time.monotonic() - begun < most:
            after.join(0.2)
        # An embedder that hangs hangs in its turn: it has been waited for long enough by then.
        late = after is not None and after.is_alive()
        with boot_disk.turn("whisper", 0.0 if late else None, lambda: self._allowed) as alone:
            if not self._allowed:
                return
            _log.info("whisper starts", waited_s=round(time.monotonic() - begun),
                      embedder="still loading" if late else "done", alone=alone)
            up = self._load()                       # the model and the first run, all in its turn
        if not up:
            self._retry_later()

    def _retry_later(self) -> None:
        """It used to come back only when Google failed as well, which is when it was needed."""
        with self._lock:
            if not self._allowed:
                return
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(RETRY_S, self._begin)
            self._timer.name, self._timer.daemon = "stt-whisper-retry", True
            self._timer.start()
        _log.info("whisper is tried again", in_s=round(RETRY_S))

    def _load(self) -> bool:
        """False: it is worth another try."""
        try:
            missing = [p.name for p in (SERVER, MODEL, VAD) if not p.is_file()]
            if missing:
                print(f"[STT] whisper not used: {', '.join(missing)} not in models/whisper.", flush=True)
                return True
            if not ram_budget.can_load_local_model(NEED_RAM_MB, NEED_VRAM_MB):     # it has said why
                return False
            from modules.config import get_settings
            t, on_card = time.monotonic(), threading.Event()
            self._ears = self._ears or _Ears()
            port, path = get_settings().jarvis_whisper_port, "/" + secrets.token_hex(8)
            with self._lock:
                if not self._allowed:
                    return True
                self._url = f"http://{HOST}:{port}{path}"
                process = self._process = subprocess.Popen(
                    _command(port, path), cwd=str(SERVER.parent), stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
                self._job = _leash(process)
            threading.Thread(target=self._read, args=(process, on_card), name="stt-whisper-log", daemon=True).start()
            while not self._healthy():
                if process.poll() is not None:
                    raise RuntimeError(f"it ended with code {process.returncode}")
                if time.monotonic() - t > START_S:
                    raise TimeoutError(f"no answer after {START_S:.0f} s")
                time.sleep(0.1)
            if not on_card.wait(1.0):               # 19 s for a sentence instead of 0.5 s
                raise RuntimeError("it does not use the graphics card")
            self._ask(np.zeros(RATE, np.int16), WARM_UP_S)     # the first run is slow: 1 to 3 s, warm
            with self._lock:
                self._ready = self._allowed
            _log.info("whisper_vulkan ready", load_ms=round((time.monotonic() - t) * 1000))
            return True
        except Exception as e:  # noqa: BLE001 -- Google and Vosk are still there
            if self._allowed:
                print(f"[STT] whisper not used ({type(e).__name__}: {str(e)[:120]}).", flush=True)
            self._end()
            return False

    @staticmethod
    def _read(process: subprocess.Popen, on_card: threading.Event) -> None:
        """Empty its output, or it would stop when the pipe is full. It prints what it heard:
        nothing of that is kept."""
        for line in process.stdout:
            if b"using Vulkan" in line:
                on_card.set()

    def _end(self) -> None:
        with self._lock:
            process, job, self._process, self._job, self._ready = self._process, self._job, None, None, False
        if process is not None:
            try:
                process.terminate()
                process.wait(3)
            except Exception:  # noqa: BLE001 -- the job object below ends it as well
                process.kill()
        if job is not None:
            job.Close()

    def stop(self) -> None:
        """J.A.R.V.I.S. stops. Nothing of the server is left when this returns."""
        self._allowed = False
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
        self._end()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(5)

    # -- its work ---------------------------------------------------------------
    def ready(self) -> bool:
        return self._ready

    @staticmethod
    def _http():
        import requests
        session = requests.Session()
        session.trust_env = False                   # a proxy has no business here
        return session

    def _healthy(self) -> bool:
        try:
            with self._http() as http:
                return http.get(self._url + "/health", timeout=1).status_code == 200
        except Exception:  # noqa: BLE001 -- not yet
            return False

    def _ask(self, clip: np.ndarray, timeout: Optional[float] = None, **fields: str) -> str:
        with self._http() as http:
            r = http.post(self._url + "/inference", files={"file": ("clip.wav", _wav(clip), "audio/wav")},
                          data={"response_format": "json", "temperature": "0.0", **fields}, timeout=timeout or ANSWER_S)
        r.raise_for_status()
        return str(r.json()["text"])

    def transcribe(self, pcm: bytes, sample_rate: int = RATE) -> Optional[str]:
        """What was said, "" when nobody spoke or it cannot be made out, None when the server
        is not there: then somebody else has to be asked. `pcm` is int16 mono. Blocks."""
        if not self._ready:
            self._begin()                           # it died, or there was no room for it
            return None
        t = time.monotonic()
        import requests
        try:
            clip = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2")
            if sample_rate != RATE:
                n = int(len(clip) * RATE / sample_rate)
                clip = np.interp(np.arange(n) * sample_rate / RATE, np.arange(len(clip)), clip).astype(np.int16)
            speech = self._ears.speech_ms(_raised(clip))
            if speech < MIN_SPEECH_MS:
                _log.info("whisper_vulkan not asked: no speech", audio_ms=len(clip) * 1000 // RATE, speech_ms=speech)
                return ""
            from modules.config import get_settings
            text = self._ask(clip, prompt=prompt(), language=get_settings().jarvis_stt_lang.split("-")[0])
            _log.info(f"whisper_vulkan {(time.monotonic() - t) * 1000:.0f}ms", audio_ms=len(clip) * 1000 // RATE)
            return plain(text)
        except (requests.ConnectionError, requests.Timeout) as e:
            print(f"[STT] whisper does not answer ({type(e).__name__}): it is ended.", flush=True)
            self._end()
            self._retry_later()
        except Exception as e:  # noqa: BLE001 -- a dead fallback must not raise
            print(f"[STT] whisper failed ({type(e).__name__}).", flush=True)
        return None


server = WhisperServer()
