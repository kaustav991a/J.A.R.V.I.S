import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_left_over.py - a spoken stop must leave something once his own voice is taken out.

WP-4.8 run 011449 (2026-12-26): "Replace the operation with..." was cut off after 21
characters by a "jarvis stop" that nobody said, out of his own voice. Twice more a false
"hey jarvis" paired with a false "quiet" or "enough" seconds later.

  * barge_in D10: across two results a name pairs with "stop" only.
  * barge_in D11: `left_over_db` takes what he plays out of the microphone. Next to
    nothing left = it was him. No answer = the stop counts, as before.

The controller, the own-voice map, the check and (in the replay) the recogniser are
real. The room and the microphone are made up. No network, no .env, no sound.

Run: venv\\Scripts\\python.exe test_left_over.py
"""
import asyncio
import contextlib
import io
import os
import re
import sys
import tempfile
import time
import traceback
import types

os.environ["JARVIS_LOG_DIR"] = tempfile.mkdtemp(prefix="jarvis-left-")

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()

import numpy as np  # noqa: E402

from modules import barge_in, wake_kws  # noqa: E402
from modules.contracts import Ev, Source, make_event  # noqa: E402
from modules.event_bus import EventBus  # noqa: E402

try:
    from modules import left_over
except ImportError:                                    # the code before this fix
    left_over = None

FS = 16000
_n, _bad = 0, 0


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print(f"FAIL  {label}")


def talk(seconds, seed):
    """Something like speech: noise with a voice's spectrum, in syllables."""
    rng = np.random.default_rng(seed)
    n = int(seconds * FS)
    x = np.convolve(rng.normal(0, 1, n + 64), rng.normal(0, 1, 24) * np.hanning(24), "same")[:n]
    syllable = np.clip(np.sin(2 * np.pi * (3.1 + 0.7 * seed % 2) * np.arange(n) / FS + seed), 0.02, 1)
    x = x * syllable
    return (x / np.abs(x).max() * 14000).astype(np.int16)


def room(pcm, delay_s=0.25, gain=0.3, before_s=2.0, after_s=2.0, noise=20.0):
    """The microphone: quiet, then him through a loudspeaker and a room."""
    x = pcm.astype(np.float64) * gain
    y = np.convolve(x, np.ones(3) / 3, "same")
    y[720:] += 0.4 * x[:-720]
    y = np.concatenate([np.zeros(int((before_s + delay_s) * FS)), y, np.zeros(int(after_s * FS))])
    return y + np.random.default_rng(9).normal(0, noise, len(y))


def pcm16(x):
    return np.clip(np.round(x), -32768, 32767).astype(np.int16)


HIM, SOMEBODY = talk(6.0, 1), talk(0.9, 2)


class Clip:
    def __init__(self, pcm, duration=None):
        self.pcm, self.duration = pcm, duration or len(pcm) / FS


class Desk:
    """Real bus, real BargeIn, a clock, a microphone ring. He starts at t = 100 s; the
    recording began two seconds earlier."""

    def __init__(self, mic, clip, hub=True):
        self.t = 100.0
        self.mic, self.stops = pcm16(mic), []
        desk = self

        class Hub:
            def recent(self, seconds):
                end = int((desk.t - 98.0) * FS)
                return desk.mic[max(0, end - int(seconds * FS)):end]
        self.bus = EventBus(asyncio.get_running_loop())
        self.bi = barge_in.BargeIn(self.bus, stop_fn=self.stops.append, clock=lambda: self.t,
                                   has_reference=lambda: True, register_preroll=lambda p: None,
                                   enabled=True, hub=Hub() if hub else None)
        self.bi.start()
        self.clip, self.log = clip, ""

    async def pub(self, ev, payload):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.bus.publish(make_event(ev, Source.VOICE, payload))
            for _ in range(4):
                await asyncio.sleep(0.005)
        self.log += out.getvalue()

    async def starts(self, text="Replace the operation with a non-zero divisor."):
        await self.pub(Ev.SPEECH_START, {"utterance_id": "u1"})
        await self.pub(Ev.SPEECH_SENTENCE, {"utterance_id": "u1", "text": text, "index": 0})
        self.bi.own_voice.clip_started(self.clip, 100.0)

    async def hears(self, phrase, at):
        self.t = 100.0 + at
        n = len(self.stops)
        self.log = ""
        await self.pub(Ev.VOICE_WAKE, {"phrase": phrase, "mode": "stop"})
        return len(self.stops) > n

    async def close(self):
        self.bi.stop()
        await self.bus.close()


