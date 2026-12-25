import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_tts_prepad_overlap.py - the speaker's wake-up tone plays during the first
clip's synthesis, not after it, and tts_synth_ms is split into its two parts.

WHY THIS EXISTS
---------------
WP-4.8 run 000541 (desk-20261224-000541.log). On all four stream turns,
first_audio - first_sentence - tts_synth came to 151-152 ms. That was
jarvis_tts_prepad_ms (150): `_PygameOutput.start()` played a 30 Hz tone to wake
a speaker that had been idle for 2 s, then slept the tone out before the first
word, after the clip was already synthesised.

  * The tone now starts when the first clip's synthesis starts
    (`begin_prepad`). start() waits only for what is left of it, which is
    nothing once synthesis is longer than the tone.
  * A fast or cached clip still gets the full 150 ms wake-up.
  * tts_synth_ms (1024 ms p50) did not say whether the time went to the cloud
    voice or to the decode for the AEC reference. The first clip now also
    records tts_net_ms and tts_decode_ms.
  * GUARD: the decode stays before playback. The clip's PCM must be in the AEC
    reference from its first sample, or barge-in hears his opening syllable as
    someone else talking.

No sound, no network: pygame, edge-tts and the decoder are fakes, and the
settings are stubbed so the desk's .env is never read.
"""
import asyncio
import contextlib
import io
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))

import speaker  # noqa: E402
from modules import config as _config  # noqa: E402
from modules import turn_timing as tt  # noqa: E402
from modules.contracts import LatencyPayload  # noqa: E402

_checks = 0
_fails: list[str] = []
PREPAD_MS = 150


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


_TMP = tempfile.TemporaryDirectory(prefix="jarvis-prepad-", ignore_cleanup_errors=True)


class _Settings:
    """Settings without the .env: the field defaults, prepad pinned. Not the default log
    folder, which is the desk's: the speaker writes a line for each tone since 2f99d8b."""
    jarvis_log_dir = _TMP.name
    jarvis_log_jsonl = False

    def __init__(self, prepad_ms):
        self.jarvis_tts_prepad_ms = prepad_ms

    def __getattr__(self, name):
        field = _config.Settings.model_fields.get(name)
        if field is None:
            raise AttributeError(name)
        return field.default


class _Log:
    def __init__(self):
        self.tones: list[float] = []
        self.plays: list[float] = []
        self.synth_done: dict[str, float] = {}
        self.pushes: list[tuple[float, int]] = []
        self.pcm_at_start: list[bool] = []


def _fake_pygame(log: _Log):
    playing = {"until": 0.0}

    class _Channel:
        sound = None

        def play(self, sound, loops=0, maxtime=0):
            log.tones.append(time.monotonic())
            self.sound = sound

        def get_sound(self):
            return self.sound

        def stop(self):
            self.sound = None

        def fadeout(self, ms):
            self.sound = None

    def music_play():
        now = time.monotonic()
        log.plays.append(now)
        playing["until"] = now + 0.05

    music = types.SimpleNamespace(
        load=lambda f, hint=None: None,
        play=music_play,
        get_busy=lambda: time.monotonic() < playing["until"],
        stop=lambda: playing.update(until=0.0),
    )
    mixer = types.SimpleNamespace(
        get_init=lambda: (22050, -16, 2),
        find_channel=lambda force=False: _Channel(),
        Sound=lambda buffer=None: object(),
        music=music,
    )
    return types.SimpleNamespace(mixer=mixer)


@contextlib.contextmanager
def rig(synth_s: dict, decode_s: float = 0.0, prepad_ms: int = PREPAD_MS):
    """The real engine and the real _PygameOutput over a fake mixer."""
    log = _Log()
    saved = (speaker.pygame, speaker._synth_mp3, speaker._decode_pcm16k,
             speaker.push_reference_pcm, speaker.USE_LOCAL_TTS,
             speaker.USE_LEGACY_PIPELINE, _config.get_settings)

    async def synth(text, pitch, rate):
        await asyncio.sleep(synth_s.get(text, 0.01))
        log.synth_done[text] = time.monotonic()
        return b"mp3|" + text.encode()

    def decode(mp3):
        if decode_s:
            time.sleep(decode_s)
        return np.zeros(int(16000 * 0.05), dtype=np.int16)

    def push(samples):
        log.pushes.append((time.monotonic(), len(samples)))

    class _Out(speaker._PygameOutput):
        def start(self, clip):
            log.pcm_at_start.append(clip.pcm is not None and len(clip.pcm) == 800)
            super().start(clip)

    speaker.pygame = _fake_pygame(log)
    speaker._synth_mp3, speaker._decode_pcm16k = synth, decode
    speaker.push_reference_pcm = push
    speaker.USE_LOCAL_TTS = False
    speaker.USE_LEGACY_PIPELINE = False
    _config.get_settings = lambda: _Settings(prepad_ms)
    out = _Out()
    speaker._set_output(out)
    speaker.is_system_speaking = False
    try:
        yield log, out
    finally:
        (speaker.pygame, speaker._synth_mp3, speaker._decode_pcm16k,
         speaker.push_reference_pcm, speaker.USE_LOCAL_TTS,
         speaker.USE_LEGACY_PIPELINE, _config.get_settings) = saved
        speaker._set_output(None)


def _speak(sentences, rec_box=None):
    async def gen():
        for s in sentences:
            yield s

    async def run():
        if rec_box is not None:
            rec_box["rec"] = tt.begin_turn()
        with contextlib.redirect_stdout(io.StringIO()):
            await speaker.speak_stream(gen())
        if rec_box is not None:
            tt.end_turn()
    asyncio.run(run())


