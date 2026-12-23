import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_capture_threshold.py - the capture hears him after "Yes, sir?", keeps
his soft words, and says why when it hears nothing.

WHY THIS EXISTS
---------------
WP-4.8 run 214046 (desk-20261223-214046.log), 2026-12-23:
  * captures returned TIMEOUT without a line in the log (recorder.py returned
    "TIMEOUT" silently on the hub path and the legacy path);
  * the onset threshold was computed ONCE per capture from `hub.noise_floor()`,
    and the hub tracked that floor on every frame up to 3x itself, his own
    "Yes, sir?" included, so the threshold opened inflated;
  * once speech had begun, a frame was silence unless it beat that same onset
    threshold, so soft trailing words and the quiet restart after a 2 s
    mid-sentence pause ran the 2.5 s pause clock and cut him off;
  * "Yes, sir?" was synthesised by the cloud voice on every wake, and capture
    only opens after it has played.

Now:
  * every TIMEOUT prints `[EARS] TIMEOUT (...)` with threshold, floor and peak;
  * AudioHub freezes its floor while JARVIS speaks (and 0.5 s after);
  * before speech the onset threshold follows the live floor frame by frame;
  * after onset, silence is END_HYST_DB under the onset threshold (but never
    within END_MIN_DB of the floor);
  * the wake acknowledgements are synthesised once at boot and replayed from
    memory.

