import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m2a_boot_vad_time.py - three small faults of the live run of 2026-12-28 (M2A, task 1).

  * The first boot of the day took 50 s to "server ready". The speech recogniser on the
    graphics card read its 574 MB from the same slow disk at the same time. It is last now.
  * The microphone was about ten times quieter than usual, and the check for speech in
    front of that recogniser hears nothing in very quiet speech. It gets the clip louder.
  * "What time is it what time is it" and "it's what time is it" went to a model.

Real: that check (Silero) on the voice that Windows has, fast_path, the source of main.py.
Not real: the recogniser's program, the microphone. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_m2a_boot_vad_time.py
"""
import ast
import sys
import traceback

import test_whisper_stt as rig        # first: it isolates .env and logs/

import numpy as np  # noqa: E402

from modules import fast_path, whisper_stt  # noqa: E402

REAL_EARS, REAL_VAD = whisper_stt._Ears, whisper_stt.VAD
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


# ── the boot ─────────────────────────────────────────────────────────────────

def t_the_recogniser_starts_last():
    tree = ast.parse((rig.HERE / "main.py").read_text(encoding="utf-8"))
    life = next(n for n in tree.body if getattr(n, "name", "") == "lifespan")

    def at(what):
        found = [i for i, n in enumerate(life.body) if what in ast.unparse(n)]
        check(len(found) == 1, f"{what!r} is in one place of lifespan ({found})")
        return found[0] if found else -1

    starts, ready = at("whisper_stt.server.start()"), at("mark('server ready')")
    serves = next(i for i, n in enumerate(life.body) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Yield))
    check(ready < starts < serves, f"after everything else is ready, before the first request ({ready}, {starts}, {serves})")
    check(at("kokoro_tts.voice.start()") < ready, "the voice still starts early: he greets with it")
    check(at("start_background_warm()") < starts, "and the embedder is not made to wait for it")
    guard = life.body[starts]
    check(isinstance(guard, ast.If) and "is_server_process()" in ast.unparse(guard.test), "only the server starts it, a harness does not")


# ── is there speech in it ────────────────────────────────────────────────────

def spoken(text):
    """`text` in the voice that Windows has, 16 kHz, between -1 and 1."""
    import win32com.client
    stream = win32com.client.Dispatch("SAPI.SpMemoryStream")
    stream.Format.Type = 18                                     # 16 kHz, 16 bit, mono
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    voice.AudioOutputStream = stream
    voice.Speak(text)
    return np.frombuffer(bytes(stream.GetData()), "<i2") / 32768.0


def pcm(x):
    return np.clip(np.round(np.asarray(x) * 32767), -32768, 32767).astype("<i2").tobytes()


def noises():
    """What a microphone delivers when nobody speaks, 2 s each."""
    rng, t = np.random.default_rng(7), np.arange(32000) / 16000
    click = np.zeros(32000)
    click[9000:9160] = rng.standard_normal(160)
    return {"digital silence": np.zeros(32000), "the last bit": rng.integers(-1, 2, 32000) / 32767,
            "hiss": rng.standard_normal(32000), "a fan": np.sin(2 * np.pi * 110 * t) + .2 * rng.standard_normal(32000),
            "mains hum": np.sin(2 * np.pi * 50 * t) + .3 * np.sin(2 * np.pi * 150 * t),
            "a key press": click, "a cough": rng.standard_normal(32000) * np.exp(-((t - 1) / .12) ** 2)}


def t_quiet_speech_is_heard_and_noise_is_not():
    with rig.Desk() as d:
        whisper_stt._Ears, whisper_stt.VAD = REAL_EARS, REAL_VAD
        d.server._ears = REAL_EARS()
        for text in ("Hey Jarvis", "What time is it", "Yes"):
            clip = spoken(text)
            clip = clip / np.abs(clip).max()
            for peak in (0.5, 0.01, 0.003, 0.001):
                got = d.server.transcribe(pcm(clip * peak))
                check(got == rig.HEARD, f"{text!r} at peak {peak}: Whisper is asked ({got!r})")
        n = len(d.asked())
        for name, clip in noises().items():
            for peak in (0.3, 0.01, 0.0005):
                loud = max(np.abs(clip).max(), 1e-9)
                got = d.server.transcribe(pcm(clip / loud * peak if name != "the last bit" else clip))
                check(got == "" and len(d.asked()) == n, f"{name} at peak {peak}: nobody is asked ({got!r})")


def t_the_shortest_that_counts():
    with rig.Desk() as d:                                       # its ears count every sample that is not zero
        for ms, want in ((120, ""), (130, rig.HEARD)):
            got = d.server.transcribe(rig.sound(ms).get_raw_data())
            check(got == want, f"{ms} ms of speech: {want or 'not asked'!r} ({got!r})")


def t_louder_never_quieter_and_never_broken():
    raised = getattr(whisper_stt, "_raised", lambda c: c)
    loud = (np.sin(np.arange(16000) / 9) * 30000).astype(np.int16)
    check(raised(loud) is loud, "a loud clip is left alone")
    check(not raised(np.zeros(16000, np.int16)).any(), "silence stays silence")
    check(len(raised(np.zeros(0, np.int16))) == 0, "an empty clip is no fault")
    quiet = (loud / 1000).astype(np.int16)
    quiet[500] = 32767
    up = raised(quiet)
    check(np.abs(up[1000:]).max() > 2000, f"one click does not hide that the rest is quiet ({np.abs(up[1000:]).max()})")
    check(up[500] == 32767, f"and the click does not turn around ({up[500]})")


# ── the time ─────────────────────────────────────────────────────────────────

TIME = ("what time is it what time is it", "Yeah what time is it What time is it", "it's what time is it",
        "Uh yeah yeah yeah it's what what time is it", "hey what time is it", "hey hey what time is it",
        "what time is it what time is it what time is it", "okay so what's the time what's the time",
        "hi Jarvis what time is it", "wait what time is it", "I said what time is it", "its what time is it",
        "yeah what what time is it", "what time is it")
DAY = ("what day is it what day is it", "it's what day is it today")
NOT_TIME = ("what time is it in Tokyo", "what time is it what time is it in Tokyo", "it's time", "it's what I said",
            "what time is my meeting", "I said set an alarm", "what time is it when the train leaves", "it's raining",
            "remind me what time it is every hour")


def t_a_repeated_question_is_one_question():
    for said in TIME:
        got = fast_path.clock_question(said)
        check(got == "time", f"{said!r} asks for the time ({got})")
    for said in DAY:
        got = fast_path.clock_question(said)
        check(got and got != "time", f"{said!r} asks for the day ({got})")
    for said in NOT_TIME:
        got = fast_path.clock_question(said)
        check(got is None, f"{said!r} does not ({got})")
    said = fast_path.match("what time is it what time is it")
    check(said is not None, "and the fast lane answers it, no model does")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised", file=sys.__stdout__)
            traceback.print_exc(file=sys.__stdout__)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