# ── the tone overlaps synthesis ─────────────────────────────────────────────
def test_a_slow_clip_does_not_wait_for_the_tone():
    first = "The first sentence is here."
    with rig({first: 0.20}) as (log, out):
        _speak([first])
    gap = (log.plays[0] - log.synth_done[first]) if log.plays else None
    check(len(log.tones) == 1, f"one wake-up tone for a sleeping speaker ({len(log.tones)})")
    check(bool(log.tones) and log.tones[0] < log.synth_done.get(first, 0),
          "the tone starts while the clip is still synthesising")
    check(gap is not None and gap < 0.08,
          f"the first word follows synthesis without the 150 ms tone wait ({gap})")


def test_a_fast_clip_still_gets_the_full_wake_up():
    first = "Quick one."
    with rig({first: 0.03}) as (log, out):
        _speak([first])
    wake = (log.plays[0] - log.tones[0]) if log.plays and log.tones else None
    check(len(log.tones) == 1, f"one tone, not two ({len(log.tones)})")
    check(wake is not None and wake >= (PREPAD_MS / 1000.0) - 0.01,
          f"the first word waits out the rest of the tone ({wake})")


def test_a_speaker_that_just_talked_waits_for_no_tone():
    first = "Straight after the last reply."
    with rig({first: 0.10}) as (log, out):
        out._last_audio = time.monotonic()
        _speak([first])
    gap = (log.plays[0] - log.synth_done[first]) if log.plays else None
    check(len(log.tones) == 1, f"the tone keeps an awake speaker awake (test_tts_awake_tone) ({len(log.tones)})")
    check(gap is not None and gap < 0.08, f"and nothing waits for it ({gap})")


def test_the_second_clip_gets_no_tone():
    a, b = "The first sentence is here.", "And the second one follows."
    with rig({a: 0.15, b: 0.05}) as (log, out):
        _speak([a, b])
    check(len(log.plays) == 2 and len(log.tones) == 1,
          f"two clips, one tone ({len(log.plays)} plays, {len(log.tones)} tones)")


def test_prepad_off_plays_no_tone():
    first = "No pre-pad at all."
    with rig({first: 0.05}, prepad_ms=0) as (log, out):
        _speak([first])
    check(log.tones == [] and len(log.plays) == 1, f"prepad 0 = no tone ({len(log.tones)})")


def test_a_stale_early_tone_falls_back_to_the_serial_wake_up():
    with rig({}) as (log, out):
        out._prepad_end = time.monotonic() - 3.0      # begun, over, then 3 s of silence
        out._last_audio = 0.0
        t0 = time.monotonic()
        out._prepad()
        took = time.monotonic() - t0
    check(len(log.tones) == 1 and took >= (PREPAD_MS / 1000.0) - 0.01,
          f"an old tone does not count: the serial tone plays ({len(log.tones)}, {took:.3f})")


# ── the AEC reference is there from the first sample ────────────────────────
def test_the_aec_reference_is_ready_when_playback_starts():
    first = "The first sentence is here."
    with rig({first: 0.15}) as (log, out):
        _speak([first])
    check(log.pcm_at_start == [True],
          f"the clip's PCM is decoded before it starts ({log.pcm_at_start})")
    pushed = sum(n for _, n in log.pushes)
    first_push = (log.pushes[0][0] - log.plays[0]) if log.pushes and log.plays else None
    check(first_push is not None and first_push < 0.05,
          f"the reference is fed from the first poll after play ({first_push})")
    check(pushed == 800, f"every sample of the clip reaches the reference ({pushed})")


# ── tts_synth_ms split in two ───────────────────────────────────────────────
def test_the_first_clip_records_net_and_decode():
    a, b = "The first sentence is here.", "And the second one follows."
    box: dict = {}
    with rig({a: 0.06, b: 0.20}, decode_s=0.03) as (log, out):
        _speak([a, b], box)
    steps = box.get("rec", {}).get("steps", {})
    net, dec, syn = steps.get("tts_net_ms"), steps.get("tts_decode_ms"), steps.get("tts_synth_ms")
    check(net is not None and 50.0 <= net < 150.0,
          f"tts_net_ms = the first clip's voice reply, not the second's ({net})")
    check(dec is not None and 25.0 <= dec < 150.0, f"tts_decode_ms = its decode ({dec})")
    check(syn is not None and net is not None and dec is not None and syn >= net + dec - 5.0,
          f"tts_synth_ms still covers both ({syn})")


def test_the_new_steps_are_published_and_parsed():
    check({"tts_net_ms", "tts_decode_ms"} <= set(tt.STEPS),
          f"turn_timing publishes them ({tt.STEPS})")
    dumped = LatencyPayload(path="stream", tts_synth_ms=1024.0, tts_net_ms=900.0,
                            tts_decode_ms=40.0).model_dump(mode="json", exclude_none=True)
    check(dumped.get("tts_net_ms") == 900.0 and dumped.get("tts_decode_ms") == 40.0,
          f"the latency payload carries them ({sorted(dumped)})")
    import measure_latency as ml
    check(set(tt.STEPS) <= set(ml.STEPS), f"measure_latency knows every step ({ml.STEPS})")
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "desk-20991231-000000.log"
        log.write_text(f"[VOICE_LATENCY] {dumped}\n", encoding="utf-8")
        got = ml.collect([log])
        agg = ml.aggregate(got["latency"])
    rows = {r["step"]: r for r in agg.get("steps", [])}
    check(got["malformed"] == 0, f"the record parses cleanly ({got['malformed']} malformed)")
    check(rows.get("tts_net_ms", {}).get("p50") == 900.0
          and rows.get("tts_decode_ms", {}).get("p50") == 40.0,
          f"and both steps are aggregated ({sorted(rows)})")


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