def left_db(log):
    m = re.search(r"left_db=(-?[\d.]+|'?cannot judge'?|\"cannot judge\")", log)
    if m is None:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return "cannot judge"


def with_somebody(at, gain=0.3):
    mic = room(HIM)
    a = int((2.0 + at) * FS)
    mic[a:a + len(SOMEBODY)] += SOMEBODY * gain
    return mic


# ── D10 ──────────────────────────────────────────────────────────────────────

async def t_a_name_pairs_with_stop_only():
    for word, gap in (("quiet", 2.4), ("enough", 1.9), ("silence", 1.0), ("cancel", 1.0),
                      ("shut up", 1.0)):
        d = Desk(with_somebody(3.5), Clip(HIM))
        await d.starts()
        await d.hears("hey jarvis", 4.3 - gap)
        cut = await d.hears(word, 4.3)
        check(not cut, f"'hey jarvis', then {word!r} {gap} s later: he talks on")
        await d.close()
    d = Desk(with_somebody(3.5), Clip(HIM))
    await d.starts()
    await d.hears("jarvis", 3.0)
    check(await d.hears("stop", 4.3), "'jarvis' ... 'stop' 1.3 s later still stops him")
    await d.close()
    d = Desk(with_somebody(3.5), Clip(HIM))
    await d.starts()
    first = await d.hears("jarvis quiet", 4.3)
    check(first, "'jarvis quiet' heard as one phrase still stops him")
    await d.close()
    d = Desk(with_somebody(3.5), Clip(HIM), hub=False)
    await d.starts()
    await d.hears("hey jarvis", 2.0)
    await d.hears("quiet", 2.6)
    check(await d.hears("stop", 3.2), "a noise between the name and the stop does not lose the stop")
    await d.close()


# ── D11: the controller ──────────────────────────────────────────────────────

async def t_his_own_jarvis_stop_is_ignored():
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    cut = await d.hears("jarvis stop", 1.8)
    check(not cut and d.stops == [], "run 011449: a 'jarvis stop' out of his own voice does not cut him")
    db = left_db(d.log)
    check(isinstance(db, float) and db < -8, f"...and the log has what was left ({db} dB)")
    check("nothing is left without his own voice" in d.log and "his_words=" in d.log
          and "limit_db=" in d.log, f"...with the limit and what the clip map had ({d.log.strip()[-160:]})")
    await d.hears("jarvis", 2.6)
    cut = await d.hears("stop", 3.4)
    check(not cut and isinstance(left_db(d.log), float), "the same for a pair across two results")
    await d.close()


async def t_a_real_stop_passes():
    for gain in (0.3, 0.15):
        d = Desk(with_somebody(2.0, gain), Clip(HIM))
        await d.starts()
        cut = await d.hears("jarvis stop", 2.95)
        db = left_db(d.log)
        check(cut and d.stops == ["voice"], f"Kaustav's 'jarvis stop' over him stops him (gain {gain}, {db} dB)")
        check(isinstance(db, float) and db > -8 and "voice stop" in d.log, f"...and is logged with its score ({db})")
        await d.close()
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    d.bi.own_voice._played.append((100.0, [(1.8, "stop")]))        # the map caught this one
    cut = await d.hears("jarvis stop", 1.9)
    check(not cut and isinstance(left_db(d.log), float) and "lag_ms=" in d.log,
          "a stop that the clip map already ignored is measured for the log as well")
    await d.close()


async def t_without_an_answer_the_stop_counts():
    d = Desk(room(HIM), Clip(HIM), hub=False)
    await d.starts()
    check(await d.hears("jarvis stop", 1.8), "no microphone ring: the stop counts")
    check(left_db(d.log) == "cannot judge", f"...and the log says that it could not judge ({left_db(d.log)})")
    await d.close()
    d = Desk(room(HIM), Clip(None, duration=6.0))
    await d.starts()
    check(await d.hears("jarvis stop", 1.8), "a clip without samples: the stop counts")
    await d.close()

    def boom(*a):
        raise RuntimeError("ring fault")
    d = Desk(room(HIM), Clip(HIM))
    d.bi._hub.recent = boom
    await d.starts()
    check(await d.hears("jarvis stop", 1.8), "a fault in the microphone ring: the stop counts")
    await d.close()
    real = sys.modules.get("scipy.linalg")
    sys.modules["scipy.linalg"] = None
    try:
        d = Desk(room(HIM), Clip(HIM))
        await d.starts()
        check(await d.hears("jarvis stop", 1.8), "no scipy: the stop counts")
        await d.close()
    finally:
        if real is None:
            sys.modules.pop("scipy.linalg", None)
        else:
            sys.modules["scipy.linalg"] = real
    # the reference is there but does not line up (a wrong clock): nothing can be taken out
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    d.bi.own_voice._sounds.clear()
    d.bi.own_voice._sounds.append((95.0, Clip(HIM[::-1].copy(), 60.0)))
    d.bi.own_voice._sounds.append((97.0, Clip(talk(5.0, 7))))
    check(await d.hears("jarvis stop", 1.8), "a reference that does not match the sound: the stop counts")
    await d.close()