No microphone, no speaker, no network.
"""
import asyncio
import contextlib
import io
import queue
import sys
import time
import traceback
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import recorder  # noqa: E402
import speaker  # noqa: E402
from modules.audio_hub import AudioHub  # noqa: E402

_checks = 0
_fails: list[str] = []
FS = 320                                 # 20 ms at 16 kHz
ENERGY = recorder.ENERGY_FLOOR / 32768.0


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def frame(rms):
    """One 20 ms int16 frame whose RMS is `rms` (full scale 1.0)."""
    return np.full(FS, int(round(rms * 32768)), dtype=np.int16)


def seg(rms, seconds):
    return [frame(rms) for _ in range(int(round(seconds / 0.02)))]


class FakeHub:
    """A hub whose tap replays a fixed frame list; constant noise floor."""

    def __init__(self, frames, floor):
        self.frames = frames
        self.floor = floor

    def noise_floor(self):
        return self.floor

    def tap(self, name):
        q = queue.Queue()
        for f in self.frames:
            q.put(f)
        return q

    def untap(self, name):
        pass

    def recent(self, seconds):
        return np.zeros(0, dtype=np.int16)


def capture(frames, floor, **kw):
    hub = FakeHub(frames, floor)
    args = dict(pause_s=2.5, phrase_limit_s=30.0, start_timeout_s=12.0, provisional_s=0.7,
                energy_floor=ENERGY, idle_timeout_s=0.05)
    args.update(kw)
    audio, reason = recorder.capture_utterance(hub, **args)
    secs = 0.0 if audio is None else len(audio.get_raw_data()) / 2 / 16000.0
    return audio, reason, secs


# ── 1. TIMEOUT is never silent ──────────────────────────────────────────────

def test_timeout_reports_threshold_floor_and_peak():
    diag = {}
    try:
        audio, reason = recorder.capture_utterance(
            FakeHub(seg(0.002, 0.6) + seg(0.004, 0.2), 0.002), pause_s=2.5,
            phrase_limit_s=30.0, start_timeout_s=0.5, provisional_s=0.7,
            energy_floor=ENERGY, idle_timeout_s=0.05, diag=diag)
    except TypeError as e:
        check(False, f"capture_utterance takes a diag dict ({e})")
        return
    check(audio is None and reason == "timeout", f"quiet room: timeout ({reason})")
    check(abs(diag.get("floor", -1) - 0.002) < 1e-9 and diag.get("onset_thr", 0) > 0.002,
          f"diag carries floor and onset threshold ({diag})")
    check(abs(diag.get("peak", 0) - 0.002) < 2e-4, f"diag carries the loudest pre-speech frame ({diag})")
    line = recorder.timeout_line(diag, "hub")
    for key in ("[EARS] TIMEOUT (hub)", "onset_thr=", "floor=", "peak=", "peak/thr="):
        check(key in line, f"the TIMEOUT line names {key!r} ({line})")


def test_both_timeout_branches_print_it():
    src = (HERE / "recorder.py").read_text(encoding="utf-8")
    hub = src[src.index("def _listen_hub"):src.index("def listen_to_mic")]
    i_none = hub.index("if audio is None:")
    check("print(timeout_line(diag, \"hub\")" in hub[i_none:i_none + 200],
          "the hub path prints the TIMEOUT line")
    leg = src[src.index("except sr.WaitTimeoutError:"):][:500]
    check("timeout_line(" in leg and 'return "TIMEOUT"' in leg,
          "the legacy WaitTimeoutError branch prints it too")


# ── 2. his own voice does not raise the floor ───────────────────────────────

class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _hub(probe, clock):
    try:
        return AudioHub(stream_factory=lambda cb, dev: None, publish=lambda e: None,
                        is_speaking=probe, clock=clock), True
    except TypeError:
        return AudioHub(stream_factory=lambda cb, dev: None, publish=lambda e: None), False


def _feed(hub, frames, clock):
    for f in frames:
        hub._ingest(f)
        clock.t += 0.02


def _yes_sir_echo():
    """Speaker bleed ramping up from the floor, as a spoken word does."""
    out, r = [], 0.002
    for _ in range(40):
        r = min(r * 1.08, 0.05)
        out.append(frame(r))
    return out + seg(0.05, 0.3)


def test_speaker_bleed_does_not_raise_the_floor():
    speaking = {"on": False}
    clock = Clock()
    hub, has_probe = _hub(lambda: speaking["on"], clock)
    _feed(hub, seg(0.002, 2.0), clock)
    quiet = hub.noise_floor()
    speaking["on"] = True
    _feed(hub, _yes_sir_echo(), clock)
    speaking["on"] = False
    _feed(hub, seg(0.004, 0.3), clock)            # the room's tail, inside the hold
    after = hub.noise_floor()
    check(after <= quiet * 1.2,
          f"'Yes, sir?' through the speaker leaves the floor alone ({quiet:.4f} -> {after:.4f})")
    thr = max(after * 10 ** (recorder.ONSET_DB / 20.0), ENERGY)
    check(0.012 > thr, f"so his normal voice (0.012) clears the next onset threshold ({thr:.4f})")
    _feed(hub, seg(0.003, 2.0), clock)            # after the hold the floor tracks again
    check(hub.noise_floor() > quiet * 1.2,
          f"after the hold the floor follows the room again ({hub.noise_floor():.4f})")


def test_onset_threshold_follows_the_live_floor():
    """Capture opened right after an inflated reading; the floor settles."""
    class Settling(FakeHub):
        def __init__(self, frames):
            super().__init__(frames, 0.02)
            self.calls = 0

        def noise_floor(self):
            self.calls += 1
            return 0.02 if self.calls <= 3 else 0.002

    hub = Settling(seg(0.002, 0.5) + seg(0.012, 1.0) + seg(0.001, 3.0))
    audio, reason = recorder.capture_utterance(
        hub, pause_s=2.5, phrase_limit_s=30.0, start_timeout_s=12.0, provisional_s=0.7,
        energy_floor=ENERGY, idle_timeout_s=0.05)
    check(audio is not None and reason == "ok",
          f"speech at 0.012 is heard once the floor settles to 0.002 ({reason})")


# ── 3. a pause or a soft tail stays in one capture ──────────────────────────

FLOOR = 0.002                                     # onset 0.0056, still-speaking 0.0028


def test_two_second_pause_then_soft_restart_is_one_capture():
    frames = seg(0.001, 0.3) + seg(0.02, 1.0) + seg(0.001, 2.0) + seg(0.004, 1.5) + seg(0.001, 3.0)
    audio, reason, secs = capture(frames, FLOOR)
    check(reason == "ok" and secs >= 1.0 + 2.0 + 1.5,
          f"speech, 2 s pause, soft restart: one capture holding all of it ({reason}, {secs:.2f} s)")


def test_trailing_soft_speech_is_kept():
    frames = seg(0.001, 0.3) + seg(0.02, 1.0) + seg(0.004, 3.0) + seg(0.001, 3.0)
    audio, reason, secs = capture(frames, FLOOR)
    check(reason == "ok" and secs >= 1.0 + 3.0 + 2.5,
          f"3 s of soft trailing words are not cut at 2.5 s ({reason}, {secs:.2f} s)")


def test_room_hum_still_ends_the_capture():
    frames = seg(0.001, 0.3) + seg(0.02, 1.0) + seg(FLOOR * 1.2, 6.0)
    audio, reason, secs = capture(frames, FLOOR)
    check(reason == "ok" and secs < 1.0 + 3.0 + 0.5,
          f"a hum just above the floor is still silence ({reason}, {secs:.2f} s)")


def test_end_threshold_shape():
    try:
        on = recorder.onset_threshold(FLOOR, ENERGY)
        end = recorder.end_threshold(on, FLOOR)
    except AttributeError as e:
        check(False, f"onset/end thresholds exist ({e})")
        return
    check(end < on, f"still-speaking threshold is under the onset threshold ({end:.4f} < {on:.4f})")
    check(end >= FLOOR * 10 ** (recorder.END_MIN_DB / 20.0) - 1e-12,
          "and never within END_MIN_DB of the floor")


# ── 4. the wake acknowledgement does not wait on the cloud ──────────────────

class FakeOut:
    def __init__(self):
        self.started = []
        self._end = 0.0

    def start(self, clip):
        self.started.append(time.monotonic())
        self._end = time.monotonic() + clip.duration

    def busy(self):
        return time.monotonic() < self._end

    def stop(self):
        self._end = 0.0

    def play_effect(self, s):
        pass


def test_wake_ack_plays_from_memory():
    synth = []

    async def slow_synth(text, pitch, rate):
        synth.append(text)
        await asyncio.sleep(1.0)                  # a cloud round trip
        return b"mp3|" + text.encode()

    saved = (speaker._synth_mp3, speaker._decode_pcm16k, speaker.push_reference_pcm,
             speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE)
    cache = getattr(speaker, "_PHRASE_CACHE", None)
    if cache is not None:
        cache.clear()
    speaker._synth_mp3 = slow_synth
    speaker._decode_pcm16k = lambda mp3: np.zeros(int(16000 * 0.3), dtype=np.int16)
    speaker.push_reference_pcm = lambda s: None
    speaker.USE_LOCAL_TTS = False
    speaker.USE_LEGACY_PIPELINE = False
    speaker._set_output(FakeOut())
    speaker.is_system_speaking = False

    async def run():
        prewarm = getattr(speaker, "prewarm_phrases", None)
        with contextlib.redirect_stdout(io.StringIO()):
            if prewarm is not None:
                await prewarm()
            else:
                await speaker.speak_text("Yes, sir?")   # pre-fix: the only way to "warm" it
            before = len(synth)
            t0 = time.monotonic()
            await speaker.speak_text("Yes, sir?")
            return before, time.monotonic() - t0

    try:
        before, took = asyncio.run(run())
        check(len(synth) == before, f"the second 'Yes, sir?' made no synthesis call ({synth})")
        check(took < 0.8, f"...so it is ready in playback time, not a cloud round trip ({took:.2f} s)")
        check(getattr(speaker, "phrase_cached", lambda t: False)("Yes, Madam?"),
              "both acknowledgements are prewarmed")
    finally:
        (speaker._synth_mp3, speaker._decode_pcm16k, speaker.push_reference_pcm,
         speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE) = saved
        speaker._set_output(None)
        if cache is not None:
            cache.clear()


def test_offline_voice_is_not_frozen_into_the_cache():
    async def dead(text, pitch, rate):
        raise RuntimeError("403")

    saved = (speaker._synth_mp3, speaker._offline_wav, speaker._decode_pcm16k,
             speaker._offline_warned)
    cache = getattr(speaker, "_PHRASE_CACHE", None)
    if cache is None:
        check(False, "speaker has a phrase cache")
        return
    cache.clear()
    speaker._synth_mp3 = dead
    speaker._offline_wav = lambda text: b"RIFFwav"
    speaker._decode_pcm16k = lambda b: None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            clip = asyncio.run(speaker._synth_clip("Yes, sir?", "+0Hz", "+0%"))
        check(clip.fmt == "wav" and not speaker.phrase_cached("Yes, sir?"),
              "an offline-voice stand-in is played but not cached")
    finally:
        (speaker._synth_mp3, speaker._offline_wav, speaker._decode_pcm16k,
         speaker._offline_warned) = saved
        cache.clear()


def test_boot_prewarms_and_the_acks_are_the_cached_ones():
    src = (HERE / "main.py").read_text(encoding="utf-8")
    check("_spawn_lifespan_task(speaker.prewarm_phrases()" in src, "boot prewarms the acknowledgements")
    check("AudioHub(is_speaking=lambda: speaker.is_system_speaking)" in src,
          "the hub is told when JARVIS is speaking")
    phrases = getattr(speaker, "CACHED_PHRASES", ())
    for ack in ('speaker.speak_text("Yes, sir?")', 'speaker.speak_text("Yes, Madam?")'):
        text = ack.split('"')[1]
        check(ack in src and text in phrases, f"the wake ack {text!r} is a cached phrase")


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _checks += 1                     # a raising test is one failed check
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
