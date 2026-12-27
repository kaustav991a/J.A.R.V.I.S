import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_empty_capture.py - a capture with no transcript is explained, his own tail is not a
command, and speech nobody could make out gets one answer.

WHY THIS EXISTS
---------------
WP-4.8 run 004205 (desk-20261225-004205.log), 2026-12-25. Six captures came back with
no transcript (H:168, H:355, H:520, H:612, H:635, H:685) and each turn ended in silence:

  * the log said "Speech not understood" and nothing about what had been recorded, so
    a cough, a mumble and his own voice all looked the same;
  * three of the six opened right after a barge-in. The hand-off audio starts where he
    was cut off, so the end of his own line was the first thing in it;
  * Kaustav got no sign that he had been heard and not understood.

Now:
  * the line carries the capture's length, its speech, its peak and its RMS;
  * speaker.quiet_for() says how long he has been quiet, and nothing in the first
    OWN_TAIL_S after his last sound starts a capture;
  * speech without a transcript is answered once, "I didn't catch that, Sir.", until a
    turn lands. Silence, a knock, a filler word and his own tail are not answered.

The recorder, the speaker's play loop, BargeIn and main.py's own turn loop are real. The
microphone, the loudspeaker and the transcriber are not. No network, no .env, and no row
in logs/.
"""
import ast
import asyncio
import contextlib
import io
import math
import os
import queue
import re
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path
from unittest.mock import MagicMock

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-emptycap-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

import numpy as np  # noqa: E402
import speech_recognition as sr  # noqa: E402

import recorder  # noqa: E402
import speaker  # noqa: E402
from modules import fast_path, sfx_manager, stt_route, streaming_stt, turn_timing  # noqa: E402
from modules.barge_in import BargeIn  # noqa: E402
from modules.contracts import Ev, Source, make_event  # noqa: E402
from modules.event_bus import EventBus, set_bus  # noqa: E402

RATE, FS = 16000, 320
HIM, KAUSTAV = 1000, 700            # sample values, so a capture says whose sound it holds
MISSED = "I didn't catch that, Sir."
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def sound(value, seconds):
    return np.full(int(round(seconds * RATE)), value, dtype=np.int16)


def quiet(seconds):
    return sound(0, seconds)


class Hub:
    """The microphone: `past` is what it heard before the capture opened, `live` what
    comes after. Silence follows, long enough for any timeout, and arrives at once."""
    state = "running"

    def __init__(self, live=None, past=None):
        self.past = quiet(1.0) if past is None else past
        self.live = np.concatenate([quiet(0) if live is None else live, quiet(16.0)])

    def noise_floor(self):
        return 0.0

    def recent(self, seconds):
        n = int(seconds * RATE)
        return self.past[len(self.past) - min(n, len(self.past)):]

    def tap(self, name):
        q = queue.Queue()
        for i in range(0, len(self.live) - FS + 1, FS):
            q.put(self.live[i:i + FS])
        return q

    def untap(self, name):
        pass


def he_went_quiet(seconds_ago):
    speaker._voiced_t = time.monotonic() - seconds_ago


@contextlib.contextmanager
def desk():
    """Everything around the recorder that would touch the desk, replaced."""
    saved = (stt_route.transcribe, sfx_manager.play_sfx, streaming_stt.get_streaming_stt,
             speaker.__dict__.get("_voiced_t"))
    ear = types.SimpleNamespace(text="", audio=[], log="")

    def transcribe(rec, audio, **kw):
        ear.audio.append(np.frombuffer(audio.get_raw_data(), dtype=np.int16))
        return ear.text, "cloud"

    stt_route.transcribe = transcribe
    sfx_manager.play_sfx = lambda *a, **k: None
    streaming_stt.get_streaming_stt = lambda: types.SimpleNamespace(is_available=lambda: False)
    he_went_quiet(math.inf)
    try:
        yield ear
    finally:
        stt_route.transcribe, sfx_manager.play_sfx, streaming_stt.get_streaming_stt = saved[:3]
        speaker._voiced_t = saved[3] if saved[3] is not None else -math.inf
        recorder.set_hub(None)
        recorder.set_preroll_provider(None)


def listen(ear, hub):
    out = io.StringIO()
    recorder.set_hub(hub)
    with contextlib.redirect_stdout(out):
        got = recorder.listen_to_mic()
    ear.log = out.getvalue()
    return got


def spoke_unheard():
    return getattr(recorder, "take_not_understood", lambda: None)()


# ── 1. the line says what was recorded ──────────────────────────────────────

def _numbers(log):
    line = next((ln for ln in log.splitlines() if "Speech not understood" in ln), "")
    return line, {k: float(v) for k, v in re.findall(r"(\w+)=([\d.]+?)(?:ms|s)?(?=\s|$)", line)}


def t_the_line_carries_length_peak_and_rms():
    with desk() as ear:
        got = listen(ear, Hub(np.concatenate([quiet(1.0), sound(KAUSTAV, 0.6), quiet(0.4),
                                              sound(KAUSTAV, 0.2)])))
        line, n = _numbers(ear.log)
        check(got == "UNKNOWN" and line, f"an empty transcript is UNKNOWN and logged ({got!r})")
        check(all(k in n for k in ("capture", "speech", "peak", "rms")),
              f"the line names capture, speech, peak and rms ({line!r})")
        pcm = ear.audio[0]
        level = KAUSTAV / 32768
        rms = float(np.sqrt(np.mean((pcm / 32768.0) ** 2)))
        check(n.get("capture") == round(len(pcm) / 16), f"capture= is the recording's length in ms ({n})")
        check(n.get("speech") == 800, f"speech= is the 600 + 200 ms somebody spoke ({n})")
        check(abs(n.get("peak", 0) - level) < 1e-4, f"peak= is the loudest 20 ms ({n}, {level:.4f})")
        check(abs(n.get("rms", 0) - rms) < 1e-4, f"rms= is the level of the whole capture ({n}, {rms:.4f})")
        check(spoke_unheard() is True, "and the turn loop is told that somebody spoke")
        check(spoke_unheard() is False, "...once")


def t_only_speech_without_a_transcript_counts():
    for text, live, label in (
            ("open the door", sound(KAUSTAV, 0.6), "a transcript"),
            ("um", sound(KAUSTAV, 0.6), "a filler word"),
            ("", sound(KAUSTAV, 0.1), "a 0.1 s knock"),
            ("", np.concatenate([sound(KAUSTAV, 0.06)] + [quiet(0.1), sound(KAUSTAV, 0.04)] * 20),
             "typing: twenty 40 ms clicks")):
        with desk() as ear:
            ear.text = text
            listen(ear, Hub(np.concatenate([quiet(0.5), live])))
            check(len(ear.audio) == 1 and spoke_unheard() is False,
                  f"{label} is not speech he failed to understand")
    with desk() as ear:
        listen(ear, Hub(sound(KAUSTAV, 0.6)))
        listen(ear, Hub())
        check(spoke_unheard() is False, "a capture does not inherit the note of the one before")


def t_a_fault_in_the_stats_never_costs_the_turn():
    if not hasattr(recorder, "capture_stats"):
        check(False, "the recorder measures an empty capture (capture_stats)")
        return
    saved, recorder.capture_stats = recorder.capture_stats, lambda *a, **k: 1 / 0
    legacy, recorder._listen_legacy = recorder._listen_legacy, lambda cb=None: "LEGACY"
    try:
        with desk() as ear:
            got = listen(ear, Hub(sound(KAUSTAV, 0.6)))
            check(got == "UNKNOWN" and "Speech not understood" in ear.log and spoke_unheard() is False,
                  f"the turn still ends as UNKNOWN, on the hub's microphone ({got!r}, {ear.log!r})")
    finally:
        recorder.capture_stats, recorder._listen_legacy = saved, legacy


def t_the_legacy_microphone_logs_the_same():
    class Mic:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Rec:
        energy_threshold = 150.0

        def adjust_for_ambient_noise(self, source, duration=0):
            pass

        def listen(self, source, **kw):
            pcm = np.concatenate([quiet(0.5), sound(KAUSTAV, 0.6), quiet(2.5)])
            return sr.AudioData(pcm.tobytes(), RATE, 2)

    saved, recorder.sr = recorder.sr, types.SimpleNamespace(
        Microphone=Mic, Recognizer=Rec, AudioData=sr.AudioData, WaitTimeoutError=sr.WaitTimeoutError,
        UnknownValueError=sr.UnknownValueError, RequestError=sr.RequestError)
    try:
        with desk() as ear:
            got = listen(ear, None)
            line, n = _numbers(ear.log)
            check(got == "UNKNOWN" and n.get("capture") == 3600 and n.get("speech") == 600,
                  f"the legacy door reports length and speech too ({got!r}, {line!r})")
            check(spoke_unheard() is True, "and tells the turn loop")

            def rejected(*a, **k):
                raise sr.UnknownValueError

            stt_route.transcribe = rejected
            got = listen(ear, None)
            line, n = _numbers(ear.log)
            check(got == "UNKNOWN" and n.get("capture") == 3600,
                  f"a rejection that arrives as an exception says as much ({got!r}, {line!r})")
    finally:
        recorder.sr = saved


# ── 2. his own tail starts nothing, and hides nothing of Kaustav's ──────────

def _after_a_cut(ago, tail=0.3, command=None, at=None):
    """The room when a capture opens `ago` seconds after a barge-in cut him off: his
    line, `tail` seconds of it still ringing, and a command that begins `at` s after the cut."""
    end = max(tail, (at + len(command) / RATE) if command is not None else 0.0, ago) + 0.02
    after = quiet(end)
    after[:int(tail * RATE)] = HIM
    if command is not None:
        i = int(at * RATE)
        after[i:i + len(command)] = command
    past = np.concatenate([sound(HIM, 2.0), after[:int(ago * RATE)]])
    he_went_quiet(ago)
    recorder.set_preroll_provider(lambda hub: hub.recent(ago + 0.05))       # what BargeIn registers
    return Hub(after[int(ago * RATE):], past)


def t_the_end_of_his_line_is_not_a_command():
    for ago, label in ((0.06, "at once (H:355, H:685)"), (0.3, "0.3 s later"),
                       (1.2, "1.2 s later (H:168 opened late, after the briefing)")):
        with desk() as ear:
            got = listen(ear, _after_a_cut(ago))
            check(got == "TIMEOUT" and ear.audio == [],
                  f"capture opens {label}: nothing is recorded or transcribed ({got!r}, {len(ear.audio)})")
            check(spoke_unheard() is not True and "Speech not understood" not in ear.log,
                  f"...and nothing is reported as misheard ({label})")
    with desk() as ear:
        listen(ear, _after_a_cut(0.06))
        check(re.search(r"\[EARS\] TIMEOUT .*own_tail=0\.4\ds", ear.log) is not None,
              f"the TIMEOUT line says how much was ignored as his own ({ear.log.strip()[-90:]!r})")


def t_a_tail_that_outlasts_the_guard_is_still_not_speech():
    with desk() as ear:
        got = listen(ear, _after_a_cut(0.06, tail=0.62))
        check(got == "UNKNOWN" and spoke_unheard() is False,
              f"a slow speaker: 0.12 s of him past the guard asks nobody to repeat ({got!r})")


def t_a_command_right_after_the_cut_is_whole():
    cmd = sound(KAUSTAV, 1.2)
    for ago, at in ((0.06, 0.0), (0.06, 0.1), (0.15, 0.1), (0.3, 0.4), (0.06, 0.45),
                    (0.8, 0.1), (2.0, 0.1), (2.0, 0.7), (1.0, 1.4)):
        with desk() as ear:
            ear.text = "open the terminal"
            got = listen(ear, _after_a_cut(ago, command=cmd, at=at))
            kept = int(np.count_nonzero(ear.audio[0] == KAUSTAV)) if ear.audio else 0
            check(got == "open the terminal" and kept >= len(cmd) - FS,
                  f"a command {at} s after the cut, capture {ago} s after it: every syllable is "
                  f"recorded ({got!r}, {kept}/{len(cmd)})")


def t_a_later_command_comes_without_his_tail():
    with desk() as ear:
        ear.text = "open the terminal"
        listen(ear, _after_a_cut(2.0, command=sound(KAUSTAV, 0.9), at=1.0))
        his = int(np.count_nonzero(ear.audio[0] == HIM)) if ear.audio else -1
        check(his == 0, f"spoken 1 s after the cut, the command arrives without his voice in front "
                        f"({his} samples of it)")


def t_a_quick_answer_to_his_question_is_heard():
    """Once he has been quiet for OWN_TAIL_S nothing is held back: a short answer counts
    from its first frame."""
    for quiet_s in (0.5, 0.7, math.inf):
        with desk() as ear:
            ear.text = "yes"
            he_went_quiet(quiet_s)
            got = listen(ear, Hub(sound(KAUSTAV, 0.24)))
            check(got == "yes", f"'yes' as the capture opens, {quiet_s} s after his last word ({got!r})")


# ── 3. the speaker knows when he was last audible ───────────────────────────

class Loudspeaker:
    def __init__(self):
        self._end = 0.0

    def start(self, clip):
        self._end = time.monotonic() + clip.duration

    def busy(self):
        return time.monotonic() < self._end

    def stop(self):
        self._end = 0.0

    def play_effect(self, s):
        pass


@contextlib.contextmanager
def voice(pcm, duration=None):
    """He speaks `pcm` through a silent loudspeaker. None: the clip could not be decoded."""
    saved = (speaker._synth_clip, speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE)

    async def clip(text, pitch, rate, timed=False):
        return speaker._Clip(b"x", pcm, duration or len(pcm) / RATE)

    speaker._synth_clip, speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE = clip, False, False
    speaker._set_output(Loudspeaker())
    speaker.is_system_speaking = False
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            yield
    finally:
        speaker._synth_clip, speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE = saved
        speaker._set_output(None)


async def t_quiet_for_counts_from_his_last_sound():
    quiet_for = getattr(speaker, "quiet_for", None)
    if quiet_for is None:
        check(False, "the speaker says how long he has been quiet (quiet_for)")
        return
    with desk():
        check(quiet_for() == math.inf, "before his first word he has been quiet for ever")
        with voice(np.concatenate([sound(3000, 0.3), quiet(0.4)])):
            line = asyncio.ensure_future(speaker.speak_text("Yes, sir?"))
            await asyncio.sleep(0.2)
            during = quiet_for()
            await line
            after = quiet_for()
        check(during < 0.1, f"while he speaks it is about 0 ({during:.2f} s)")
        check(0.35 <= after < 0.8, f"the silence his clip ends in counts as quiet ({after:.2f} s)")
        with voice(sound(3000, 3.0)):
            line = asyncio.ensure_future(speaker.speak_text("A long line."))
            await asyncio.sleep(0.2)
            speaker.stop_audio("voice")
            await line
            cut = quiet_for()
        check(cut < 0.15, f"cut off in the middle, he was audible until now ({cut:.2f} s)")
        with voice(None, duration=0.3):
            await speaker.speak_text("An undecoded clip.")
            blind = quiet_for()
        check(blind < 0.15, f"a clip nobody could decode counts to its end ({blind:.2f} s)")


async def t_a_real_barge_in_leaves_no_capture_behind():
    """'jarvis stop' and nothing else, through the real BargeIn, speaker and recorder."""
    bus = EventBus(asyncio.get_running_loop())
    set_bus(bus)
    hub = Hub(live=np.concatenate([sound(HIM, 0.2)]), past=sound(HIM, 9.0))
    barge = BargeIn(bus, stop_fn=speaker.stop_audio, hub=hub, enabled=True)
    barge.start()
    try:
        with desk() as ear, voice(sound(3000, 6.0)):
            barge._start_t = -1e9
            line = asyncio.ensure_future(speaker.speak_text("The turbine extracts some energy."))
            await asyncio.sleep(0.15)
            barge._start_t = -1e9                            # the wake tail is long over
            bus.publish(make_event(Ev.VOICE_WAKE, Source.VOICE, {"phrase": "jarvis stop", "mode": "stop"}))
            await line
            armed = recorder._preroll_provider is not None
            got = await asyncio.to_thread(listen, ear, hub)
            check(barge.triggers == 1 and armed, f"'jarvis stop' cut him and handed audio over ({barge.triggers})")
            check(got == "TIMEOUT" and ear.audio == [],
                  f"the end of his line is not sent to be transcribed ({got!r}, {len(ear.audio)} sent)")
    finally:
        barge.stop()
        set_bus(None)
        await bus.close()


# ── 4. main.py's turn loop answers once ─────────────────────────────────────

class Done(Exception):
    """The script is over."""


def _turn_loop():
    tree = ast.parse((HERE / "main.py").read_text(encoding="utf-8"))
    node = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "_voice_turn_loop")
    return compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec")


def _names(code):
    out = set(code.co_names)
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            out |= _names(c)
    return out


LOOP = _turn_loop()


async def conversation(ear, script, *, pending=None, user="KAUSTAV", tail=False, frames=None, **over):
    """Run the real loop from the boot. `script` is one entry per capture, (what the
    microphone gets, transcript), or "wake" for his name. Returns what J.A.R.V.I.S. said
    after the boot. tail=True: each of his lines is still ringing when a capture opens.
    `frames` collects what the HUD is sent. `over` replaces names the loop looks up."""
    said, todo = [], list(script)

    async def speak_text(text, **kw):
        said.append(text)
        if tail:
            he_went_quiet(0.05)

    async def nothing(*a, **k):
        if frames is not None and a and isinstance(a[0], dict):
            frames.append(a[0])

    class Aio:
        sleep = staticmethod(lambda _s=0, *a: asyncio.sleep(0))

        def __getattr__(self, name):
            return getattr(asyncio, name)

    def hear(cb=None, **kw):
        if not todo or todo[0] == "wake":                    # he should be waiting for his name
            raise Done
        live, ear.text = todo.pop(0)
        if tail and said:
            live = np.concatenate([sound(HIM, 0.25), live])
        recorder.set_hub(Hub(live))
        return recorder.listen_to_mic(cb, **kw)

    def wake():
        if todo and todo[0] == "wake":
            todo.pop(0)
            return True
        raise Done

    ns = {n: MagicMock(name=n) for n in _names(LOOP) if not hasattr(__builtins__, n)}
    ns.update(
        __builtins__=__builtins__, asyncio=Aio(), _time_mod=time, _tt=turn_timing,
        speaker=types.SimpleNamespace(speak_text=speak_text, is_system_speaking=False,
                                      stop_audio=lambda *a: None),
        listen_to_mic=hear, take_not_understood=spoke_unheard, wait_for_jarvis=wake,
        pop_pending_utterance=lambda: None, _admin_override_granted=lambda p: (True, "harness"),
        _smart_briefing=lambda *a: "Good evening, Sir.", overnight_worker=None,
        interrupt_flag=asyncio.Event(), _DESK_PENDING={"cid": pending}, fast_path=fast_path,
        _CHAT_HIDE_PHRASES=("hide the chat",), _CHAT_SHOW_PHRASES=())
    ns.update(over)
    exec(LOOP, ns)
    ns["memory"].seed_from_last_digest = lambda u: ns.update(active_user=user)
    turn = ns["_voice_turn_loop"](lambda: True, lambda: asyncio.sleep(0, "admin override"), nothing,
                                  lambda *a: None, nothing)
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            await turn
        except Done:
            pass
        await asyncio.sleep(0)
    return said[1:]                                          # the briefing is not the test


SPEECH = np.concatenate([quiet(0.7), sound(KAUSTAV, 0.6)])
KNOCK = np.concatenate([quiet(0.7), sound(KAUSTAV, 0.1)])
SILENCE = quiet(0)


async def t_speech_without_a_transcript_is_answered_once():
    with desk() as ear:
        said = await conversation(ear, [(SPEECH, "")])
        check(said == [MISSED], f"he says so when he heard speech and got no words ({said})")
        said = await conversation(ear, [(SPEECH, "")] * 5)
        check(said == [MISSED], f"five in a row: once, never a loop ({said})")
        said = await conversation(ear, [(SPEECH, "")] * 3, tail=True)
        check(said == [MISSED], f"...also when each line of his still rings in the room ({said})")
        said = await conversation(ear, [(SPEECH, ""), (SPEECH, ""), (SPEECH, "hide the chat"),
                                        (SPEECH, ""), (SPEECH, "")])
        check(said == [MISSED, "Transcript hidden, Sir.", MISSED] or said == [MISSED, MISSED, "Transcript hidden, Sir."],
              f"a turn that lands earns the next miss its own answer ({said})")
        said = await conversation(ear, [(SPEECH, ""), (SILENCE, ""), "wake", (SPEECH, "")])
        check(said == [MISSED, "Yes, sir?", MISSED], f"so does calling him again ({said})")
        said = await conversation(ear, [(SPEECH, "")], user="MOUSUMI")
        check(said == ["I didn't catch that, Madam."], f"the title follows the user ({said})")


async def t_noise_silence_and_his_own_tail_are_not_answered():
    with desk() as ear:
        for live, text, label in ((KNOCK, "", "a knock"), (SPEECH, "um", "a filler word"),
                                  (SILENCE, "", "silence")):
            said = await conversation(ear, [(live, text)])
            check(said == [], f"{label} gets no answer ({said})")
        ear.audio.clear()
        said = await conversation(ear, [(SILENCE, ""), "wake", (SILENCE, "")], tail=True)
        check(said == ["Yes, sir?"] and ear.audio == [],
              f"his own 'Yes, sir?' ringing in the room is not answered or transcribed "
              f"({said}, {len(ear.audio)} sent)")


async def t_a_pending_confirmation_keeps_its_own_rule():
    with desk() as ear:
        said = await conversation(ear, [(SPEECH, "")] * 4 + [(SILENCE, "")], pending="c1")
        check(said == [f"{MISSED} Confirm, or cancel?"] * 2
              + ["The authorisation request has lapsed, Sir. Nothing was done."],
              f"two re-asks (F-35), no third line, and the request lapses ({said})")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            if asyncio.iscoroutinefunction(_fn):
                asyncio.run(asyncio.wait_for(_fn(), 30))
            else:
                _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
    check(str(_config.get_settings().jarvis_log_dir) == _TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