async def t_saying_it_again_always_works():
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    first = await d.hears("jarvis stop", 1.8)
    twice = await d.hears("jarvis stop", 2.2)
    again = await d.hears("jarvis stop", 3.4)
    check(not first and not twice, "one sound reported twice within 0.4 s is still one sound")
    check(again and "said_again=True" in d.log, "the second 'jarvis stop' counts, whatever the check says")
    await d.close()
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    await d.hears("jarvis stop", 1.4)
    check(not await d.hears("jarvis stop", 5.8), "...but not one 4.4 s later")
    await d.close()


async def t_palm_and_hud_never_ask():
    for ev, payload, name in ((Ev.GESTURE_INTENT, {"intent": "stop"}, "palm"),
                              (Ev.HUD_COMMAND, {"cmd": "stop"}, "HUD")):
        d = Desk(room(HIM), Clip(HIM))
        await d.starts()
        asked = []
        d.bi._left_over = lambda now: asked.append(now)
        d.t = 101.8
        await d.pub(ev, payload)
        check(len(d.stops) == 1 and not asked, f"the {name} stop ends him at once, with no check ({d.stops})")
        await d.close()


# ── D11: the first seconds of his voice (run 122215) ─────────────────────────

def left(desk, *dbs):
    """The check answers these, one per candidate stop."""
    todo = list(dbs)
    desk.bi._left_over = lambda now: todo.pop(0) if todo else None


async def t_early_in_his_voice_more_must_be_left():
    limit = getattr(barge_in, "EARLY_LEFT_OVER_DB", None)
    until = getattr(barge_in, "EARLY_S", 0.0)
    check(limit is not None and -5.3 + 1 <= limit <= -1.1 - 1, f"the early limit is 1 dB or more from -5.3 and from -1.1 ({limit})")
    check(1.93 + 0.3 <= until <= 3.0, f"it holds well past 1.93 s, where the run's false stop came ({until})")
    d = Desk(room(HIM), Clip(HIM))
    await d.starts("I notice you've stepped away, sir.")
    left(d, -5.3)
    cut = await d.hears("jarvis stop", 1.93)
    check(not cut and d.stops == [], "run 122215: -5.3 dB, 1.93 s into his voice, does not cut him")
    check("left_db=-5.3" in d.log and "early=True" in d.log and f"limit_db={limit}" in d.log,
          f"...and the log has the value, the limit and that it was the early one ({d.log.strip()[-170:]})")
    await d.close()
    for db in (-0.4, -0.8, -1.1):
        d = Desk(room(HIM), Clip(HIM))
        await d.starts()
        left(d, db)
        check(await d.hears("jarvis stop", 1.93) and "early=True" in d.log, f"a real stop at {db} dB cuts him there as well")
        await d.close()
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    left(d, -5.3)
    check(await d.hears("jarvis stop", 3.4) and "limit_db=-8" in d.log and "early=False" in d.log,
          "3.4 s into his voice the limit is -8 dB as before")
    await d.close()
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    left(d, None)
    check(await d.hears("jarvis stop", 1.93) and "cannot judge" in d.log, "early and no answer: the stop counts")
    await d.close()


async def t_early_and_measured_for_real():
    """No made-up number: a noise in the room next to his voice, too little to be Kaustav."""
    n = np.random.default_rng(4).normal(0, 1, len(room(HIM)))
    d = Desk(room(HIM) + n * 420, Clip(HIM))
    await d.starts()
    cut = await d.hears("jarvis stop", 1.93)
    db = left_db(d.log)
    check(isinstance(db, float) and -8 < db < -4, f"the noise leaves what the run had left ({db} dB)")
    check(not cut, "...and that is not enough for a stop in his first seconds")
    await d.close()
    d = Desk(with_somebody(1.0), Clip(HIM))
    await d.starts()
    check(await d.hears("jarvis stop", 1.93), f"Kaustav over him at the same moment: he stops ({left_db(d.log)} dB)")
    await d.close()


