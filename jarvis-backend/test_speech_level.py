import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_speech_level.py - the HUD's ring moves with his voice, and shuts when he stops.

`speech.level` carried a loudness only, about 16 times a second, and nothing at all when he
stopped: the ring held its last value until the HUD gave up on it 400 ms later.

Now each frame has eight bands from 80 Hz to 8 kHz, there are 20 to 25 a second, and the
last one is all zeros. It is sent before the sound itself is stopped.

Real: the band arithmetic, the meter and its thread, speaker.py's playback, the event bus.
Not real: the synthesis and the output device (test_speech_engine's rig). No network, no
.env, no row in logs/.

Run: venv\\Scripts\\python.exe test_speech_level.py
"""
import asyncio
import math
import os
import sys
import tempfile
import threading
import time
import traceback

_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import dotenv  # noqa: E402

dotenv.load_dotenv = lambda *a, **k: False
from modules import config  # noqa: E402

config.Settings.model_config["env_file"] = None
config.get_settings.cache_clear()

import numpy as np  # noqa: E402
from pydantic import ValidationError  # noqa: E402

import speaker  # noqa: E402
import test_speech_engine as engine  # noqa: E402
from modules import speech_level  # noqa: E402
from modules.contracts import Ev, Priority, Source, SpeechLevelPayload, make_event  # noqa: E402
from modules.event_bus import EventBus, set_bus  # noqa: E402

ZERO = {"rms": 0.0, "peak": 0.0, "bands": [0.0] * 8}
RATE = 16000
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def tone(hz, seconds=0.05, amp=8000):
    t = np.arange(int(seconds * RATE)) / RATE
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.int16)


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.002)
    return cond()


# ── the arithmetic ───────────────────────────────────────────────────────────

def t_every_input_gives_eight_finite_levels():
    rng = np.random.default_rng(1)
    loud = np.where(np.arange(800) % 40 < 20, 32767, -32768).astype(np.int16)
    cases = {
        "nothing": None, "empty": np.zeros(0, np.int16), "one sample": np.array([500], np.int16),
        "ten samples": tone(300)[:10], "half a window": tone(300)[:400], "silence": np.zeros(800, np.int16),
        "a constant": np.full(800, 1000, np.int16), "full scale": loud, "the most negative": np.full(800, -32768, np.int16),
        "noise": rng.integers(-32768, 32767, 800).astype(np.int16), "a second of noise": rng.integers(-9000, 9000, RATE),
        "NaN": np.full(800, np.nan), "infinity": np.full(800, np.inf), "two channels": np.zeros((400, 2), np.int16),
    }
    for name, x in cases.items():
        got = speech_level.measure(x)
        every = [got["rms"], got["peak"], *got["bands"]]
        check(set(got) == {"rms", "peak", "bands"} and len(got["bands"]) == 8, f"{name}: rms, peak and eight bands")
        check(all(type(v) is float and math.isfinite(v) and 0.0 <= v <= 1.0 for v in every), f"{name}: each 0..1 ({every})")
        SpeechLevelPayload(**got)
    for name in ("nothing", "empty", "silence", "NaN", "infinity"):
        check(speech_level.measure(cases[name]) == ZERO, f"{name} is all zeros")
    short = speech_level.measure(cases["ten samples"])
    check(short["rms"] > 0 and short["bands"] == [0.0] * 8, "a piece too short for a pitch still has its loudness")
    a, b = speech_level.silent(), speech_level.silent()
    a["bands"][0] = 1.0
    check(b == ZERO, "two silent frames do not share a list")


def t_low_and_high_sounds_light_different_bands():
    edges = np.geomspace(80, 8000, 9)
    for i in range(8):
        hz = float(np.sqrt(edges[i] * edges[i + 1]))
        bands = speech_level.measure(tone(hz))["bands"]
        check(int(np.argmax(bands)) == i, f"{hz:.0f} Hz is band {i} ({np.round(bands, 2)})")
    low, high = speech_level.measure(tone(110))["bands"], speech_level.measure(tone(6000))["bands"]
    check(sum(low[:2]) > 20 * sum(low[5:]) and sum(high[7:]) > 20 * sum(high[:5]),
          f"a hum and a hiss share nothing ({np.round(low, 3)}, {np.round(high, 3)})")
    quiet, loud = speech_level.measure(tone(300, amp=1000)), speech_level.measure(tone(300, amp=8000))
    check(abs(loud["bands"][2] / quiet["bands"][2] - 8) < 0.2, "eight times louder is eight times higher")
    x = speech_level.measure(tone(1000))
    check(abs(math.sqrt(sum(b * b for b in x["bands"]) / 8) / x["rms"] - 1) < 0.05,
          "the bands together are as loud as rms, so the ring is no dimmer than it was without them")


def t_the_contract_takes_nothing_else():
    good = speech_level.measure(tone(300))
    for name, bad in (("seven bands", {"bands": [0.1] * 7}), ("nine bands", {"bands": [0.1] * 9}),
                      ("a band over 1", {"bands": [0.1] * 7 + [1.2]}), ("a NaN band", {"bands": [0.1] * 7 + [math.nan]}),
                      ("a negative rms", {"rms": -0.1}), ("an infinite peak", {"peak": math.inf})):
        try:
            SpeechLevelPayload(**{**good, **bad})
            check(False, f"{name} was accepted")
        except ValidationError:
            check(True, name)


# ── the meter ────────────────────────────────────────────────────────────────

def t_the_pace_is_20_to_25_a_second():
    for poll in (0.010, 0.0125, 0.0156, 0.020):          # Windows sleeps in steps of up to 15.6 ms
        m, now, n = speech_level.SpeechMeter(lambda *a: None), 0.0, 0
        m._due_t = 0.0
        while now < 20.0:
            n += m.due(now)
            now += poll
        check(20 <= n / 20 <= 25, f"polled every {poll * 1000:.1f} ms: {n / 20:.1f} frames a second")
    m = speech_level.SpeechMeter(lambda *a: None)
    m.due(1.0)
    check(m.due(3.0) and not m.due(3.001) and not m.due(3.02), "after a stall there is one frame, not a burst")


class Sink:
    def __init__(self, fail=False):
        self.got, self.fail = [], fail
        self.meter = speech_level.SpeechMeter(self)

    def __call__(self, uid, levels, closing):
        self.got.append((uid, levels, closing))
        if self.fail:
            raise RuntimeError("the bus is gone")


def t_one_zero_frame_and_nothing_after_it():
    s = Sink()
    s.meter.close()
    check(s.got == [], "a stop while he is silent sends nothing")
    s.meter.open("a")
    s.meter.offer("a", tone(300))
    check(wait_for(lambda: len(s.got) == 1) and s.got[0][1]["rms"] > 0.1, "a level goes out")
    real, gate, entered = speech_level.measure, threading.Event(), threading.Event()

    def slow(x):
        entered.set()
        gate.wait(3)
        return real(x)

    speech_level.measure = slow
    try:
        s.meter.offer("a", tone(300))
        entered.wait(3)                                  # the stop lands while a level is worked out
        s.meter.close()
        check(s.got[-1] == ("a", ZERO, True), f"the stop does not wait for it ({s.got[-1]})")
        n = len(s.got)
        gate.set()
        time.sleep(0.05)
    finally:
        speech_level.measure = real
    s.meter.offer("a", tone(300))
    time.sleep(0.05)
    check(len(s.got) == n, "neither that level nor a later one comes out after the zeros")
    s.meter.close()
    s.meter.close("a")
    check(len(s.got) == n, "closing again sends nothing")
    s.meter.open("b")
    s.meter.close("a")
    check(len(s.got) == n, "the end of the old utterance does not close the new one")
    s.meter.close("b")
    check(s.got[-1] == ("b", ZERO, True), "its own does")


def t_a_failure_stays_in_the_meter():
    s = Sink(fail=True)
    s.meter.open("a")
    for _ in range(3):
        n = len(s.got)
        s.meter.offer("a", tone(300))
        check(wait_for(lambda: len(s.got) == n + 1), "the thread goes on after a failed publish")
    s.meter.offer("a", object())
    s.meter.close()
    check(s.got[-1][2] is True, "and the stop still tries to say zero")
    buf = tone(300)
    s.fail = False
    s.meter.open("c")
    s.meter.offer("c", buf)
    piece = s.meter._piece
    check(piece is None or not np.shares_memory(piece[1], buf), "playback hands over a copy")


# ── the bus ──────────────────────────────────────────────────────────────────

def t_a_stop_does_not_wait_in_the_bus():
    async def go():
        bus, got = EventBus(asyncio.get_running_loop(), coalesce_s=0.2), []
        bus.subscribe(Ev.SPEECH_LEVEL, got.append, name="t")
        await asyncio.sleep(0)
        loud = make_event(Ev.SPEECH_LEVEL, Source.VOICE, speech_level.measure(tone(300)), priority=Priority.AMBIENT)
        bus.publish(loud)
        bus.publish(make_event(Ev.SPEECH_LEVEL, Source.VOICE, ZERO, priority=Priority.SAFETY))
        await asyncio.sleep(0.02)
        check([e.payload for e in got] == [ZERO], f"the zeros are out long before the flush ({len(got)})")
        await asyncio.sleep(0.3)
        check(len(got) == 1, "and the level that was waiting never follows them")
        close = getattr(bus, "close", None)
        r = close() if close else None
        if asyncio.iscoroutine(r):
            await r
    asyncio.run(asyncio.wait_for(go(), 10))


# ── his real playback ────────────────────────────────────────────────────────

def speak(text, stop_after=None):
    """Speak through speaker.py; returns the events with the time each arrived."""
    rng = np.random.default_rng(2)
    seen = {"order": [], "stop_t": None, "swallowed": 0.0}

    async def go():
        bus, got = EventBus(asyncio.get_running_loop()), []
        set_bus(bus)
        bus.subscribe("*", lambda e: got.append((time.monotonic(), e)), name="t")
        with engine.Rig(delay=0.01, dur=0.8) as r:
            speaker._decode_pcm16k = lambda mp3: rng.integers(-9000, 9000, int(RATE * r.dur)).astype(np.int16)
            push, offer = speaker.push_reference_pcm, speaker._meter.offer

            def pushed(samples):
                seen["order"].append(("aec", np.array(samples)))
                push(samples)

            def offered(uid, samples):
                seen["order"].append(("meter", np.array(samples)))
                t0 = time.perf_counter()
                offer(uid, samples)
                seen["swallowed"] = max(seen["swallowed"], time.perf_counter() - t0)

            publish = speaker._meter._publish

            def published(uid, levels, closing):
                if closing:
                    seen["order"].append(("zeros", None))
                publish(uid, levels, closing)

            speaker.push_reference_pcm, speaker._meter.offer, speaker._meter._publish = pushed, offered, published
            try:
                job = asyncio.ensure_future(speaker.speak_text(text))
                if stop_after is not None:
                    await engine._wait_for(lambda: sum(e.type == Ev.SPEECH_LEVEL for _, e in got) >= stop_after)
                    real_stop = r.out.stop
                    r.out.stop = lambda: (seen["order"].append(("silence", None)), real_stop())
                    seen["order"].append(("stop", None))
                    seen["stop_t"] = time.monotonic()
                    await asyncio.to_thread(speaker.stop_audio, "voice")
                await job
            finally:
                del speaker._meter.offer
                speaker._meter._publish = publish
            await asyncio.sleep(0.12)
        set_bus(None)
        return got
    got = asyncio.run(asyncio.wait_for(go(), 20))
    return got, [(t, e) for t, e in got if e.type == Ev.SPEECH_LEVEL], seen


def t_he_speaks_a_line_to_its_end():
    got, levels, seen = speak("Alpha sentence number one. Bravo sentence number two.")
    body = levels[:-1]
    check(len(body) > 15, f"levels come while he speaks ({len(body)})")
    check(all(len(e.payload["bands"]) == 8 and max(e.payload["bands"]) > 0 for _, e in body), "each with eight bands")
    rate = (len(body) - 1) / (body[-1][0] - body[0][0])
    print(f"      {rate:.1f} frames a second over two clips and the gap between them")
    check(14 <= rate <= 26, f"at about 22 a second ({rate:.1f})")     # the pace itself is tested above
    zeros = [e for _, e in levels if e.payload == ZERO]
    check(len(zeros) == 1 and levels[-1][1].payload == ZERO, f"then one frame of zeros, the last ({len(zeros)})")
    kinds = [e.type for _, e in got]
    check(kinds.index(Ev.SPEECH_END) > max(i for i, k in enumerate(kinds) if k == Ev.SPEECH_LEVEL), "before speech.end")
    aec = np.concatenate([s for k, s in seen["order"] if k == "aec"])
    first = [k for k, _ in seen["order"]]
    check(first.index("aec") < first.index("meter"), "the echo canceller gets each piece first")
    sent = {a.tobytes() for a in np.lib.stride_tricks.sliding_window_view(aec, 160)[:, :8].copy()}
    check(all(s[-160:][:8].tobytes() in sent for k, s in seen["order"] if k == "meter"),
          "the meter only ever sees what the canceller already has")
    check(seen["swallowed"] < 0.005, f"handing it over takes no time ({seen['swallowed'] * 1000:.2f} ms at worst)")


def t_he_is_cut_off():
    got, levels, seen = speak("Alpha sentence number one. Bravo sentence number two.", stop_after=6)
    late = [(t, e) for t, e in levels if t >= seen["stop_t"]]
    zeros = [(t, e) for t, e in levels if e.payload == ZERO]
    check(len(zeros) == 1 and levels[-1] == zeros[0], f"one frame of zeros, and it is the last ({len(zeros)})")
    print(f"      zeros {(zeros[0][0] - seen['stop_t']) * 1000:.1f} ms after the stop")
    check((zeros[0][0] - seen["stop_t"]) < 0.2, "out at once")
    order = [k for k, _ in seen["order"]]
    check(order.index("stop") < order.index("zeros") < order.index("silence"),
          f"even before the sound itself is cut ({order[order.index('stop'):]})")
    check(len(late) <= 2, f"nothing trails behind the cut ({len(late)})")
    kinds = [e.type for _, e in got]
    check(kinds.index(Ev.SPEECH_INTERRUPTED) > max(i for i, k in enumerate(kinds) if k == Ev.SPEECH_LEVEL),
          "the zeros come before speech.interrupted")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
    check(str(config.get_settings().jarvis_log_dir) == _TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.stdout.flush()
    os._exit(1 if _fails else 0)
