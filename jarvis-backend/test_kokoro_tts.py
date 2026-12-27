import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_kokoro_tts.py - the voice made on this machine: as a stand-in for the cloud voice, which
is the default (M1B.3), and as his own voice (M1B.2).

Real: modules/kokoro_tts, the speech engine, the mixer (SDL writes to nowhere), the level
meter, the AEC reference. Not real: the model (a tone of the right length), the cloud voice
(a tone as well), the Windows voice, the free RAM. No model file is opened, no network, no
sound, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_kokoro_tts.py
"""
import ast
import asyncio
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
import traceback
import types
import wave
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-kokoro-", ignore_cleanup_errors=True)
os.environ.update(JARVIS_LOG_DIR=_TMP.name, JARVIS_LOG_JSONL="false", SDL_AUDIODRIVER="dummy")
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

import speaker  # noqa: E402
from modules import kokoro_tts, ram_budget  # noqa: E402

LINE = "All systems are ready now. The lights are off."
ONE, TWO = "All systems are ready now.", "The lights are off."
VARS = ("JARVIS_TTS_ENGINE", "JARVIS_KOKORO_VOICE", "JARVIS_KOKORO_SPEED", "JARVIS_TTS_LEGACY",
        "JARVIS_KOKORO_PRONUNCIATIONS")
_OUT = sys.stdout                       # a Desk catches what is printed inside it
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=_OUT)


def tone(seconds, hz=440.0, level=0.4):
    t = np.arange(int(kokoro_tts.RATE * seconds)) / kokoro_tts.RATE
    return (level * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def wav_of(audio, rate=kokoro_tts.RATE):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((audio * 32767).astype("<i2").tobytes())
    return out.getvalue()


class Engine:
    """In place of the model. `takes` seconds for a clip of `length` seconds."""
    voices = {"bm_george", "bm_daniel", "bm_lewis"}
    takes, length, broken = 0.0, 0.06, None
    made: list = []

    def __init__(self):
        self.asked, self.stopped, self.closed = [], 0, False
        Engine.made.append(self)

    def create(self, job, text, voice, speed):
        self.asked.append((text, voice, round(speed, 3)))
        brake = job.options(lambda: types.SimpleNamespace(terminate=False))
        end = time.monotonic() + self.takes
        while time.monotonic() < end:
            if brake.terminate:
                self.stopped += 1
                raise RuntimeError("terminate flag")
            time.sleep(0.002)
        if self.broken is not None:
            raise self.broken
        return tone(self.length)

    def close(self):
        self.closed = True


class Desk:
    """speaker.py with the fakes in place, and everything put back afterwards. The local voice
    is his own (auto) unless tts_engine says otherwise; None = the variable is not set."""

    def __init__(self, free_mb=6000, files=True, cloud=True, start=True, engine=Engine, pauses=(), **env):
        self.pauses = pauses                # none, or each sentence costs the harness 0.25 s
        env = {n: v for n, v in {"tts_engine": "auto", **env}.items() if v is not None}
        self.edge_takes, self.read = 0.0, []
        self.free_mb, self.files, self.cloud, self.start = free_mb, files, cloud, start
        self.engine, self.env, self.edge, self.sapi, self.log = engine, env, [], [], io.StringIO()

    def __enter__(self):
        self.saved = [(kokoro_tts, n, getattr(kokoro_tts, n)) for n in ("_Engine", "_into_cache", "MODEL", "VOICES", "voice", "_PAUSE_S", "READ_WAIT_S", "WAIT_S", "RETRY_S")]
        self.saved += [(ram_budget, "available_gb", ram_budget.available_gb)]
        self.saved += [(speaker, n, getattr(speaker, n)) for n in ("_synth_mp3", "_offline_wav", "_offline_warned", "_publish_level", "push_reference_pcm")]
        self.saved += [(speaker._PygameOutput, "_prepad_ms", speaker._PygameOutput._prepad_ms)]
        self.old = {n: os.environ.pop(n, None) for n in VARS}
        os.environ.update({"JARVIS_" + n.upper(): v for n, v in self.env.items()})
        config.get_settings.cache_clear()
        there = Path(_TMP.name) / "model.bin"
        there.write_bytes(b"x")
        gone = Path(_TMP.name) / "not-there.onnx"
        kokoro_tts._Engine, kokoro_tts._into_cache = self.engine, self.read.append
        kokoro_tts.MODEL, kokoro_tts.VOICES = (there if self.files else gone), there
        kokoro_tts.voice = kokoro_tts.LocalVoice()
        ram_budget.available_gb = lambda: self.free_mb / 1024
        Engine.takes, Engine.length, Engine.broken, Engine.made = 0.0, 0.06, None, []
        kokoro_tts._PAUSE_S = dict(self.pauses)
        speaker._PygameOutput._prepad_ms = lambda self_: 0
        speaker._PHRASE_CACHE.clear()
        speaker._offline_warned = False

        async def edge(text, pitch, rate):
            self.edge.append(text)
            await asyncio.sleep(self.edge_takes)
            if not self.cloud:
                raise RuntimeError("no cloud today")
            return wav_of(tone(0.06, 300.0))

        def sapi(text):
            self.sapi.append(text)
            return wav_of(tone(0.06, 200.0), 22050)
        speaker._synth_mp3, speaker._offline_wav = edge, sapi
        self.quiet = contextlib.redirect_stdout(self.log)
        self.quiet.__enter__()
        self.voice = kokoro_tts.voice
        if self.start:
            self.voice.start()
            self.voice._loading and self.voice._loading.result(5)
        return self

    def __exit__(self, *exc):
        self.voice.unload()
        self.quiet.__exit__(*exc)
        for where, name, value in self.saved:
            setattr(where, name, value)
        for n in VARS:
            os.environ.pop(n, None)
            if self.old[n] is not None:
                os.environ[n] = self.old[n]
        config.get_settings.cache_clear()
        speaker._PHRASE_CACHE.clear()

    def say(self, text=LINE):
        asyncio.run(asyncio.wait_for(speaker.speak_text(text), 10))
        return self

    @property
    def local(self):
        """What the local voice said, without the sentence it warms up on."""
        return [t for t, _v, _s in Engine.made[-1].asked[1:]] if Engine.made else []


def t_auto_uses_the_local_voice():
    with Desk() as d:
        d.say()
        check(d.local == [ONE, TWO] and d.edge == [] and d.sapi == [], f"auto: kokoro says it, sentence by sentence ({d.local}, {d.edge})")
        check(Engine.made[-1].asked[1][1:] == ("bm_george", 1.04), f"George, a touch brisker in his normal mood ({Engine.made[-1].asked[1]})")
        lines = [x for x in d.log.getvalue().splitlines() if x.startswith("[TTS]") and "first_clip" in x]
        check(len(lines) == 1 and lines[0].startswith("[TTS] kokoro bm_george first_clip=") and lines[0].endswith("ms"),
              f"one line with the time of the first clip ({lines})")
        check(ONE not in "".join(lines), "and without his words")


def t_who_speaks_for_each_choice():
    for choice, who in (("kokoro", "local"), ("AUTO", "local"), ("edge", "edge"), ("sapi", "sapi"), (None, "edge"), ("", "edge"), ("nonsense", "edge")):
        with Desk(tts_engine=choice) as d:
            d.say()
            said = {"local": d.local, "edge": d.edge, "sapi": d.sapi}
            check(said[who] == [ONE, TWO] and sum(map(bool, said.values())) == 1, f"{choice!r}: {who} says all of it ({said})")
            if who != "local":
                check(Engine.made == [], f"{choice!r}: no model is loaded")
            check("UNAVAILABLE" not in d.log.getvalue(), f"{choice!r}: nothing is reported as an outage")
    with Desk(tts_legacy="1", cloud=False) as d:
        d.say(ONE)
        check(Engine.made == [] and not d.voice.wanted(), "the old pipeline cannot use it, so it is never loaded")
    with Desk(tts_engine="sapi", cloud=False) as d:
        d.say(ONE)
        check(Engine.made == [] and d.edge == [], "nor when Windows is meant to speak")


def t_by_default_nothing_is_loaded_until_the_cloud_voice_fails():
    asked = []
    real = ram_budget.can_load_local_model
    ram_budget.can_load_local_model = lambda ram, vram=0: asked.append((ram, vram)) or real(ram, vram)
    try:
        with Desk(tts_engine=None) as d:
            d.say()
            check(d.edge == [ONE, TWO] and d.sapi == [], f"Edge says it ({d.edge})")
            check(Engine.made == [] and d.read == [] and asked == [] and d.voice._loading is None and d.voice._pool is None,
                  "no model, no file, no thread, no question about RAM")
            d.cloud = False
            d.edge.clear()
            d.say()
            check(d.local == [ONE, TWO] and d.sapi == [], f"Edge fails: George says the same line ({d.local}, {d.sapi})")
            check(len(Engine.made) == 1 and asked == [(kokoro_tts.NEED_RAM_MB, 0)], f"loaded once, after the guard agreed ({len(Engine.made)}, {asked})")
            log = d.log.getvalue()
            check(log.count("CLOUD VOICE UNAVAILABLE") == 1 and "local Kokoro voice" in log, "the log says so, once, and who speaks")
            check(log.count("first_clip=") == 1, "with the time of his first clip")
            d.edge.clear()
            d.say()
            check(d.edge == [ONE] or d.edge == [ONE, TWO], f"the next line asks Edge first ({d.edge})")
            check(d.local[2:] == [ONE, TWO] and len(Engine.made) == 1, "and the model is still there when that fails")
            d.cloud = True
            d.edge.clear()
            d.say()
            check(d.edge == [ONE, TWO] and len(d.local) == 4, f"Edge is back: Edge says all of it ({d.edge})")
            check("answering again" in d.log.getvalue(), "and the log says that too")
    finally:
        ram_budget.can_load_local_model = real


def t_no_stand_in_either_then_windows():
    for label, kw, why in (("RAM is tight", dict(free_mb=1500), "[RAM] local model not loaded"), ("no model file", dict(files=False), "not in models/kokoro")):
        with Desk(tts_engine=None, cloud=False, **kw) as d:
            d.say()
            d.say(ONE)
            check(d.sapi == [ONE, TWO, ONE] and Engine.made == [], f"{label}: Windows says it ({d.sapi})")
            check(d.log.getvalue().count(why) == 1, f"{label}: tried once, not for every sentence")
            check("offline Windows voice" in d.log.getvalue(), f"{label}: the log names Windows")
            d.free_mb, kokoro_tts.MODEL, kokoro_tts.RETRY_S = 6000, kokoro_tts.VOICES, 0.0
            d.say(ONE)
            check(d.local == [ONE] and len(d.sapi) == 3, f"{label}: tried again later, and there he is ({d.local})")
    with Desk(tts_engine=None, cloud=False) as d:
        Engine.broken = RuntimeError("bad day")
        d.say(ONE)
        check(d.sapi == [ONE] and Engine.made[-1].asked[1:] == [] and "kokoro not used" in d.log.getvalue(), "the model does not work: Windows")
    with Desk(tts_engine=None, cloud=False) as d:
        d.voice._begin()
        d.voice._loading.result(5)
        Engine.broken = RuntimeError("bad day")
        d.say(ONE)
        check(d.sapi == [ONE] and d.local == [ONE], f"it fails as well: Windows, after one attempt ({d.local}, {d.sapi})")
    with Desk(tts_engine=None, cloud=False, start=False) as d:
        d.say(ONE)
        check(d.sapi == [ONE] and Engine.made == [] and d.read == [], "nobody called start(), as in every other harness: no file is looked at")
    with Desk(cloud=False) as d:
        Engine.broken = RuntimeError("bad day")
        d.say(ONE)
        check(d.sapi == [ONE] and d.local == [ONE], f"auto: the voice that has just failed is not asked again ({d.local})")


def t_a_slow_load_does_not_keep_him_silent():
    class Slow(Engine):
        def __init__(self):
            time.sleep(0.6)
            super().__init__()
    with Desk(tts_engine=None, cloud=False, engine=Slow) as d:
        kokoro_tts.READ_WAIT_S = 0.1
        d.say(ONE)
        check(d.local == [ONE] and d.sapi == [], f"the file was in memory: worth waiting for ({d.local}, {d.sapi})")
    with Desk(tts_engine=None, cloud=False) as d:
        kokoro_tts.READ_WAIT_S, kokoro_tts._into_cache = 0.1, lambda path: time.sleep(0.8)
        t = time.monotonic()
        d.say(ONE)
        took = time.monotonic() - t
        check(d.sapi == [ONE] and took < 0.6, f"it comes from a slow disk: Windows speaks at once ({took:.2f} s)")
        asyncio.run(d.voice.settled())
        d.say(TWO)
        check(d.local == [TWO] and d.sapi == [ONE], f"and the next line is George's ({d.local})")
    with Desk(tts_engine=None, cloud=False, engine=Slow) as d:
        kokoro_tts.READ_WAIT_S = kokoro_tts.WAIT_S = 0.2
        t = time.monotonic()
        d.say(ONE)
        took = time.monotonic() - t
        check(d.sapi == [ONE] and took < 0.55, f"Windows speaks after WAIT_S ({took:.2f} s)")
        asyncio.run(d.voice.settled())
        d.say(TWO)
        check(d.local == [TWO] and d.sapi == [ONE], f"the next line is George's ({d.local})")
    with Desk(tts_engine=None, cloud=False, engine=Slow) as d:
        async def go():
            task = asyncio.ensure_future(speaker.speak_text(ONE))
            await asyncio.sleep(0.2)
            t = time.monotonic()
            speaker.stop_audio("voice")
            await asyncio.wait_for(task, 2)
            return time.monotonic() - t
        back = asyncio.run(go())
        check(back < 0.15 and d.sapi == [], f"a stop while it loads is obeyed at once ({back * 1000:.0f} ms)")
        asyncio.run(d.voice.settled())
        check(d.local == [], "and nothing is said afterwards")
    with Desk(tts_engine=None, cloud=False, engine=Slow) as d:
        async def leave():
            task = asyncio.ensure_future(speaker.speak_text(ONE))
            await asyncio.sleep(0.2)
            await asyncio.to_thread(d.voice.unload)
            await asyncio.wait_for(task, 2)
        asyncio.run(leave())
        check(d.local == [] and d.voice._engine is None and d.voice._pool is None, "the server stops during the load: nothing stays")


def t_a_cloud_that_only_times_out_is_left_alone_for_a_while():
    with Desk(tts_engine=None, cloud=False) as d:
        d.edge_takes = 0.1
        d.say(ONE)
        check(d.voice.leads() and not d.voice.wanted(), "0.1 s were lost: he leads for 1 s")
        d.edge.clear()
        d.say()
        check(d.edge == [] and d.local == [ONE, ONE, TWO], f"nobody waits for Edge again ({d.edge}, {d.local})")
        d.cloud, d.voice._hold_t = True, time.monotonic()
        d.say(ONE)
        check(d.edge == [ONE], "then Edge is asked, and says it")
        asyncio.run(d.voice.stand_in(1000.0))
        check(119 < d.voice._hold_t - time.monotonic() <= kokoro_tts.HOLD_MAX_S, "two minutes at most")


def t_a_silent_cloud_is_a_failed_cloud():
    def cloud(*steps):
        """Each attempt: how many pieces come before it goes silent."""
        steps, tries = list(steps), []

        class Comm:
            def __init__(self, text, voice, **kw):
                self.n = steps.pop(0)
                tries.append(kw)

            async def stream(self):
                for _ in range(self.n):
                    yield {"type": "audio", "data": b"x" * 10}
                await asyncio.sleep(30)
        return Comm, tries

    real, limit = speaker.edge_tts.Communicate, speaker._EDGE_SILENT_S
    speaker._EDGE_SILENT_S = 0.1
    try:
        for n in (0, 3):
            speaker.edge_tts.Communicate, tries = cloud(n, n)
            t, got = time.monotonic(), None
            try:
                asyncio.run(asyncio.wait_for(speaker._synth_mp3(ONE, "+0Hz", "+0%"), 5))
            except Exception as e:  # noqa: BLE001
                got = type(e)
            check(got is TimeoutError and time.monotonic() - t < 1 and len(tries) == 1, f"silent after {n} pieces: given up once, not asked twice ({got}, {len(tries)})")
    finally:
        speaker.edge_tts.Communicate, speaker._EDGE_SILENT_S = real, limit
    check(limit > 4.4, "the limit is longer than the slowest clip in the logs")


def t_the_cloud_breaks_off_in_the_middle():
    with Desk(tts_engine=None, cloud=False) as d:
        async def go():
            live = speaker._LiveAudio()
            live.clip = speaker._Clip(b"", live.ref, 1.0)
            fetch = asyncio.get_running_loop().create_future()
            fetch.set_exception(RuntimeError("socket closed"))
            await speaker._finish_live(live, fetch, ONE)
            return len(live.native) / live.freq
        heard = asyncio.run(go())
        check(d.local == [ONE] and d.sapi == [] and heard > 0.05, f"George says the line, not Windows ({d.local}, {d.sapi}, {heard:.2f} s)")


def t_names_are_said_with_a_ch():
    s = kokoro_tts.spoken
    for word, want in (("Achha", "Atcha"), ("Acchha", "Atcha"), ("Pichhola", "Pitchola"), ("Chhota", "Chota"), ("Panchhi", "Panchi"),
                       ("Kutchh", "Kutch"), ("ACHHA", "ATCHA"), ("CHHOTA", "CHOTA"), ("Archive", "Archive"), ("much", "much")):
        check(s(word) == want, f"{word} is read as {want} ({s(word)})")
    with Desk(tts_engine=None, cloud=False, kokoro_pronunciations="Pichhola = Pitch-ola; Goa=Go-ah;;broken;=x;y=; C+=C plus") as d:
        d.say("Pichhola's lake, goa and Goan C+ food.")
        check(" ".join(d.local) == "Pitch-ola's lake, Go-ah and Goan C plus food.", f"the owner's own list comes first, whole words only ({d.local})")
        check("Pichhola's lake" in d.log.getvalue() and "Pitch-ola" not in d.log.getvalue(), "the log keeps the real spelling")
    with Desk(cloud=True, tts_engine=None) as d:
        d.say("Achha, Sir.")
        check(d.edge == ["Achha, Sir."], "Edge gets the real spelling, it needs no help")
    source = (HERE / "modules" / "kokoro_tts.py").read_text(encoding="utf-8").lower()
    import sensors
    from background_monitor import OWNER_NAME
    check(sensors.home_city().lower() not in source and OWNER_NAME.lower() not in source, "no name and no home town is in the source")


def t_when_it_may_not_be_loaded_edge_speaks():
    for label, kw, why in (("RAM is tight", dict(free_mb=1500), "[RAM] local model not loaded"), ("no model file", dict(files=False), "not in models/kokoro")):
        for choice in ("auto", "kokoro"):
            with Desk(tts_engine=choice, **kw) as d:
                d.say()
                check(Engine.made == [] and d.edge == [ONE, TWO] and d.sapi == [], f"{label}, {choice}: Edge says it ({d.edge})")
                check(d.log.getvalue().count(why) == 1, f"{label}, {choice}: the log says why, once")
    asked = []
    real = ram_budget.can_load_local_model
    ram_budget.can_load_local_model = lambda ram, vram=0: asked.append((ram, vram)) or real(ram, vram)
    try:
        with Desk() as d:
            pass
    finally:
        ram_budget.can_load_local_model = real
    check(asked == [(kokoro_tts.NEED_RAM_MB, 0)], f"the guard is asked before the load, for RAM only ({asked})")

    class NoLoad(Engine):
        def __init__(self):
            raise OSError("damaged file")
    with Desk(engine=NoLoad) as d:
        d.say()
        check(d.edge == [ONE, TWO] and "OSError" in d.log.getvalue(), "a damaged model: Edge says it")
    with Desk(free_mb=1500, cloud=False) as d:
        d.say()
        check(d.sapi == [ONE, TWO], f"no RAM and no cloud: Windows says it ({d.sapi})")


def t_a_failure_while_speaking():
    with Desk() as d:
        Engine.broken = RuntimeError("bad day")
        d.say()
        check(d.edge == [ONE, TWO], f"the line is said by Edge, nothing is lost ({d.edge})")
        check(len(d.local) <= 2, "one failure is enough for this line")
        Engine.broken = None
        d.edge.clear()
        d.say(ONE)
        check(d.local[-1] == ONE and d.edge == [], "the next line is his own voice again")
        Engine.broken = RuntimeError("bad day")
        for _ in range(kokoro_tts.MAX_FAILS + 1):
            d.say(ONE)
        n = len(d.local)
        d.say(ONE)
        check(len(d.local) == n and not d.voice.wanted(), "after three in a row it is left alone")
        check(d.log.getvalue().count("times in a row") == 1, "and the log says so once")
    with Desk() as d:
        Engine.broken = ValueError("nothing to pronounce")
        for _ in range(kokoro_tts.MAX_FAILS + 1):
            d.say(ONE)
        check(d.voice.wanted() and len(d.edge) == kokoro_tts.MAX_FAILS + 1, "a text it cannot say is no failure of the voice")
    with Desk(cloud=False) as d:
        Engine.broken = RuntimeError("bad day")
        d.say(ONE)
        check(d.sapi == [ONE], f"local and cloud both fail: Windows says it ({d.sapi})")


def t_while_it_loads():
    class Slow(Engine):
        def __init__(self):
            time.sleep(0.4)
            super().__init__()
    for choice, who in (("auto", "edge"), ("kokoro", "local")):
        with Desk(engine=Slow, start=False, tts_engine=choice) as d:
            t = time.monotonic()
            d.voice.start()
            check(time.monotonic() - t < 0.1, f"{choice}: start() does not wait")
            d.say()
            check((d.edge if who == "edge" else d.local) == [ONE, TWO], f"{choice}: his first line comes from {who} ({d.edge}, {d.local})")
            asyncio.run(d.voice.settled())
            d.say(ONE)
            check(d.local[-1:] == [ONE], f"{choice}: and the next from the local voice")
    with Desk(start=False) as d:
        d.say()
        check(Engine.made == [] and d.edge == [ONE, TWO], "nobody called start(): no file is looked at, Edge speaks")


def t_the_sound_reaches_the_echo_canceller_and_the_ring():
    frames, pushed = [], []
    with Desk(pauses=kokoro_tts._PAUSE_S) as d:
        real = speaker.push_reference_pcm
        speaker.push_reference_pcm = lambda s, *a, **k: (pushed.extend(int(x) for x in s), real(s, *a, **k))[1]
        speaker._publish_level = lambda uid, levels, closing: frames.append((time.monotonic(), levels, closing))
        speaker._meter._publish = speaker._publish_level
        Engine.length = 1.0
        d.say(ONE)
        clip = asyncio.run(speaker._synth_clip(ONE, "-2Hz", "+0%"))
    x = np.asarray(pushed)
    check(clip.local and clip.fmt == "wav" and clip.pcm.dtype == np.int16, "a WAV clip with 16-bit samples for the reference")
    check(abs(len(clip.pcm) - 1.25 * 16000) <= 32, f"at 16 kHz, with a quarter second of pause after a sentence ({len(clip.pcm)})")
    check(len(x) == len(clip.pcm) and np.array_equal(x, clip.pcm), "every sample that is played is in the reference, once and in order")
    peak = np.fft.rfftfreq(16000, 1 / 16000)[np.argmax(np.abs(np.fft.rfft(x[:16000])))]
    check(abs(peak - 440) < 2 and abs(np.abs(x).max() / 32767 - 0.4) < 0.02, f"in the right pitch and loudness ({peak} Hz, {np.abs(x).max()})")
    live = [f for _t, f, closing in frames if not closing and f["rms"] > 0.05]
    check(len(live) >= 10 and all(len(f["bands"]) == 8 for f in live), f"the ring gets eight bands while he speaks ({len(live)} frames)")
    check(all(int(np.argmax(f["bands"])) == 3 for f in live), "and 440 Hz lights the band it belongs to")
    check(frames[-1][2] and frames[-1][1] == {"rms": 0.0, "peak": 0.0, "bands": [0.0] * 8}, "the last frame is zeros")


def t_a_stop_ends_everything_at_once():
    frames = []

    async def go(d, wait):
        task = asyncio.ensure_future(speaker.speak_text(LINE))
        await asyncio.wait_for(wait(), 5)
        t = time.monotonic()
        speaker.stop_audio("voice")
        dark = [x for x in frames if x[0] >= t and x[2]]
        await asyncio.wait_for(task, 2)
        return t, dark, time.monotonic() - t

    with Desk() as d:                                       # in the middle of a sentence
        speaker._meter._publish = lambda uid, levels, closing: frames.append((time.monotonic(), levels, closing))
        Engine.length = 2.0

        async def heard():
            while not any(f["rms"] > 0.05 for _t, f, _c in frames):
                await asyncio.sleep(0.005)
        t, dark, back = asyncio.run(go(d, heard))
        check(len(dark) == 1 and dark[0][1]["rms"] == 0.0 and dark[0][0] - t < 0.01, "the zero frame is out before stop_audio returns")
        check(back < 0.15, f"and he is quiet at once ({back * 1000:.0f} ms)")
        time.sleep(0.1)
        check(not [x for x in frames if x[0] > dark[0][0]], "nothing follows it")
    with Desk() as d:                                       # while the clip is still being made
        Engine.takes = 3.0

        async def working():
            while not d.local:
                await asyncio.sleep(0.005)
        _t, _dark, back = asyncio.run(go(d, working))
        check(back < 0.15, f"a stop does not wait for the model ({back * 1000:.0f} ms)")
        time.sleep(0.05)
        check(Engine.made[-1].stopped == 1 and d.local == [ONE], f"the work itself is ended, and the next sentence never begins ({Engine.made[-1].stopped}, {d.local})")
        check(d.edge == [] and d.voice._fails == 0, "a stop is no failure, and Edge does not say the rest")
        Engine.takes = 0.0
        d.say(ONE)
        check(d.local[-1] == ONE, "the next line is said as always")


def t_unload_when_the_server_stops():
    before = threading.active_count()
    with Desk() as d:
        made = Engine.made[-1]
        Engine.takes = 3.0

        async def go():
            j = asyncio.ensure_future(d.voice.say(ONE))
            queued = asyncio.ensure_future(d.voice.say(TWO))
            await asyncio.sleep(0.1)
            t = time.monotonic()
            await asyncio.to_thread(d.voice.unload)
            took = time.monotonic() - t
            return took, await asyncio.gather(j, queued, return_exceptions=True)
        took, got = asyncio.run(asyncio.wait_for(go(), 5))
        check(took < 0.5, f"it does not wait for a running clip ({took * 1000:.0f} ms)")
        check(isinstance(got[0], kokoro_tts.Stopped) and isinstance(got[1], BaseException), f"both clips end ({got})")
        check(got[0].__context__ is None, "and the error that is left does not hold the model")
        check(made.closed and d.voice._engine is None and d.voice._pool is None, "the model is let go")
        check(not d.voice.wanted(), "and nobody asks it any more")
        d.voice.unload()
        check(True, "a second unload does no harm")
        Engine.takes = 0.0
        d.say(ONE)
        check(d.edge == [ONE], "a line after it is Edge's")
    check(not [t for t in threading.enumerate() if t.name.startswith("tts-kokoro")], f"no thread is left ({before})")


def t_voice_and_speed_from_the_environment():
    for name, want in (("bm_daniel", "bm_daniel"), ("BM_LEWIS", "bm_lewis"), ("", "bm_george"), ("am_adam", "bm_george"), ("../x", "bm_george"), ("bm_nobody", "bm_george")):
        with Desk(kokoro_voice=name) as d:
            d.say(ONE)
            check(Engine.made[-1].asked[-1][1] == want, f"voice {name!r} gives {want} ({Engine.made[-1].asked[-1]})")
    for value, want in (("1.2", 1.248), ("9", 2.0), ("0.1", 0.52), ("quick", 1.04), ("nan", 1.04), ("", 1.04)):
        with Desk(kokoro_speed=value) as d:
            d.say(ONE)
            check(Engine.made[-1].asked[-1][2] == want, f"speed {value!r} with the mood's 4 % gives {want} ({Engine.made[-1].asked[-1][2]})")


def t_the_wake_answer_is_kept_in_his_voice():
    with Desk() as d:
        n = asyncio.run(speaker.prewarm_phrases())
        check(n == 2 and d.local == list(speaker.CACHED_PHRASES) and d.edge == [], f"'Yes, sir?' is made by the local voice ({n}, {d.local})")
        d.say("Yes, sir?")
        check(len(d.local) == 2, "and played from memory")
    with Desk(tts_engine=None) as d:
        asyncio.run(speaker.prewarm_phrases())
        d.cloud, d.edge_takes = False, 0.1
        d.say(ONE)
        d.edge.clear()
        d.say("Yes, sir?")
        check(d.voice.leads() and d.local == [ONE] and d.edge == [], f"in an outage Edge's copy is still played ({d.local}, {d.edge})")
        speaker._PHRASE_CACHE.clear()
        d.say("Yes, sir?")
        check(d.local[-1] == "Yes, sir?" and not speaker._PHRASE_CACHE, "a copy by the stand-in is said, but not kept")
    with Desk(start=False) as d:
        asyncio.run(speaker.prewarm_phrases())
        check(d.edge == list(speaker.CACHED_PHRASES), "without the local voice it is Edge's")
        d.voice.start()
        d.voice._loading.result(5)
        d.say("Yes, sir?")
        check(d.local == ["Yes, sir?"], f"once the local voice is there, Edge's copy is replaced ({d.local})")


def t_long_lines_and_spelling():
    long = "Your calendar is clear until four this afternoon, the parcel has arrived at the front door, and I have taken the liberty of dimming the lights in the study."
    cut = speaker._split_long(long, kokoro_tts.MAX_CHARS)
    check(" ".join(cut) == long and max(map(len, cut)) <= kokoro_tts.MAX_CHARS and cut[0].endswith(","), f"cut at a comma, nothing lost ({cut})")
    words = "word " * 60
    cut = speaker._split_long(words.strip(), 100)
    check(" ".join(cut) == words.strip() and max(map(len, cut)) <= 100, "without a comma: between words")
    check(speaker._split_long("x" * 300, 100) == ["x" * 300] and speaker._split_long("short.", 100) == ["short."], "one endless word, or a short line, stays whole")
    with Desk() as d:
        d.say(long)
        check(max(map(len, d.local)) <= kokoro_tts.MAX_CHARS and " ".join(d.local) == long, f"the local voice gets pieces ({[len(x) for x in d.local]})")
    with Desk(tts_engine="edge") as d:
        d.say(long)
        check(len(d.edge) == 2, f"Edge gets what it always got ({[len(x) for x in d.edge]})")
    with Desk(tts_engine="edge", cloud=False) as d:
        got = asyncio.run(speaker._synth_clip(long, "+0Hz", "+0%"))
        with wave.open(io.BytesIO(got.mp3)) as w:
            n = w.getnframes()
        check(len(d.local) > 1 and max(map(len, d.local)) <= kokoro_tts.MAX_CHARS and " ".join(d.local) == long, f"a long line that Edge fails is cut up too ({[len(x) for x in d.local]})")
        check(abs(n - len(d.local) * 0.06 * kokoro_tts.RATE) < 5 and abs(got.duration - n / kokoro_tts.RATE) < 0.001, f"and is one clip again ({n})")
    with Desk() as d:
        d.say("I am J.A.R.V.I.S. at 12 km/h.")
        check(d.local == ["I am Jarvis at 12 kilometres an hour."] or d.local == ["I am Jarvis", "at 12 kilometres an hour."], f"he does not spell his name ({d.local})")


def t_main_starts_and_ends_it():
    life = next(n for n in ast.parse((HERE / "main.py").read_text(encoding="utf-8")).body if getattr(n, "name", "") == "lifespan")
    guarded = [n for n in life.body if isinstance(n, ast.If) and "is_server_process" in ast.unparse(n.test)
               and "kokoro_tts.voice.start()" in ast.unparse(n)]
    text = ast.unparse(life)
    check(len(guarded) == 1 and text.count("kokoro_tts.voice.start()") == 1, "start() is called once at boot, by the server only")
    check(text.index("kokoro_tts.voice.start()") < text.index("_build_voice_session("), "before the microphone opens")
    check(text.index("_VOICE_SESSION.close()") < text.index("kokoro_tts.voice.unload"), "and unloaded after the voice session")
    ignored = (HERE.parent / ".gitignore").read_text(encoding="utf-8").splitlines()
    check({"jarvis-backend/models/kokoro/", "jarvis-backend/models/whisper/", "jarvis-backend/logs/"} <= set(ignored), "git ignores the models and the auditions")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        _publish = speaker._meter._publish
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
        finally:
            speaker._meter._publish = _publish
    check("kokoro_onnx" not in sys.modules, "the real package was never imported")
    check(str(config.get_settings().jarvis_log_dir) == _TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