async def t_a_new_sentence_is_not_a_new_start():
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    d.t = 104.0
    await d.pub(Ev.SPEECH_END, {"utterance_id": "u1"})
    d.t = 104.4
    await d.pub(Ev.SPEECH_START, {"utterance_id": "u2"})
    d.bi.own_voice.clip_started(Clip(HIM), 104.5)
    left(d, -5.3)
    check(await d.hears("jarvis stop", 6.4) and "early=False" in d.log, "the next sentence of the same answer has no early limit")
    await d.close()


async def t_said_again_after_an_early_no():
    for gap in (0.9, 1.5, 3.9):
        d = Desk(room(HIM), Clip(HIM))
        await d.starts()
        left(d, -4.0, -30.0)
        first = await d.hears("jarvis stop", 1.3)
        again = await d.hears("jarvis stop", 1.3 + gap)
        check(not first and again and "said_again=True" in d.log, f"said again {gap} s after an early no: it counts at -30 dB too")
        await d.close()
    d = Desk(room(HIM), Clip(HIM))
    await d.starts()
    left(d, -4.0, -4.0)
    await d.hears("jarvis", 1.25)
    first = await d.hears("stop", 1.4)
    again = await d.hears("jarvis stop", 2.3)
    check(not first and again, "the first one was heard in two pieces: the second still counts")
    await d.close()


async def t_palm_and_hud_early():
    for ev, payload, name in ((Ev.GESTURE_INTENT, {"intent": "stop"}, "palm"),
                              (Ev.HUD_COMMAND, {"cmd": "stop"}, "HUD")):
        for at in (0.1, 1.3, 1.93):
            d = Desk(room(HIM), Clip(HIM))
            await d.starts()
            asked = []
            d.bi._left_over = lambda now: asked.append(now)
            d.t = 100.0 + at
            await d.pub(ev, payload)
            check(len(d.stops) == 1 and not asked, f"{name} {at} s into his voice: he stops, nothing is measured")
            await d.close()


# ── D11: the measurement ─────────────────────────────────────────────────────

