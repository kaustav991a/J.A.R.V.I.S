import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_tts_awake_tone.py - the tone that wakes the speaker lasts until his first word.

WHY THIS EXISTS
---------------
WP-4.8 run 222558. Kaustav lost the first word of nearly every reply, but heard the "Yes"
of "Yes, sir?". Both get a 150 ms tone that wakes a Bluetooth speaker. For "Yes, sir?",
which is cached, the word follows the tone at once. For every other reply the tone played
when the request for the voice went out, and then 0.6 to 2.7 s of digital silence came
before the word. Digital silence is what puts such a speaker to sleep. That the speaker
sleeps again so soon is a suspicion; the silence is a measurement.

What must hold:
  * From the start of the tone to the first word there is no silence, however long the
    network takes, and nobody waits longer for the word than before.
  * The tone ends with the wait: when he speaks, is stopped, or the voice never comes.
  * The echo canceller's reference still has each block before SDL gets it, and never
    the tone.

Real: the engine, the decoder, pygame, and SDL writing to a file instead of a
loudspeaker. The file is what is measured. No network, no sound, no .env.
"""
import asyncio
import contextlib
import io
import os
import sys
import time
import traceback

import test_tts_streaming as rig        # first: it isolates .env and logs/, and points SDL at a file

import numpy as np  # noqa: E402

import speaker  # noqa: E402
from modules import turn_timing as tt  # noqa: E402

pg = speaker.pygame
RATE = 44100
LINE = "The quick brown fox jumps over the lazy dog today."
MP3 = rig.speech_mp3(1.3)
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


class Heard:
    """What left the mixer, and the times that go with it."""

    def __init__(self, raw, t_open, **kw):
        self.x = np.abs(raw.reshape(-1, 2).astype(np.int32)).max(axis=1)
        self.__dict__.update(kw)
        self.t_open = t_open
        loud = np.flatnonzero(self.x > 500)
        self.word = int(loud[0]) if len(loud) else None
        self.last_word = int(loud[-1]) if len(loud) else None
        on = np.flatnonzero(self.x[:self.word])
        self.tone = int(on[0]) if len(on) else None

    def silence(self, a=None, b=None):
        """The longest run of digital silence between two samples, in ms."""
        a, b = self.tone if a is None else a, self.word if b is None else b
        if a is None or b is None:
            return 9999.0
        on = np.flatnonzero(self.x[a:b])
        edges = np.concatenate([[-1], on, [b - a]])
        return float(np.diff(edges).max() - 1) * 1000 / RATE

    def tone_ms(self):
        return 0.0 if self.tone is None or self.word is None else (self.word - self.tone) * 1000 / RATE


def speak(cloud, text=LINE, *, idle=True, stop_after=None, after=0.0, prepad_ms=150, then=None):
    """One reply through the real engine, into a new, empty output file."""
    pg.mixer.quit()
    pg.mixer.init()
    t_open = time.monotonic()
    out = speaker._PygameOutput()
    out._last_audio = 0.0 if idle else time.monotonic()
    log, order, real = io.StringIO(), [], (speaker._PygameOutput._prepad_ms, speaker.edge_tts.Communicate,
                                           speaker.push_reference_pcm, speaker._LiveAudio.take)
    ref = []

    def push(samples, *sounds_t):
        ref.extend(int(v) for v in samples)
        real[2](samples, *sounds_t)

    def take(self_, frames):
        before = len(ref)
        block = real[3](self_, frames)
        if block:
            order.append((int(len(block) // (2 * self_.channels) * 16000 / self_.freq), len(ref) - before))
        return block

    speaker._PygameOutput._prepad_ms = lambda self_: prepad_ms
    speaker.edge_tts.Communicate, speaker.push_reference_pcm, speaker._LiveAudio.take = cloud, push, take
    speaker._set_output(out)
    speaker.USE_LOCAL_TTS = speaker.USE_LEGACY_PIPELINE = False
    speaker._ref_buffer.clear()
    times = {}

    async def go():
        rec = tt.begin_turn()

        async def lines():
            yield text

        async def stopper():
            await asyncio.sleep(stop_after)
            times["stop"] = time.monotonic()
            speaker.stop_audio("voice")
        s = asyncio.ensure_future(stopper()) if stop_after is not None else None
        times["ask"] = time.monotonic()
        await speaker.speak_stream(lines(), on_first_audio=lambda: times.setdefault("first", time.monotonic()))
        if s is not None:
            await s
        times["steps"] = dict(rec["steps"])
        tt.end_turn()
        if then is not None:
            await then()
        await asyncio.sleep(after)
    try:
        with contextlib.redirect_stdout(log):
            asyncio.run(go())
            times["busy"] = pg.mixer.get_busy()
        pg.mixer.quit()
        raw = np.fromfile(rig.RAW, dtype=np.int16)
    finally:
        (speaker._PygameOutput._prepad_ms, speaker.edge_tts.Communicate, speaker.push_reference_pcm,
         speaker._LiveAudio.take) = real
        speaker._set_output(None)
        pg.mixer.init()
    return Heard(raw, t_open, log=log.getvalue(), order=order, ref=ref, **times)


def cloud(wait, mp3=MP3):
    """The voice service: the first piece after `wait` seconds, the rest soon after."""
    return rig.Cloud(mp3, [(wait, 0.4), (0.05, 0.3), (0.05, 0.3)])


# ── no silence before the first word ────────────────────────────────────────

def t_no_silence_between_the_tone_and_the_first_word():
    for wait in (0.25, 0.9, 2.4):                        # the desk: 0.6 to 2.7 s
        h = speak(cloud(wait))
        check(h.tone_ms() > wait * 1000 * 0.8, f"voice after {wait} s: the tone runs through the wait ({h.tone_ms():.0f} ms)")
        check(h.silence() < 20, f"...and no silence comes before the word ({h.silence():.0f} ms)")
        check(h.steps.get("tts_net_ms", 0) < wait * 1000 + 120,
              f"...and tts_net_ms is still the network alone ({h.steps.get('tts_net_ms')})")
        late = (h.first - h.ask) - wait
        check(late < 0.2, f"...and the word is not held back ({late * 1000:.0f} ms after the first piece)")


def t_the_log_says_how_long_it_held():
    h = speak(cloud(0.6))
    line = next((ln for ln in h.log.splitlines() if "kept awake" in ln), "")
    ms = int(line.split("tone_ms=")[1].split()[0]) if "tone_ms=" in line else -1
    check(500 < ms < 900, f"one log line has the length of the tone, for the next live run ({line!r})")


def t_a_quick_or_cached_voice_is_as_quick_as_before():
    speaker._PHRASE_CACHE.clear()
    try:
        first = speak(cloud(0.02), "Yes, sir?")
        check(speaker.phrase_cached("Yes, sir?"), "the wake answer is cached")
        h = speak(rig.Cloud(MP3, [(5.0, 1.0)]), "Yes, sir?")       # the cloud would take 5 s
    finally:
        speaker._PHRASE_CACHE.clear()
    for name, r in (("quick", first), ("cached", h)):
        check(0.14 < r.first - r.ask < 0.32, f"{name}: the word comes after the 150 ms that wake the speaker "
                                             f"({(r.first - r.ask) * 1000:.0f} ms)")
        check(r.silence() < 20, f"{name}: with no silence in between ({r.silence():.0f} ms)")


def t_a_speaker_that_is_awake_waits_for_nothing():
    h = speak(cloud(0.02), idle=False)
    check(h.first - h.ask < 0.14, f"he spoke a moment ago: no 150 ms wait ({(h.first - h.ask) * 1000:.0f} ms)")
    h = speak(cloud(0.9), idle=False)
    check(h.tone_ms() > 700 and h.silence() < 20,
          f"but 0.9 s of network silence is filled there too ({h.tone_ms():.0f} ms, {h.silence():.0f} ms)")


def t_a_late_second_sentence_is_covered_as_well():
    late = rig.Cloud(MP3, [(0.1, 1.0)], [(2.2, 1.0)])
    h = speak(late, "This is the first of the two. This is the second one.")
    step = RATE // 100
    loud = h.x[:len(h.x) // step * step].reshape(-1, step).max(axis=1) > 500        # per 10 ms
    edges = np.flatnonzero(np.diff(loud.astype(int)))
    ends, nxt = (int(e + 1) * step for e in edges[1:3])
    gap = (nxt - ends) * 1000 / RATE
    check(gap > 400, f"the second sentence came late ({gap:.0f} ms)")
    check(h.silence(ends, nxt) < 120, f"...and the wait for it was not silent ({h.silence(ends, nxt):.0f} ms)")


# ── the tone ends ───────────────────────────────────────────────────────────

def t_it_ends_when_he_speaks():
    h = speak(cloud(0.5), after=0.8)
    tail = h.x[h.last_word + int(0.3 * RATE):]
    check(len(tail) > 0.3 * RATE and not tail.any(), f"after the line the output is silent ({len(tail) / RATE:.1f} s of it)")
    check(not h.busy, "and no mixer channel is left playing")
    under = h.x[h.word + int(0.6 * RATE):h.last_word]
    check(len(under) > 0, "he speaks on")


def t_a_stop_during_the_wait_ends_it():
    h = speak(cloud(3.0), stop_after=0.4, after=0.5)
    check(h.word is None and "first" not in h.__dict__, "stopped before the voice came: he says nothing")
    on = np.flatnonzero(h.x)
    ran = (on[-1] - on[0]) / RATE if len(on) else -1
    check(0.3 < ran < 0.6, f"the tone stops with him ({ran:.2f} s, stopped after 0.4 s)")
    check(not h.busy, "and no channel is left playing")


def t_a_voice_that_never_comes_ends_it():
    real = speaker._offline_wav
    speaker._offline_wav = lambda text: (_ for _ in ()).throw(RuntimeError("no offline voice"))
    try:
        h = speak(rig.Cloud(MP3, [(0.3, RuntimeError("503"))]), after=0.4)
    finally:
        speaker._offline_wav = real
    check(h.word is None, "nothing was synthesised")
    check(not h.busy and not h.x[-int(0.2 * RATE):].any(), "the tone does not outlive the line")
    limit = getattr(speaker._PygameOutput, "_TONE_MAX_MS", 0)
    check(5_000 <= limit <= 60_000, f"and it has a limit of its own if the cloud hangs ({limit} ms)")


def t_off_is_off():
    h = speak(cloud(0.5), prepad_ms=0)
    check(h.word is not None and h.tone_ms() < 60, f"JARVIS_TTS_PREPAD_MS=0: no tone, and he speaks ({h.tone_ms():.0f} ms)")


# ── the echo canceller ──────────────────────────────────────────────────────

def t_the_reference_comes_first_and_has_no_tone():
    h = speak(cloud(0.9))
    check(len(h.order) > 8 and all(there >= n - 1 for n, there in h.order),
          f"each block is in the reference before SDL has it ({len(h.order)} blocks)")
    whole = speaker._decode_pcm16k(MP3)
    check(abs(len(h.ref) - len(whole)) < 400, f"the reference is the line and nothing else ({len(h.ref)}, {len(whole)})")
    lead = np.flatnonzero(np.abs(np.asarray(h.ref)) > 200)
    check(len(lead) and lead[0] < 0.1 * 16000, "it begins with his voice, not with the tone")


if __name__ == "__main__":
    for fn in [f for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            fn()
        except Exception:  # noqa: BLE001
            _checks += 1                                 # a raising test is one failed check
            _fails.append(fn.__name__)
            print(f"FAIL  {fn.__name__} raised", file=sys.__stdout__)
            traceback.print_exc()
    pg.mixer.quit()
    with contextlib.suppress(OSError):
        os.remove(rig.RAW)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
