"""WP-2.3 harness: hub utterance capture + vosk offline leg. Zero mic/network/model."""
import modules.utf8_stdout  # noqa: F401
import ast
import queue
import re
import sys
import traceback
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
passed = 0
total = 0
FS = 320  # 20 ms @ 16 kHz


def check(cond, name):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name}")


def group(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        global total
        total += 1
        print(f"  FAIL {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)


def speech(sec):
    t = np.arange(FS)
    f = (3000 * np.sin(t * 0.3)).astype(np.int16)
    return [f.copy() for _ in range(int(round(sec / 0.02)))]


def silence(sec):
    return [np.zeros(FS, dtype=np.int16) for _ in range(int(round(sec / 0.02)))]


class FakeHub:
    state = "running"

    def __init__(self, script, floor=0.001, preroll_val=777):
        self.q = queue.Queue()
        for f in script:
            self.q.put(f)
        self.total = len(script)
        self.floor = floor
        self.preroll_val = preroll_val
        self.tapped = []
        self.untapped = []

    def tap(self, name, maxframes=500):
        self.tapped.append(name)
        return self.q

    def untap(self, name):
        self.untapped.append(name)

    def recent(self, seconds):
        return np.full(int(seconds * 16000), self.preroll_val, dtype=np.int16)

    def noise_floor(self):
        return self.floor

    def consumed(self):
        return self.total - self.q.qsize()


import recorder  # noqa: E402

KW = dict(pause_s=2.5, phrase_limit_s=30.0, start_timeout_s=12.0, provisional_s=0.7,
          idle_timeout_s=0.05)


def dur(audio):
    return len(audio.get_raw_data()) / 2 / 16000


def t_pauses():
    hub = FakeHub(speech(1.0) + silence(2.0) + speech(1.0) + silence(3.0))
    audio, why = recorder.capture_utterance(hub, **KW)
    check(why == "ok" and audio is not None, "2.0 s mid-sentence pause: capture ends only at the final silence")
    check(audio is not None and dur(audio) > 6.0, "2.0 s pause: both halves are in the audio")
    check(hub.q.qsize() == 0 or hub.consumed() >= 1.0 / 0.02 * 6.4, "2.0 s pause: second half was consumed")

    hub = FakeHub(speech(1.0) + silence(2.6) + speech(1.0) + silence(3.0))
    audio, why = recorder.capture_utterance(hub, **KW)
    check(why == "ok" and audio is not None and dur(audio) < 4.5, "2.6 s silence ends the utterance")
    check(hub.q.qsize() > 50, "2.6 s: the second burst was left unread")
    check(hub.tapped == ["capture"] and hub.untapped == ["capture"], "tap taken and released")

    hub = FakeHub(speech(1.0) + silence(1.0) + speech(1.0) + silence(3.0))
    audio, why = recorder.capture_utterance(hub, **KW)
    check(audio is not None and dur(audio) > 5.0, "1.0 s pause does not end capture")


def t_limit_and_timeout():
    hub = FakeHub(speech(40.0))
    audio, why = recorder.capture_utterance(hub, **KW)
    check(why == "limit" and audio is not None, "long monologue stops at the phrase limit")
    check(audio is not None and 29.5 <= dur(audio) <= 31.0, "phrase limit is 30 s of speech (+ pre-roll)")

    hub = FakeHub(silence(13.0))
    audio, why = recorder.capture_utterance(hub, **KW)
    check(audio is None and why == "timeout", "silence for the start timeout returns no audio")
    check(abs(hub.consumed() * 0.02 - 12.0) < 0.1, "start timeout is 12 s")

    hub = FakeHub([])
    audio, why = recorder.capture_utterance(hub, **KW)
    check(audio is None and why == "dead", "a hub with no frames does not hang")


def t_preroll_and_shape():
    hub = FakeHub(speech(0.5) + silence(3.0))
    audio, why = recorder.capture_utterance(hub, **KW)
    raw = np.frombuffer(audio.get_raw_data(), dtype=np.int16)
    check(int((raw[:4800] == 777).all()), "pre-roll from hub.recent() leads the audio")
    check(audio.sample_rate == 16000 and audio.sample_width == 2, "AudioData is 16 kHz int16")
    check(len(audio.get_raw_data()) % 2 == 0 and raw.dtype == np.int16, "raw data is whole int16 samples")
    import speech_recognition as sr
    check(isinstance(audio, sr.AudioData), "AudioData type the STT path consumes")

    hub = FakeHub(silence(1.0) + speech(0.5) + silence(3.0))
    audio, _ = recorder.capture_utterance(hub, **KW)
    raw = np.frombuffer(audio.get_raw_data(), dtype=np.int16)
    lead_quiet = int(np.argmax(np.abs(raw) > 1000))
    check(0.25 <= lead_quiet / 16000 <= 0.35, "late onset keeps ~300 ms of pre-roll before the first syllable")


def t_provisional():
    hub = FakeHub(speech(1.0) + silence(3.0))
    marks = []

    def prov(text):
        marks.append(hub.consumed())

    audio, why = recorder.capture_utterance(hub, on_provisional=prov, **KW)
    check(len(marks) == 1, "provisional callback fires once per pause")
    check(marks and abs((marks[0] - 50) * 0.02 - 0.7) < 0.05, "provisional fires at ~0.7 s of silence")
    check(why == "ok" and audio is not None and dur(audio) > 3.4, "provisional did not end the capture")

    hub = FakeHub(speech(1.0) + silence(1.0) + speech(1.0) + silence(1.0) + speech(0.5) + silence(3.0))
    marks = []
    recorder.capture_utterance(hub, on_provisional=lambda t: marks.append(1), **KW)
    check(len(marks) == 3, "provisional re-arms after speech resumes")


def _func_src(path, name):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return n
    return None


def t_source_pins():
    for fname in ("capture_utterance", "_listen_hub", "_get_hub"):
        node = _func_src(HERE / "recorder.py", fname)
        names = {getattr(x, "attr", None) or getattr(x, "id", None) for x in ast.walk(node)}
        check("adjust_for_ambient_noise" not in names and "Microphone" not in names,
              f"{fname}: no adjust_for_ambient_noise / sr.Microphone")
    legacy = _func_src(HERE / "recorder.py", "_listen_legacy")
    lnames = {getattr(x, "attr", None) for x in ast.walk(legacy)}
    check("Microphone" in lnames, "legacy sr.Microphone path still reachable")

    pat = re.compile(r"""(?ix)\bpause\w*\s*[=:]\s*([0-9]*\.?[0-9]+)""")
    bad = []
    for f in ("recorder.py", str(Path("modules") / "stt_route.py")):
        src = (HERE / f).read_text(encoding="utf-8")
        for m in pat.finditer(src):
            if float(m.group(1)) < 2.5:
                bad.append((f, m.group(0)))
    check(not bad, f"no literal pause below 2.5 s in recorder.py/stt_route.py {bad}")

    src = (HERE / "recorder.py").read_text(encoding="utf-8")
    hub_src = ast.get_source_segment(src, _func_src(HERE / "recorder.py", "_listen_hub"))
    for key in ("jarvis_stt_pause_s", "jarvis_stt_phrase_limit_s", "jarvis_stt_start_timeout_s",
                "jarvis_stt_provisional_s"):
        check(f"st.{key}" in hub_src, f"hub path reads {key} from settings")
    check("os.getenv" not in hub_src and "environ" not in hub_src, "hub path does not read the environment")


def t_settings_values():
    from modules.config import get_settings
    s = get_settings()
    check(s.jarvis_stt_pause_s >= 2.5 and s.jarvis_stt_phrase_limit_s >= 30.0
          and s.jarvis_stt_start_timeout_s >= 12.0, "F-33 settings defaults intact")
    check(s.jarvis_stt_provisional_s < s.jarvis_stt_pause_s, "provisional is shorter than the pause")

    seen = {}
    orig = recorder.capture_utterance
    import types
    stubs = types.ModuleType("modules.sfx_manager")
    stubs.play_sfx = lambda *a, **k: None
    saved = sys.modules.get("modules.sfx_manager")
    sys.modules["modules.sfx_manager"] = stubs

    def spy(hub, **kw):
        seen.update(kw)
        return None, "timeout"

    recorder.capture_utterance = spy
    try:
        import modules.streaming_stt as ss
        o_get = ss.get_streaming_stt
        ss.get_streaming_stt = lambda *a, **k: types.SimpleNamespace(is_available=lambda: False)
        try:
            res = recorder._listen_hub(FakeHub([]))
        finally:
            ss.get_streaming_stt = o_get
    finally:
        recorder.capture_utterance = orig
        if saved is None:
            sys.modules.pop("modules.sfx_manager", None)
        else:
            sys.modules["modules.sfx_manager"] = saved
    check(seen.get("pause_s") == s.jarvis_stt_pause_s and seen.get("phrase_limit_s") == s.jarvis_stt_phrase_limit_s
          and seen.get("start_timeout_s") == s.jarvis_stt_start_timeout_s
          and seen.get("provisional_s") == s.jarvis_stt_provisional_s, "capture receives settings values verbatim")
    check(res == "TIMEOUT", "no speech -> TIMEOUT contract kept")


def t_listen_to_mic():
    import types
    import modules.stt_route as route
    import modules.streaming_stt as ss
    stubs = types.ModuleType("modules.sfx_manager")
    stubs.play_sfx = lambda *a, **k: None
    saved = sys.modules.get("modules.sfx_manager")
    sys.modules["modules.sfx_manager"] = stubs
    o_t, o_g, o_leg = route.transcribe, ss.get_streaming_stt, recorder._listen_legacy
    ss.get_streaming_stt = lambda *a, **k: types.SimpleNamespace(is_available=lambda: False)
    got = {}

    def fake_route(rec, audio, **kw):
        got["audio"] = audio
        return got.get("text", "open the pod bay doors"), "cloud"

    route.transcribe = fake_route
    recorder._listen_legacy = lambda cb=None: "LEGACY"
    try:
        recorder.set_hub(FakeHub(speech(1.0) + silence(3.0)))
        check(recorder.listen_to_mic() == "open the pod bay doors", "listen_to_mic returns text via the hub")
        check(got["audio"].sample_rate == 16000, "stt_route receives hub AudioData")
        got["text"] = "um"
        recorder.set_hub(FakeHub(speech(1.0) + silence(3.0)))
        check(recorder.listen_to_mic() == "UNKNOWN", "filler filter kept")
        got["text"] = ""
        recorder.set_hub(FakeHub(speech(1.0) + silence(3.0)))
        check(recorder.listen_to_mic() == "UNKNOWN", "empty transcript -> UNKNOWN")
        h = FakeHub([])
        h.state = "lost"
        recorder.set_hub(h)
        check(recorder.listen_to_mic() == "LEGACY", "lost hub -> legacy microphone path")
        recorder.set_hub(None)
        check(recorder.listen_to_mic() == "LEGACY", "no hub -> legacy microphone path")
    finally:
        recorder.set_hub(None)
        route.transcribe, ss.get_streaming_stt, recorder._listen_legacy = o_t, o_g, o_leg
        if saved is None:
            sys.modules.pop("modules.sfx_manager", None)
        else:
            sys.modules["modules.sfx_manager"] = saved


class FakeAudio:
    sample_rate = 16000

    def get_raw_data(self):
        return b"\x01\x00" * 8000


class BadRec:
    def __init__(self, exc):
        self.exc = exc

    def recognize_google(self, audio, language="en-US"):
        raise self.exc


class FakeVosk:
    def __init__(self, avail=True):
        self.avail = avail
        self.calls = 0

    def is_available(self):
        return self.avail

    def reset(self):
        pass

    def accept(self, b):
        self.calls += 1
        return {"partial": "", "final": None}

    def flush(self):
        return "hello from vosk"


def t_vosk_fallback():
    import speech_recognition as sr
    from modules import stt_route as r
    o_local, o_fac = r._local_transcribe, r._vosk_factory
    try:
        r._local_transcribe = lambda audio: None
        v = FakeVosk()
        r._vosk_factory = lambda: v
        text, eng = r.transcribe(BadRec(sr.RequestError("down")), FakeAudio(), cloud_timeout=1)
        check((text, eng) == ("hello from vosk", "vosk"), "cloud down + no local model -> vosk answers")
        check(v.calls > 0, "vosk was fed the audio")

        r._local_transcribe = lambda audio: ""
        v1 = FakeVosk()
        r._vosk_factory = lambda: v1
        text, eng = r.transcribe(BadRec(sr.RequestError("down")), FakeAudio(), cloud_timeout=1)
        check((text, eng) == ("", "local") and v1.calls == 0, "the local model heard no speech -> vosk may not guess")

        r._local_transcribe = lambda audio: "whisper text"
        text, eng = r.transcribe(BadRec(sr.RequestError("down")), FakeAudio(), cloud_timeout=1)
        check((text, eng) == ("whisper text", "local"), "local still comes before vosk")

        r._local_transcribe = lambda audio: None
        v2 = FakeVosk()
        r._vosk_factory = lambda: v2
        text, eng = r.transcribe(BadRec(sr.UnknownValueError()), FakeAudio(), cloud_timeout=1)
        check((text, eng) == ("", "cloud") and v2.calls == 0, "a rejected utterance never reaches vosk")

        r._vosk_factory = lambda: FakeVosk(avail=False)
        text, eng = r.transcribe(BadRec(sr.RequestError("down")), FakeAudio(), cloud_timeout=1)
        check(text == "" and eng == "local", "all offline legs dead -> empty, never raises")

        def boom():
            raise RuntimeError("model corrupt")
        r._vosk_factory = boom
        text, eng = r.transcribe(BadRec(sr.RequestError("down")), FakeAudio(), cloud_timeout=1)
        check(text == "", "vosk factory failure swallowed")

        r._vosk_factory = lambda: FakeVosk()
        text, eng = r.transcribe_pcm(b"\x00\x00" * 1600, 16000, tag="T", cloud_timeout=0.2, prefer_local=True)
        check(eng == "local", "transcribe_pcm never raises and honours prefer_local")
    finally:
        r._local_transcribe, r._vosk_factory = o_local, o_fac


if __name__ == "__main__":
    for g in (t_pauses, t_limit_and_timeout, t_preroll_and_shape, t_provisional, t_source_pins,
              t_settings_values, t_listen_to_mic, t_vosk_fallback):
        print(g.__name__)
        group(g)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