def t_the_measurement():
    if left_over is None:
        check(False, "modules/left_over.py exists")
        return
    quiet = np.zeros(FS, np.int16)
    for delay in (0.02, 0.25, 0.7):
        mic = pcm16(room(HIM, delay_s=delay))
        ref = np.concatenate([np.zeros(2 * FS, np.int16), HIM, quiet])
        end = int(5.5 * FS)
        m, r = mic[end - 2 * FS:end], ref[end - int(2.8 * FS):end]
        alone = left_over.left_over_db(m, r)
        both = pcm16(m + np.concatenate([np.zeros(len(m) - len(SOMEBODY)), SOMEBODY * 0.3]))
        other = left_over.left_over_db(both, r)
        check(alone is not None and alone < -12 and other > -6,
              f"delay {delay} s: he alone leaves {alone:.1f} dB, with somebody {other:.1f} dB")
    check(left_over.left_over_db(m, np.zeros_like(r)) is None, "he was silent: no answer")
    check(left_over.left_over_db(np.zeros_like(m), r) is None, "a dead microphone: no answer")
    check(left_over.left_over_db(m[:FS // 2], r) is None, "half a second of recording: no answer")
    check(left_over.left_over_db(m, r[:100]) is None, "too short a reference: no answer")
    check(left_over.left_over_db("x", None) is None, "nonsense: no answer, no exception")
    cost = []
    for _ in range(5):
        t = time.perf_counter()
        left_over.left_over_db(m, r)
        cost.append(time.perf_counter() - t)
    check(min(cost) < 0.1, f"it is quick enough to wait for ({min(cost) * 1000:.0f} ms)")


def t_what_he_played():
    own = barge_in.OwnVoice(None)
    if not hasattr(own, "played"):
        check(False, "OwnVoice.played exists")
        return
    one, two = np.full(FS, 11, np.int16), np.full(FS, 22, np.int16)
    own.clip_started(Clip(one), 10.0)
    own.clip_started(Clip(two), 11.5)
    got = own.played(12.0, 2.5)                       # from 9.5 to 12.0
    want = np.zeros(int(2.5 * FS), np.int16)
    want[FS // 2:FS // 2 + FS], want[2 * FS:] = 11, 22
    check(got is not None and np.array_equal(got, want), "two clips, with the silence before and between")
    got = own.played(10.25, 0.5)
    check(got is not None and got[0] == 0 and (got[-FS // 4 + 2:] == 11).all(), "a clip that has just begun")
    slow = Clip(one)
    own = barge_in.OwnVoice(None)
    own.clip_started(slow, 10.0)
    own.clip_started(slow, 10.6)                      # it waited for the network
    got = own.played(11.6, 1.6)
    check(int((got != 0).sum()) == FS and got[-1] == 11, "a clip that paused is taken once, at its new start")
    own.clip_started(None, 12.0)
    check(own.played(12.5, 1.0) is None, "a sound without a clip: not known")
    own = barge_in.OwnVoice(None)
    own.clip_started(Clip(None, duration=1.0), 10.0)
    own.clip_started(Clip(two), 14.0)
    check(own.played(14.5, 1.0) is not None, "an undecoded clip that ended long ago does not matter")


# ── the real recogniser ──────────────────────────────────────────────────────

def t_replay_through_the_real_model():
    import test_self_cut as T
    fac = wake_kws._VoskFactory()
    text = "Replace the operation with a non-zero divisor, for example one over two, Sir."
    clip, stop = T._sapi_pcm(text), T._sapi_pcm("Jarvis, stop.")
    with contextlib.redirect_stdout(io.StringIO()):
        ready = fac.available() and clip is not None and stop is not None
    if not ready:
        check(True, "replay skipped")
        print("SKIP  replay: no vosk model or no Windows voice")
        return
    alone = room(clip)
    mixed = alone.copy()
    a = int(3.6 * FS)
    mixed[a:a + len(stop)] += stop * 0.4
    for name, mic in (("alone", alone), ("with a real stop", mixed)):
        mic = pcm16(mic)
        clk, pos, got, dbs = [100.0], [0], [], []
        sp = wake_kws.KeywordSpotter(types.SimpleNamespace(noise_floor=lambda: 0.0), publish=lambda e: None,
                                     recognizer_factory=fac, clock=lambda: clk[0])
        hub = types.SimpleNamespace(recent=lambda s: mic[max(0, pos[0] - int(s * FS)):pos[0]])
        b = barge_in.BargeIn(None, stop_fn=print, clock=lambda: clk[0], has_reference=lambda: True,
                             enabled=True, hub=hub, own_voice=barge_in.OwnVoice(None))
        b._on_start(types.SimpleNamespace(payload={"utterance_id": "u"}))
        b.own_voice.clip_started(Clip(clip), 100.0)
        sp.set_mode("stop")

        def hear(ph, mode, ms):
            if clk[0] > 101.2:
                dbs.append((round(clk[0] - 100, 2), ph, b._left_over(clk[0])))
                if not got and b._accept_voice(ph):
                    got.append((round(clk[0] - 100, 2), ph))
        sp.add_listener(hear)
        with contextlib.redirect_stdout(io.StringIO()):
            for i in range(2 * FS, len(mic) - 319, 320):
                pos[0] = i + 320
                clk[0] = 98.0 + pos[0] / FS
                sp.process([mic[i:i + 320]])
        shown = [(t, p, None if d is None else round(d, 1)) for t, p, d in dbs]
        if name == "alone":
            check(not got and all(d is not None and d < -8 for _t, _p, d in dbs),
                  f"he alone, no clip map: whatever the recogniser makes of him stays under the limit ({shown})")
        else:
            check(got and 1.6 <= got[0][0] <= 4.2, f"a real 'Jarvis, stop.' cuts him ({got}, {shown})")


def _run(fn):
    global _n, _bad
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(asyncio.wait_for(fn(), 40))
        else:
            fn()
    except Exception:  # noqa: BLE001 -- a raising test is one failed check
        _n += 1
        _bad += 1
        print(f"FAIL  {fn.__name__} raised")
        traceback.print_exc()


if __name__ == "__main__":
    for _fn in (t_a_name_pairs_with_stop_only, t_his_own_jarvis_stop_is_ignored, t_a_real_stop_passes,
                t_without_an_answer_the_stop_counts, t_saying_it_again_always_works,
                t_palm_and_hud_never_ask, t_early_in_his_voice_more_must_be_left,
                t_early_and_measured_for_real, t_a_new_sentence_is_not_a_new_start,
                t_said_again_after_an_early_no, t_palm_and_hud_early, t_the_measurement, t_what_he_played,
                t_replay_through_the_real_model):
        _run(_fn)
    print("-" * 60)
    print(f"{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
