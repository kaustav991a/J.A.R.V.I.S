import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_self_cut.py - J.A.R.V.I.S. does not cut himself off.

WHY THIS EXISTS
---------------
WP-4.8 run 004205 (desk-20261225-004205.log), 2026-12-25: seven interruptions,
and only one was clearly Kaustav's.

  * The stop spotter hears him through the open microphone. It took his own
    "Sir" for "silence" on 7 of 9 "Yes, sir?", and "at your service, Sir" ended
    the briefing on a "jarvis silence" nobody said. The echo guard (barge_in D3)
    compares the hit with the TEXT of his sentence, and a misheard word is never
    in the text.
  * An open palm resting on the cursor in Step 7 cut the midnight nudge after one
    character. While the hand steers, the open palm IS the pointer's pose.

Now:
  * every clip is run through the same stop grammar when it is decoded
    (KeywordSpotter.scan), and a live hit whose deciding word the clip gives at
    that moment is his own echo (barge_in D7, OwnVoice);
  * a palm is not a stop while the hand steers a pointer or the practice reticle.

The last group replays three of his lines through the real vosk model with an
offline Windows voice. No microphone, no speaker, no network, no .env, and no row
in logs/.
"""
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-selfcut-", ignore_cleanup_errors=True)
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

from modules import barge_in, wake_kws  # noqa: E402
from modules import voice_session as vs  # noqa: E402
from modules.barge_in import BargeIn  # noqa: E402
from modules.contracts import Ev, Source, make_event  # noqa: E402
from modules.event_bus import EventBus  # noqa: E402

OwnVoice = getattr(barge_in, "OwnVoice", None)      # None on the code before the fix
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Clip:
    """The fields of speaker._Clip the map reads."""

    def __init__(self, duration, pcm=None):
        self.duration, self.pcm = duration, pcm


def silent(seconds):
    return np.zeros(int(seconds * 16000), dtype=np.int16)


class Rig:
    """Real bus, real BargeIn, a fake speaker whose stop publishes one
    SPEECH_INTERRUPTED. `scan` is what the stop grammar hears in his clean clip."""

    def __init__(self):
        self.bus = EventBus(asyncio.get_running_loop())
        self.clock = Clock()
        self.stops, self.interrupted = [], []
        self.scan_result = []
        self.bus.subscribe(Ev.SPEECH_INTERRUPTED, self.interrupted.append, name="rig.int")

        def stop_fn(reason):
            self.stops.append(reason)
            self.bus.publish(make_event(Ev.SPEECH_INTERRUPTED, Source.VOICE,
                                        {"utterance_id": "u1", "reason": reason}))
        kw = {}
        if OwnVoice is not None:
            kw["own_voice"] = OwnVoice(lambda pcm: iter(self.scan_result),
                                       submit=lambda fn, *a: fn(*a))
        self.bi = BargeIn(self.bus, stop_fn=stop_fn, clock=self.clock, has_reference=lambda: True,
                          register_preroll=lambda p: None, enabled=True, **kw)
        self.bi.start()

    async def pub(self, ev, payload):
        self.bus.publish(make_event(ev, Source.VOICE, payload))
        for _ in range(4):
            await asyncio.sleep(0.005)

    async def say(self, text, duration, scan=None):
        """He has been talking for 1.3 s and goes on with one line, so the wake-phrase
        tail is over (test_wake_tail_anchor.py has the first 1.2 s). scan=None: the clip
        could not be decoded, so only its text is known."""
        await self.pub(Ev.SPEECH_START, {"utterance_id": "u1"})
        own = getattr(self.bi, "own_voice", None)
        if own is not None:
            own.clip_started(Clip(1.3), self.clock.t)
        self.clock.t += 1.3
        self.scan_result = scan or []
        clip = Clip(duration, None if scan is None else silent(duration))
        if own is not None:
            own.clip_ready(clip, text)
        await self.pub(Ev.SPEECH_SENTENCE, {"utterance_id": "u1", "text": text, "index": 0})
        self.t0 = self.clock.t
        if own is not None:
            own.clip_started(clip, self.t0)

    async def hear(self, phrase, at):
        """The live spotter reports `phrase`, `at` seconds into the clip."""
        self.clock.t = self.t0 + at
        await self.pub(Ev.VOICE_WAKE, {"phrase": phrase, "mode": "stop"})

    async def close(self):
        self.bi.stop()
        await self.bus.close()


# ── his own voice ────────────────────────────────────────────────────────────

async def t_yes_sir_is_not_silence():
    r = Rig()
    await r.say("Yes, sir?", 0.95, scan=[(0.72, "silence")])
    await r.hear("jarvis silence", 0.72 + 0.25)
    check(r.stops == [], f"'Yes, sir?' heard as 'jarvis silence' does not cut him off ({r.stops})")
    await r.hear("jarvis stop", 0.72 + 0.35)
    check(r.stops == ["voice"] and len(r.interrupted) == 1,
          f"...and a real 'jarvis stop' 0.1 s later cuts him once ({r.stops}, {len(r.interrupted)})")
    await r.close()


async def t_at_your_service_sir():
    line = "All systems are fully online and I remain fully at your service, Sir; kindly advise."
    dur = 5.6
    sir = dur * (line.index("Sir") + 3) / len(line)
    for scan, label in (([(sir - 0.1, "jarvis"), (sir, "silence")], "scanned"),
                        (None, "no PCM, text only")):
        r = Rig()
        await r.say(line, dur, scan=scan)
        await r.hear("jarvis silence", sir + 0.3)
        check(r.stops == [], f"'at your service, Sir' does not end the briefing ({label}) ({r.stops})")
        await r.hear("jarvis stop", sir + 0.4)
        check(r.stops == ["voice"] and len(r.interrupted) == 1,
              f"...and a real 'jarvis stop' over it still does ({label}) ({r.stops})")
        await r.close()


async def t_the_window_is_0_6_s():
    for lag, cut in ((0.0, False), (0.59, False), (-0.29, False), (0.75, True), (-0.45, True)):
        r = Rig()
        await r.say("The forecast is clear and mild for the rest of the week.", 4.0,
                    scan=[(2.0, "silence")])
        await r.hear("jarvis silence", 2.0 + lag)
        check((r.stops == ["voice"]) is cut,
              f"a hit {lag:+.2f} s from his own word is {'a stop' if cut else 'his echo'} ({r.stops})")
        await r.close()


async def t_only_the_stop_word_decides():
    r = Rig()
    await r.say("Your calendar is clear today.", 2.4, scan=[(0.4, "jarvis")])
    await r.hear("jarvis stop", 0.6)
    check(r.stops == ["voice"],
          f"'jarvis stop' over a line where he is misheard as 'jarvis' still cuts him ({r.stops})")
    await r.close()

    r = Rig()
    await r.say("It's past one, sir. Even the most determined minds require rest.", 5.0,
                scan=[(0.5, "hey"), (0.6, "jarvis")])
    await r.hear("hey jarvis", 0.8)
    await r.hear("stop", 1.6)
    check(r.stops == [], f"a 'hey jarvis' made of his own opening words does not pair ({r.stops})")
    await r.hear("hey jarvis", 4.2)
    check(r.stops == [], f"...a real 'hey jarvis' later in the line is no stop (barge_in D9) ({r.stops})")
    await r.hear("stop", 4.9)
    check(r.stops == ["voice"], f"...until the stop word follows it ({r.stops})")
    await r.close()

    r = Rig()
    await r.say("The service is running again.", 2.4, scan=[(0.7, "jarvis")])
    await r.hear("hey jarvis", 0.9)
    await r.hear("stop", 1.7)
    check(r.stops == ["voice"],
          f"'hey jarvis' over his 'service' is not his: with 'stop' after it he is cut ({r.stops})")
    await r.close()


async def t_his_own_words_do_not_pair_up():
    r = Rig()
    await r.say("Ensure the divisor is non-zero or guard the operation with a check.", 5.0,
                scan=[(0.6, "jarvis"), (2.7, "quiet")])
    await r.hear("jarvis", 0.8)
    await r.hear("quiet", 2.96)
    check(r.stops == [], f"his own 'jarvis' and his own 'quiet' 2.2 s later do not pair ({r.stops})")
    await r.close()

    r = Rig()
    await r.say("The forecast is clear and mild for the rest of the week.", 4.0, scan=[])
    await r.hear("jarvis", 1.0)
    await r.hear("stop", 1.9)
    check(r.stops == ["voice"], f"Kaustav's 'jarvis' ... 'stop' in two results still pairs ({r.stops})")
    await r.close()


async def t_a_broken_or_late_scan_never_costs_a_stop():
    def boom(pcm):
        raise RuntimeError("no model")
        yield                                            # noqa: unreachable -- a generator
    if OwnVoice is None:
        check(False, "there is an own-voice map (barge_in.OwnVoice)")
        return
    jobs = []
    for scan, submit, label in ((boom, lambda fn, *a: fn(*a), "a scan that raises"),
                                (lambda pcm: iter([(1.0, "stop")]), lambda fn, *a: jobs.append(fn),
                                 "a scan still queued")):
        own = OwnVoice(scan, submit=submit)
        clip = Clip(2.0, silent(2.0))
        with contextlib.redirect_stdout(io.StringIO()):
            own.clip_ready(clip, "Good evening, Sir.")
        own.clip_started(clip, 50.0)
        check(own.lag(["jarvis", "stop"], 51.0) is None, f"{label}: 'jarvis stop' is honoured")
        check(own.lag(["silence"], 50.0 + 2.0 * 17 / 18 + 0.1) is not None,
              f"{label}: the text map still knows 'Sir' as 'silence'")
    check(own.lag(["silence"], 60.0) is None, "a clip from 10 s ago explains nothing")


async def t_the_estimate_uses_the_speech_not_the_silence_around_it():
    if OwnVoice is None:
        check(False, "there is an own-voice map (barge_in.OwnVoice)")
        return
    pcm = silent(5.0)
    pcm[8000:48000] = 9000                               # he speaks from 0.5 s to 3.0 s
    own = OwnVoice(None)
    clip = Clip(5.0, pcm)
    own.clip_ready(clip, "At your service, Sir.")
    at = min(t for t, w in clip.own_words if w == "silence")
    check(abs(at - (0.5 + 2.5 * 20 / 21)) < 0.03,
          f"'Sir' is placed inside his speech, not in the silence after it ({at:.2f} s of 5.0)")


async def t_ignored_echo_is_logged_with_its_lag():
    r = Rig()
    out = io.StringIO()
    await r.say("Yes, sir?", 0.95, scan=[(0.72, "silence")])
    with contextlib.redirect_stdout(out):
        await r.hear("silence", 0.72 + 0.25)
    check("his own clip gives it here" in out.getvalue() and "lag_ms=250" in out.getvalue(),
          f"the desk log says why, and how late the room was ({out.getvalue().strip()!r})")
    await r.close()


# ── the scan ─────────────────────────────────────────────────────────────────

class FakeRec:
    def __init__(self, script):
        self.script, self.cur, self.fed = list(script), ("p", ""), 0

    def AcceptWaveform(self, data):
        self.fed += len(data)
        self.cur = self.script.pop(0) if self.script else ("p", "")
        return self.cur[0] == "f"

    def Result(self):
        return json.dumps({"text": self.cur[1]})

    def PartialResult(self):
        return json.dumps({"partial": self.cur[1]})


def t_scan_reports_every_grammar_word_and_leaves_the_live_one_alone():
    recs = []

    def factory(grammar):
        recs.append(FakeRec([("p", ""), ("p", "[unk]"), ("p", "[unk] jarvis"), ("p", "[unk] jarvis"),
                             ("p", "[unk] jarvis silence"), ("f", "[unk] jarvis silence"),
                             ("p", "enough")]))
        recs[-1].grammar = grammar
        return recs[-1]
    sp = wake_kws.KeywordSpotter(None, recognizer_factory=factory, publish=lambda e: None)
    live = sp._recognizer("stop")
    if not hasattr(sp, "scan"):
        check(False, "the spotter can scan a clip")
        return
    got = [(round(t, 2), w) for t, w in sp.scan(np.zeros(1600, dtype=np.int16))]
    check(got == [(0.06, "jarvis"), (0.10, "silence"), (0.14, "enough")],
          f"each word once, when it first shows, in clip seconds ({got})")
    check(len(recs) == 2 and live.fed == 0, "the scan uses a recogniser of its own")
    check("silence" in recs[1].grammar and "[unk]" in recs[1].grammar, "...with the live stop grammar")
    check(recs[1].fed == 2 * (1600 + 8000), f"...and half a second of silence after the clip ({recs[1].fed})")


# ── wiring ───────────────────────────────────────────────────────────────────

class _Out:
    """A fake player: the clip lasts 60 ms."""

    def __init__(self):
        self.start_t = None

    def start(self, clip):
        time.sleep(0.03)                                 # the wake-up tone, a slow device
        self.start_t = time.monotonic()

    def busy(self):
        return time.monotonic() - self.start_t < 0.06

    def stop(self):
        pass


def t_the_speaker_reports_its_clips():
    import speaker

    class Map:
        def __init__(self):
            self.ready, self.started = [], []

        def clip_ready(self, clip, text):
            self.ready.append((clip, text))

        def clip_started(self, clip, t):
            self.started.append((clip, t))

    async def fake_mp3(text, pitch, rate):
        return b"mp3|" + text.encode()

    real = (speaker._synth_mp3, speaker._decode_pcm16k, speaker._get_output(), dict(speaker._PHRASE_CACHE))
    set_own = getattr(speaker, "set_own_voice", lambda x: None)
    m, out = Map(), _Out()
    try:
        speaker._synth_mp3 = fake_mp3
        speaker._decode_pcm16k = lambda b: np.zeros(960, dtype=np.int16)
        speaker._set_output(out)
        speaker._PHRASE_CACHE.clear()
        set_own(m)
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(speaker.speak_text("The forecast is clear."))
        check([t for _c, t in m.ready] == ["The forecast is clear."],
              f"a clip is reported once it is decoded ({[t for _c, t in m.ready]})")
        check(len(m.started) == 1 and m.started[0][0] is m.ready[0][0]
              and 0 <= m.started[0][1] - out.start_t < 0.05,
              "...and again at the moment the device starts it, not when it was queued")
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(speaker.speak_text("Yes, sir?"))
            asyncio.run(speaker.speak_text("Yes, sir?"))
        acks = [c for c, t in m.ready if t == "Yes, sir?"]
        check(len(acks) == 2 and acks[0] is acks[1] and len(m.started) == 3,
              "a cached 'Yes, sir?' is reported on every play, as the same clip")

        scans = []
        if OwnVoice is not None:
            own = OwnVoice(lambda pcm: scans.append(1) or iter(()), submit=lambda fn, *a: fn(*a))
            set_own(own)
            with contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(speaker.speak_text("Yes, sir?"))
                asyncio.run(speaker.speak_text("Yes, sir?"))
        check(len(scans) == 2, f"...so its two scans (clean, and as in a room) run once ({len(scans)})")

        class Broken:
            def clip_ready(self, *a):
                raise RuntimeError("map down")
            clip_started = clip_ready
        set_own(Broken())
        out.start_t = None
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(speaker.speak_text("Still audible."))
        check(out.start_t is not None, "a broken map never costs him the sentence")
    finally:
        set_own(None)
        speaker._synth_mp3, speaker._decode_pcm16k = real[0], real[1]
        speaker._set_output(real[2])
        speaker._PHRASE_CACHE.clear()
        speaker._PHRASE_CACHE.update(real[3])


def t_the_map_reaches_the_speaker():
    made = []

    class Barge:
        own_voice = object()

        def __init__(self, bus, **kw):
            pass

        def start(self):
            return True
    stack = types.SimpleNamespace(spotter=None, hub=None, barge=None)
    try:
        vs.start_barge_in(stack, barge_factory=Barge, bus="B", stop_fn=print, interrupt_flag=None,
                          set_state=None, enabled=True, own_voice_sink=made.append)
    except TypeError:
        pass
    check(made == [Barge.own_voice], "start_barge_in hands the barge-in's own-voice map to the sink")
    src = (HERE / "main.py").read_text(encoding="utf-8")
    call = src[src.index("_vs.start_barge_in("):][:500]
    check("own_voice_sink=speaker.set_own_voice" in call, "main.py wires the sink to the speaker")
    sp = types.SimpleNamespace(scan=lambda pcm: iter(()), set_mode=lambda m: None)
    bi = BargeIn(None, stop_fn=print, spotter=sp, enabled=True)
    check(getattr(getattr(bi, "own_voice", None), "_scan", None) is sp.scan,
          "BargeIn scans with the spotter it listens with")


# ── the open palm ────────────────────────────────────────────────────────────

def _palm_events(*, engaged=False, practice=False, speaking=True):
    import gesture_daemon as gd
    from modules.gesture_engine import GestureEngine
    events, lines = [], []
    d = gd.GestureDaemon(emit=events.append)
    d._target_cache = (time.monotonic() + 1e6, "os")
    d._engaged_log._emit = lines.append
    d.speaking_probe = lambda: speaking
    d.practice_mode = practice
    eng = GestureEngine()
    eng.engaged = engaged
    ptr = types.SimpleNamespace(execute=lambda i: None, release_all=lambda: None)
    out, denied = d._handle_intents(eng, ptr, types.SimpleNamespace(confirmed=False), None, [],
                                    [("stop",), ("swipe_left",)], True, "Right", 0.0)
    got = [(e["p"]["intent"], e["pri"]) for e in events if e["ev"] == gd.EV_GESTURE_INTENT]
    return got, lines


def t_a_steering_palm_is_not_a_stop():
    with contextlib.redirect_stdout(io.StringIO()):
        steering, lines = _palm_events(engaged=True)
        practice, _ = _palm_events(practice=True)
        released, quiet_lines = _palm_events(engaged=False)
        silent, _ = _palm_events(engaged=True, speaking=False)
    check(steering == [("swipe_left", 1)],
          f"an open palm steering the pointer does not cut his speech ({steering})")
    check(len(lines) == 1 and "not a stop" in lines[0], f"...and the log says so once ({lines})")
    check(practice == [("swipe_left", 1)], f"nor does one steering the practice reticle ({practice})")
    check(released == [("stop", 0), ("swipe_left", 1)] and not quiet_lines,
          f"a deliberate open palm with the pointer released still stops him, at SAFETY ({released})")
    check(silent == [("swipe_left", 1)], f"while he is silent a palm is nothing, as before ({silent})")
    import gesture_daemon as gd
    log = gd.EngagedLog(emit=lines.append)
    for _ in range(5):
        getattr(log, "palm_not_a_stop", lambda: None)()
    check(len(lines) == 2, f"five resting palms in a row add one line, not five ({len(lines) - 1})")


def t_engine_to_event():
    """The whole path: a real engine sees a palm held still, engaged and then not."""
    import gesture_daemon as gd
    from test_gesture_engine import PALM, Sim
    from modules.gesture_engine import GestureEngine
    for engaged, want in ((True, 0), (False, 1)):
        events = []
        with contextlib.redirect_stdout(io.StringIO()):
            d = gd.GestureDaemon(emit=events.append)
        d._target_cache = (time.monotonic() + 1e6, "os")
        d._engaged_log._emit = lambda line: None
        d.speaking_probe = lambda: True
        eng = GestureEngine()
        eng.engaged = engaged
        sim = Sim(eng)
        seen = [i for i in sim.feed(PALM, 20) if i[0] == "stop"]
        ptr = types.SimpleNamespace(execute=lambda i: None, release_all=lambda: None)
        d._handle_intents(eng, ptr, types.SimpleNamespace(confirmed=False), None, PALM, seen, True,
                          "Right", 0.0)
        got = [e for e in events if e["ev"] == gd.EV_GESTURE_INTENT]
        check(len(seen) == 1 and len(got) == want,
              f"a palm held still 0.35 s, {'steering' if engaged else 'released'}: the engine sees "
              f"{len(seen)}, the barge-in gets {len(got)} (want {want})")


# ── replay through the real model ────────────────────────────────────────────

LINES = ("All systems are fully online, and I remain at your service, Sir.",
         "Good evening, Sir. All systems are fully online and I remain fully at your service, Sir.",
         "It is done, Sir. I have saved the note for you.")


def _sapi_pcm(text):
    """Offline Windows voice, int16 mono 16 kHz. None when there is none."""
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        stream = win32com.client.Dispatch("SAPI.SpMemoryStream")
        fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
        fmt.Type = 18                                    # 16 kHz, 16 bit, mono
        stream.Format = fmt
        voices = voice.GetVoices()
        for i in range(voices.Count):
            if "David" in voices.Item(i).GetDescription():
                voice.Voice = voices.Item(i)
        voice.AudioOutputStream = stream
        voice.Speak(text, 0)
        return np.frombuffer(bytes(stream.GetData()), dtype=np.int16)
    except Exception:  # noqa: BLE001
        return None


def _room(pcm, gain=0.5, delay_s=0.2):
    """A crude room: 0.2 s of speaker delay, one reflection, a little noise."""
    x = np.convolve(pcm.astype(np.float32) * gain, np.ones(3, np.float32) / 3, "same")
    y = x.copy()
    y[720:] += 0.35 * x[:-720]
    y = np.concatenate([np.zeros(int(delay_s * 16000), np.float32), y, np.zeros(16000, np.float32)])
    return y + np.random.default_rng(7).normal(0, 25, len(y)).astype(np.float32)


def _first_stop(factory, mic, text, clip):
    """Live spotter + BargeIn over `mic`; seconds and phrase of the first stop, or None."""
    clk = [0.0]
    sp = wake_kws.KeywordSpotter(types.SimpleNamespace(noise_floor=lambda: 0.0), publish=lambda e: None,
                                 recognizer_factory=factory, clock=lambda: clk[0])
    kw = {}
    if OwnVoice is not None and clip is not None:
        own = kw["own_voice"] = OwnVoice(sp.scan, submit=lambda fn, *a: fn(*a))
        c = Clip(len(clip) / 16000.0, clip)
        own.clip_ready(c, text)
        own.clip_started(c, 0.0)
    b = BargeIn(None, stop_fn=print, clock=lambda: clk[0], has_reference=lambda: True, enabled=True, **kw)
    b._on_start(types.SimpleNamespace(payload={"utterance_id": "u1"}))
    b._start_t = -1.3                                    # the synthesis wait used up the wake tail
    b._on_sentence(types.SimpleNamespace(payload={"text": text}))
    got = []
    sp.set_mode("stop")
    sp.add_listener(lambda ph, mode, ms: got.append((round(clk[0], 2), ph))
                    if not got and b._accept_voice(ph) else None)
    pcm = np.clip(mic, -32768, 32767).astype(np.int16)
    for i in range(0, len(pcm) - 319, 320):
        clk[0] += 0.02
        sp.process([pcm[i:i + 320]])
        if got:
            return got[0]
    return None


def t_scan_beside_the_live_spotter():
    """The scan has its own thread and shares the model with the live recogniser."""
    fac = wake_kws._VoskFactory()
    clip = _sapi_pcm(LINES[1])
    with contextlib.redirect_stdout(io.StringIO()):
        ready = fac.available() and clip is not None
    sp = wake_kws.KeywordSpotter(types.SimpleNamespace(noise_floor=lambda: 0.0), publish=lambda e: None,
                                 recognizer_factory=fac)
    if not ready or not hasattr(sp, "scan"):
        check(not ready, "the spotter can scan a clip with the real model")
        return

    def live():
        hits = []
        sp2 = wake_kws.KeywordSpotter(types.SimpleNamespace(noise_floor=lambda: 0.0),
                                      publish=lambda e: None, recognizer_factory=fac)
        sp2.set_mode("stop")
        sp2.add_listener(lambda ph, mode, ms: hits.append(ph))
        with contextlib.redirect_stdout(io.StringIO()):
            for i in range(0, len(clip) - 319, 320):
                sp2.process([clip[i:i + 320]])
        return hits
    alone, live_alone, got = list(sp.scan(clip)), live(), []
    th = threading.Thread(target=lambda: got.extend(sp.scan(clip)))
    th.start()
    live_beside = live()
    th.join(30)
    check(len(alone) > 0 and got == alone, f"a scan beside the live spotter hears the same words ({len(got)})")
    check(live_beside == live_alone, f"...and does not change what the live one hears ({live_beside})")


def t_replay_through_the_real_model():
    fac = wake_kws._VoskFactory()
    clips = [_sapi_pcm(t) for t in LINES]
    stop = _sapi_pcm("Jarvis, stop.")
    with contextlib.redirect_stdout(io.StringIO()):
        ready = fac.available() and stop is not None and all(c is not None for c in clips)
    if not ready:
        check(True, "replay skipped: no vosk model or no Windows voice here")
        print("SKIP  replay: no vosk model or no Windows voice")
        return
    quiet = contextlib.redirect_stdout(io.StringIO())
    bare, mapped, real = [], [], []
    with quiet:
        for text, clip in zip(LINES, clips):
            bare.append(_first_stop(fac, _room(clip), text, None))
            mapped.append(_first_stop(fac, _room(clip), text, clip))
            mix = _room(clip, gain=0.3)
            p = stop.astype(np.float32)[:len(mix) - 16000]
            mix[16000:16000 + len(p)] += p               # 1 s in
            real.append(_first_stop(fac, mix, text, clip))
    said = {}
    with quiet:
        for words in ("Hey Jarvis.", "Hey Jarvis, stop."):
            call, said[words] = _sapi_pcm(words).astype(np.float32), []
            for text, clip in zip(LINES, clips):
                mix = _room(clip, gain=0.3)
                p = call[:len(mix) - 16000]
                mix[16000:16000 + len(p)] += p
                said[words].append(_first_stop(fac, mix, text, clip))
    # a call and a misheard word of his own after it may still pair (D5), so not `not any`
    check(all(r is None or r[1] != "hey jarvis" for r in said["Hey Jarvis."]),
          f"'Hey Jarvis.' said over each line is never the stop itself ({said})")
    check(all(r is not None and 1.0 <= r[0] <= 3.9 for r in said["Hey Jarvis, stop."]),
          f"'Hey Jarvis, stop.' cuts each of them ({said})")
    check(all(bare), f"without the map all three lines cut themselves off, so this is a real test ({bare})")
    check(not any(mapped), f"with it, none of them does ({mapped})")
    check(all(r is not None and 1.0 <= r[0] <= 3.6 for r in real),
          f"a real 'Jarvis, stop.' 1 s into each line still cuts it ({real})")


def _run(fn):
    global _checks
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(asyncio.wait_for(fn(), 30))
        else:
            fn()
    except Exception:
        _checks += 1                                     # a raising test is one failed check
        _fails.append(fn.__name__)
        print(f"FAIL  {fn.__name__} raised")
        traceback.print_exc()


if __name__ == "__main__":
    for _fn in (t_yes_sir_is_not_silence, t_at_your_service_sir, t_the_window_is_0_6_s,
                t_only_the_stop_word_decides, t_his_own_words_do_not_pair_up,
                t_a_broken_or_late_scan_never_costs_a_stop,
                t_the_estimate_uses_the_speech_not_the_silence_around_it,
                t_ignored_echo_is_logged_with_its_lag,
                t_scan_reports_every_grammar_word_and_leaves_the_live_one_alone,
                t_the_speaker_reports_its_clips, t_the_map_reaches_the_speaker,
                t_a_steering_palm_is_not_a_stop, t_engine_to_event, t_scan_beside_the_live_spotter,
                t_replay_through_the_real_model):
        _run(_fn)
    check(str(_config.get_settings().jarvis_log_dir) == _TMP.name, "no log row can reach logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
