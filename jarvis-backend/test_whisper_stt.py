import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_whisper_stt.py - the speech recogniser on the graphics card, and who is asked when (M1B.3).

Real: modules/whisper_stt, modules/stt_route, a program that is started, asked over 127.0.0.1
and ended. Not real: that program is a few lines of Python instead of whisper-server.exe, and
Google, Vosk, the detector for speech, the free RAM and the free memory on the card are made up.
No model file is opened, nothing leaves this machine, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_whisper_stt.py
"""
import ast
import contextlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-whisper-", ignore_cleanup_errors=True)
os.environ.update(JARVIS_LOG_DIR=_TMP.name, JARVIS_LOG_JSONL="false")
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from modules import config  # noqa: E402

config.Settings.model_config["env_file"] = None
config.get_settings.cache_clear()

import numpy as np  # noqa: E402
import psutil  # noqa: E402
import speech_recognition as sr  # noqa: E402

from modules import local_stt, ram_budget, stt_route, whisper_stt  # noqa: E402

VARS = ("JARVIS_STT_ENGINE", "JARVIS_WHISPER_PORT", "JARVIS_WHISPER_PROMPT", "JARVIS_WHISPER_AFTER_EMBEDDER_S", "JARVIS_OWNER", "JARVIS_CITY", "JARVIS_STT_LANG")
SAID = " Open the *thud* note-pad, please.\\n"
HEARD = "Open the note-pad please"
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


# In place of whisper-server.exe: port, path, a file for what it is asked, how it behaves.
PROGRAM = r'''
import email, io, json, sys, time, wave
from http.server import BaseHTTPRequestHandler, HTTPServer
port, path, book, how = int(sys.argv[1]), *sys.argv[2:5]
if how == "dies":
    sys.exit(3)
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def answer(self, code, what):
        body = json.dumps(what).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        self.answer(200 if self.path == path + "/health" else 404, {})
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != path + "/inference": return self.answer(404, {})
        parts = email.message_from_bytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw).get_payload()
        got = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in parts}
        with wave.open(io.BytesIO(got.pop("file"))) as w: got = {k: v.decode() for k, v in got.items()} | {"rate": w.getframerate(), "frames": w.getnframes()}
        asked = sum(1 for _ in open(book, encoding="utf-8")) if __import__("os").path.exists(book) else 0
        with open(book, "a", encoding="utf-8") as f: f.write(json.dumps(got) + "\n")
        if asked and how == "hangs": time.sleep(20)
        if asked and how == "fails": return self.answer(500, {"error": "x"})
        self.answer(200, {"text": "SAID"})
print("loading\nwhisper_backend_init_gpu: " + ("no GPU found" if how == "cpu" else "using Vulkan0 backend") + "\n" + "x" * 200000, flush=True)
HTTPServer(("127.0.0.1", port), Handler).serve_forever()
'''.replace("SAID", SAID)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Ears:
    """Every sample that is not zero is speech."""

    def speech_ms(self, clip):
        return int(np.count_nonzero(clip)) // 16


def sound(ms, rate=16000):
    return sr.AudioData(b"\x10\x00" * (ms * rate // 1000), rate, 2)


class Google(sr.Recognizer):
    def __init__(self, answer, takes=0.0):
        super().__init__()
        self.answer, self.takes, self.asked = answer, takes, 0

    def recognize_google(self, *a, **k):
        self.asked += 1
        time.sleep(self.takes)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


DOWN = sr.RequestError("getaddrinfo failed")


class Desk:
    def __init__(self, how="works", ram_mb=8000, vram_mb=6000, files=True, start=True, **env):
        self.how, self.ram_mb, self.vram_mb, self.files, self.start = how, ram_mb, vram_mb, files, start
        self.env, self.log, self.vosk = env, io.StringIO(), 0

    def __enter__(self):
        self.saved = [(whisper_stt, n, getattr(whisper_stt, n)) for n in
                      ("SERVER", "MODEL", "VAD", "_command", "_Ears", "server", "ANSWER_S", "RETRY_S", "START_S")]
        self.saved += [(ram_budget, n, getattr(ram_budget, n)) for n in ("available_gb", "available_vram_mb", "can_load_local_model")]
        self.saved += [(stt_route, n, getattr(stt_route, n)) for n in ("_local", "_vosk_factory", "CLOUD_PATIENCE_S", "CLOUD_PATIENCE_PER_S")]
        self.old = {n: os.environ.pop(n, None) for n in VARS}
        os.environ.update({"JARVIS_" + n.upper(): v for n, v in {"whisper_port": str(free_port()), **self.env}.items()})
        config.get_settings.cache_clear()
        there = Path(_TMP.name) / "there.bin"
        there.write_bytes(b"x")
        self.book = Path(_TMP.name) / f"asked-{time.monotonic_ns()}.jsonl"
        self.commands, self.guard = [], []
        whisper_stt.SERVER = whisper_stt.VAD = there
        whisper_stt.MODEL = there if self.files else Path(_TMP.name) / "gone.bin"

        def command(port, path):
            self.commands.append((port, path))
            return [sys.executable, "-I", "-c", PROGRAM, str(port), path, str(self.book), self.how]
        whisper_stt._command, whisper_stt._Ears = command, Ears
        ram_budget.available_gb, ram_budget.available_vram_mb = lambda: self.ram_mb / 1024, lambda: self.vram_mb
        whisper_stt.START_S = 8.0
        real = ram_budget.can_load_local_model
        ram_budget.can_load_local_model = lambda ram, vram=0: self.guard.append((ram, vram)) or real(ram, vram)
        stt_route._local = None

        def no_vosk():
            self.vosk += 1
            return None
        stt_route._vosk_factory = no_vosk
        self.server = whisper_stt.server = whisper_stt.WhisperServer()
        self.quiet = contextlib.redirect_stdout(self.log)
        self.quiet.__enter__()
        if self.start:
            self.server.start()
            self.wait()
        return self

    def wait(self):
        if self.server._thread is not None:
            self.server._thread.join(15)

    def __exit__(self, *exc):
        self.server.stop()
        self.quiet.__exit__(*exc)
        for where, name, value in self.saved:
            setattr(where, name, value)
        for n in VARS:
            os.environ.pop(n, None)
            if self.old[n] is not None:
                os.environ[n] = self.old[n]
        config.get_settings.cache_clear()

    def asked(self):
        """The requests, without the one that warms it up."""
        return [json.loads(x) for x in self.book.read_text(encoding="utf-8").splitlines()][1:] if self.book.exists() else []

    def hear(self, google, audio=None, timeout=5.0):
        return stt_route.transcribe(google, audio or sound(1500), cloud_timeout=timeout)


def children():
    return [p for p in psutil.Process().children(recursive=True) if p.is_running() and p.status() != psutil.STATUS_ZOMBIE]


def t_settings():
    for value, want in ((None, "auto"), ("", "auto"), ("Whisper", "whisper"), (" google ", "google"), ("vosk", "auto")):
        with Desk(start=False, **({} if value is None else {"stt_engine": value})):
            check(whisper_stt.engine() == want, f"JARVIS_STT_ENGINE={value!r} is {want}")
    for value, want in (("9100", 9100), ("", 8178), ("80", 8178), ("99999", 8178), ("x", 8178)):
        with Desk(start=False, whisper_port=value):
            check(config.get_settings().jarvis_whisper_port == want, f"JARVIS_WHISPER_PORT={value!r} is {want}")
    check(whisper_stt.HOST == "127.0.0.1" and "0.0.0.0" not in (HERE / "modules" / "whisper_stt.py").read_text(encoding="utf-8"), "it is bound to this machine only")
    line = whisper_stt._command(8178, "/abc")
    check(line[line.index("--host") + 1] == "127.0.0.1" and line[line.index("--port") + 1] == "8178" and line[line.index("--request-path") + 1] == "/abc", "and the real command says so")


def t_it_is_started_asked_and_ended():
    with Desk() as d:
        check(d.server.ready() and len(children()) >= 1, "it is started, and ready after the first run")
        check(d.guard == [(whisper_stt.NEED_RAM_MB, whisper_stt.NEED_VRAM_MB)], f"the guard was asked for RAM and for the card ({d.guard})")
        text = d.server.transcribe(sound(300).get_raw_data())
        check(text == HEARD, f"its answer as Google would write it ({text!r})")
        got = d.asked()[0]
        check(got["rate"] == 16000 and got["frames"] == int(1.1 * 16000), f"a short clip is filled up ({got['frames']})")
        check(got["temperature"] == "0.0" and got["response_format"] == "json" and got["language"] == "en", f"asked for one sure answer in English ({got})")
        d.server.transcribe(sound(2000, 44100).get_raw_data(), 44100)
        check(abs(d.asked()[1]["frames"] - 32000) < 3 and d.asked()[1]["rate"] == 16000, "44.1 kHz is brought down to 16")
        check(d.server.transcribe(b"\0\0" * 32000) == "" and d.server.transcribe(sound(100).get_raw_data()) == "" and len(d.asked()) == 2, "no speech in it: Whisper is not even asked")
        lines = [x for x in d.log.getvalue().splitlines() if "whisper_vulkan" in x]
        check(any(re.match(r"\[STT\] whisper_vulkan \d+ms ", x) for x in lines), f"a line with the time ({lines})")
        check("note-pad" not in d.log.getvalue() and "talking to" not in d.log.getvalue(), "which has neither the words nor the prompt")
        path = d.commands[0][1]
        import requests
        check(len(path) > 12 and requests.get(f"http://127.0.0.1:{d.commands[0][0]}/health", timeout=2).status_code == 404, "whoever does not know the path gets nothing")
        process = d.server._process
        t = time.monotonic()
        d.server.stop()
        check(process.poll() is not None and time.monotonic() - t < 2 and children() == [], "stop() returns when it is gone")
        check(not d.server.ready() and d.server.transcribe(sound(900).get_raw_data()) is None, "and then it says so")
        d.server._begun_t = float("-inf")
        d.server.transcribe(sound(900).get_raw_data())
        d.wait()
        check(len(d.commands) == 1, "nobody can start it again after that")
        d.server.stop()
    with Desk() as d:
        check(d.commands[0][1] != path, "the path is another one each time")


def t_when_it_may_not_or_cannot_run():
    for label, kw, why in (("RAM is tight", dict(ram_mb=1200), "MB RAM"), ("the card is full", dict(vram_mb=900), "MB VRAM"),
                           ("the card says nothing", dict(vram_mb=None), "free: unknown"), ("a file is missing", dict(files=False), "gone.bin not in models/whisper")):
        with Desk(**kw) as d:
            check(d.commands == [] and not d.server.ready() and why in d.log.getvalue(), f"{label}: not started, and the log says why")
            check(d.hear(Google("hello")) == ("hello", "cloud"), f"{label}: Google goes on")
            d.hear(Google(DOWN))
            d.wait()
            check(d.vosk == 1 and d.log.getvalue().count(why) == 1, f"{label}: Google down: Vosk; no new attempt for each sentence")
    with Desk(how="cpu") as d:
        check(not d.server.ready() and "does not use the graphics card" in d.log.getvalue() and children() == [], "it would run on the processor, 19 s for a sentence: ended")
    with Desk(how="dies") as d:
        check(not d.server.ready() and "ended with code 3" in d.log.getvalue(), "it ends by itself, the port is taken for example")
    with Desk(stt_engine="google") as d:
        check(d.commands == [] and d.guard == [] and d.server._thread is None, "JARVIS_STT_ENGINE=google: nothing is started")
        check(d.hear(Google("hello")) == ("hello", "cloud"), "and Google is asked as before")
    with Desk(start=False) as d:
        d.hear(Google(DOWN))
        check(d.commands == [] and d.vosk == 1, "nobody called start(), as in every other harness: no program, no file")


def t_who_is_asked():
    with Desk() as d:
        g = Google("lock the screen")
        check(d.hear(g) == ("lock the screen", "cloud") and d.asked() == [], "auto: Google first, and that is all")
        check(d.hear(Google(DOWN)) == (HEARD, "local") and d.vosk == 0, "Google cannot be reached: Whisper, not Vosk")
        check(d.hear(Google(ValueError("odd"))) == (HEARD, "local"), "Google fails in another way: Whisper")
        n = len(d.asked())
        check(d.hear(Google(sr.UnknownValueError())) == ("", "cloud") and len(d.asked()) == n, "Google heard it and could not make it out: no guess")
        stt_route.CLOUD_PATIENCE_S, stt_route.CLOUD_PATIENCE_PER_S = 0.2, 0.0
        t = time.monotonic()
        got = d.hear(Google("too late", takes=1.5))
        check(got == (HEARD, "local") and time.monotonic() - t < 1.0, f"Google is slow: Whisper answers ({got}, {time.monotonic() - t:.2f} s)")
        silent = sr.AudioData(b"\0\0" * 16000, 16000, 2)
        check(d.hear(Google(DOWN), silent) == ("", "local") and d.vosk == 0, "nobody spoke: nothing, and Vosk may not guess either")
    with Desk(stt_engine="whisper") as d:
        g = Google("from google")
        check(d.hear(g) == (HEARD, "local") and g.asked == 0, "whisper: it is asked first, Google not at all")
        d.server._end()
        check(d.hear(g) == ("from google", "cloud") and g.asked == 1, "it is gone: Google")
        d.hear(Google(DOWN))
        check(d.vosk == 1, "both gone: Vosk")
    p = stt_route._patience
    with Desk() as d:
        check(p(sound(1000), 7.0) == 2.65 and p(sound(30000), 7.0) == 7.0 and p(sound(1000), 2.0) == 2.0, "Google gets 2.5 s and more for a long clip, never more than before")
        d.server._ready = False
        check(p(sound(1000), 7.0) == 7.0, "without Whisper the old limit stays")


def t_it_breaks_while_it_runs():
    with Desk() as d:
        d.server._process.kill()
        d.server._process.wait(5)
        check(d.hear(Google(DOWN)) == ("", "local") and d.vosk == 1, "it died: Vosk has this one")
        check(not d.server.ready(), "it is not asked again")
        d.hear(Google(DOWN))
        d.wait()
        check(len(d.commands) == 1, "not started again at once")
        d.server._begun_t -= whisper_stt.RETRY_S
        d.hear(Google(DOWN))
        d.wait()
        check(len(d.commands) == 2 and d.hear(Google(DOWN)) == (HEARD, "local"), "but later, and then it answers")
    with Desk(how="hangs") as d:
        whisper_stt.ANSWER_S = 0.3
        t = time.monotonic()
        d.hear(Google(DOWN))
        check(d.vosk == 1 and time.monotonic() - t < 3 and children() == [], "it does not answer: ended, Vosk")
    with Desk(how="fails") as d:
        d.hear(Google(DOWN))
        check(d.vosk == 1 and d.server.ready(), "one clip it cannot read is no reason to end it")


def t_a_stop_while_it_starts():
    with Desk(start=False) as d:
        d.server.start()
        while d.server._process is None and d.server._thread.is_alive():
            time.sleep(0.002)
        d.server.stop()
        check(children() == [] and not d.server.ready() and not d.server._thread.is_alive(), "nothing is left")
        check("whisper not used" not in d.log.getvalue(), "and it is not reported as a fault")


def t_the_program_ends_when_he_is_killed():
    """The test runs a second Python that starts the server, and kills that one the hard way.
    Not the python.exe of the venv: that is a launcher, and takes its whole family with it."""
    code = f'''
import site, sys, time
site.addsitedir({str(Path(np.__file__).parent.parent)!r})
sys.path.insert(0, {str(HERE)!r})
import test_whisper_stt as t
d = t.Desk(); d.__enter__()
print("PID", d.server._process.pid, file=sys.__stdout__, flush=True)
time.sleep(30)
'''
    python = getattr(sys, "_base_executable", None) or sys.executable
    parent = subprocess.Popen([python, "-X", "utf8", "-c", code], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONUTF8": "1"})
    pid = None
    for line in parent.stdout:
        if line.startswith("PID"):
            pid = int(line.split()[1])
            break
    check(pid is not None and psutil.pid_exists(pid), "it runs")
    parent.kill()
    parent.wait(5)
    end = time.monotonic() + 3
    while pid and psutil.pid_exists(pid) and time.monotonic() < end:
        time.sleep(0.02)
    check(pid is not None and not psutil.pid_exists(pid), "no cleanup could run, and it is gone all the same")


def t_what_it_is_told():
    with Desk(start=False, owner="ZORBLAX", city="Quuxville,IN") as d:
        text = whisper_stt.prompt()
        check("Zorblax" in text and "Quuxville" in text and ",IN" not in text, f"the owner and the city come from the settings ({text})")
        check(all(w in text for w in ("Jarvis", "YouTube", "Chrome", "Terminal", "VS Code")), "with the technical words")
        check(not re.search(r"\b(yes|yeah|ok|okay|sure|confirm|approve|bye|stop)\b", text, re.I), "and no word that could approve or end something: a cough would become it")
    with Desk(owner="ZORBLAX", whisper_prompt="My own words.") as d:
        d.hear(Google(DOWN))
        check(d.asked()[0]["prompt"] == "My own words.", "JARVIS_WHISPER_PROMPT replaces it, and it is sent with the clip")
        check(all("Zorblax" not in str(c) and "own words" not in str(c) for c in d.commands), "it is not in the command line, which every program can read")
    import sensors
    from background_monitor import OWNER_NAME
    for name in ("whisper_stt.py", "local_stt.py", "stt_route.py"):
        source = (HERE / "modules" / name).read_text(encoding="utf-8").lower()
        check(sensors.home_city().lower() not in source and OWNER_NAME.lower() not in source, f"{name} has no name and no home town in it")


def t_plain():
    for text, want in ((" Good evening, sir. How are you?\n", "Good evening sir How are you"), ("*thud*", ""), ("[Music]", ""), ("(laughs) Stop!", "Stop"),
                       (".", ""), ("It's 1.7, at 10:30.", "It's 1.7 at 10:30"), ("Open index.html, please", "Open index.html please"), ("یہ ہے", ""), ("", "")):
        check(whisper_stt.plain(text) == want, f"{text!r} is {want!r} ({whisper_stt.plain(text)!r})")


def t_wiring():
    with Desk() as d:
        check(local_stt.get_stt().transcribe_audio_data(sound(900).get_raw_data(), sample_rate=16000) == HEARD, "the old name leads to the new one")
        d.server.stop()
        try:
            local_stt.get_stt().transcribe_audio_data(b"")
            check(False, "without the server it raises")
        except RuntimeError:
            check(True, "without the server it raises")
    check("faster_whisper" not in (HERE / "modules" / "local_stt.py").read_text(encoding="utf-8"), "the package that was never there is not asked for")
    life = next(n for n in ast.parse((HERE / "main.py").read_text(encoding="utf-8")).body if getattr(n, "name", "") == "lifespan")
    guarded = [n for n in life.body if isinstance(n, ast.If) and "is_server_process" in ast.unparse(n.test) and "whisper_stt.server.start(" in ast.unparse(n)]
    text = ast.unparse(life)
    check(len(guarded) == 1 and text.count("whisper_stt.server.start(") == 1, "main starts it once, and only as the server")
    check("asyncio.to_thread(whisper_stt.server.stop)" in text and text.index("_VOICE_SESSION.close()") < text.index("whisper_stt.server.stop"), "and ends it after the voice session")
    check("jarvis-backend/models/whisper/" in (HERE.parent / ".gitignore").read_text(encoding="utf-8").splitlines(), "git ignores the program and the model")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
    check(children() == [], "no program is left")
    check(str(config.get_settings().jarvis_log_dir) == _TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
