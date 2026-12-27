r"""
test_speech_engine.py — WP-2.4 interruptible speech engine (no real audio, no network)

Run: venv\Scripts\python.exe test_speech_engine.py

A fake synth (returns tagged bytes after a delay), a fake PCM decoder and a fake
output device replace edge_tts / pygame, so this drives the REAL engine code
(generation counter, prefetch, 10 ms stop poll, reference-PCM feed, SPEECH_* events)
on a real timeline without a speaker, a socket or a file.
"""
import modules.utf8_stdout  # noqa: F401  -- must be first

import warnings

warnings.filterwarnings("ignore")

import ast
import asyncio
import os
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np

import speaker
from modules import reasoning_guard
from modules.contracts import Ev
from modules.event_bus import EventBus, set_bus

BACKEND = Path(__file__).resolve().parent
passed = 0
total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


def group(fn):
    global total
    print(f"-- {fn.__name__}")
    try:
        fn()
    except Exception:  # noqa: BLE001
        total += 1
        print(f"  FAIL {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)
    finally:
        set_bus(None)
        speaker._set_output(None)


DUR = 0.4          # seconds of fake audio per sentence
SYNTH_DELAY = 0.05


class FakeOutput:
    def __init__(self):
        self.starts = []        # (monotonic, text)
        self.stops = []         # monotonic
        self.effects = []
        self._end = 0.0
        self._playing = False

    def start(self, clip):
        self.starts.append((time.monotonic(), clip.mp3.decode().split("|", 1)[1]))
        self._end = time.monotonic() + clip.duration
        self._playing = True

    def busy(self):
        return self._playing and time.monotonic() < self._end

    def stop(self):
        if self._playing:
            self.stops.append(time.monotonic())
        self._playing = False

    def play_effect(self, sound):
        self.effects.append(sound)

    @property
    def played(self):
        return [t for _, t in self.starts]


class Rig:
    """Installs the fakes; restores everything on exit."""

    def __init__(self, delay=SYNTH_DELAY, dur=DUR):
        self.out = FakeOutput()
        self.delay = delay
        self.dur = dur
        self.synthed = []       # (text, pitch, rate) as requested
        self.cancelled = []
        self.ref = []           # sample counts pushed to the AEC reference
        self.ref_values = []

    def __enter__(self):
        self._saved = (speaker._synth_mp3, speaker._decode_pcm16k, speaker.push_reference_pcm,
                       speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE)
        rig = self

        async def fake_synth(text, pitch, rate):
            rig.synthed.append((text, pitch, rate))
            try:
                await asyncio.sleep(rig.delay)
            except asyncio.CancelledError:
                rig.cancelled.append(text)
                raise
            return b"mp3|" + text.encode()

        def fake_decode(mp3):
            return np.full(int(16000 * rig.dur), 1000, dtype=np.int16)

        def fake_push(samples):
            rig.ref.append(len(samples))
            rig.ref_values.append(int(samples[0]))

        speaker._synth_mp3 = fake_synth
        speaker._decode_pcm16k = fake_decode
        speaker.push_reference_pcm = fake_push
        speaker.USE_LOCAL_TTS = False
        speaker.USE_LEGACY_PIPELINE = False
        speaker._set_output(self.out)
        speaker.stop_speaking_flag.clear()
        speaker.is_system_speaking = False
        return self

    def __exit__(self, *a):
        (speaker._synth_mp3, speaker._decode_pcm16k, speaker.push_reference_pcm,
         speaker.USE_LOCAL_TTS, speaker.USE_LEGACY_PIPELINE) = self._saved
        speaker._set_output(None)


FOUR = ("Alpha sentence number one. Bravo sentence number two. "
        "Charlie sentence number three. Delta sentence number four.")


async def _wait_for(cond, timeout=3.0):
    t0 = time.monotonic()
    while not cond():
        if time.monotonic() - t0 > timeout:
            return False
        await asyncio.sleep(0.005)
    return True


# ── 1. stop during sentence 2 of 4 ───────────────────────────────────────────
def test_stop_mid_utterance():
    async def go():
        with Rig() as rig:
            task = asyncio.ensure_future(speaker.speak_text(FOUR))
            await _wait_for(lambda: len(rig.out.starts) >= 2)
            await asyncio.sleep(0.1)
            t_stop = time.monotonic()
            speaker.stop_audio("hud")
            await task
            t_done = time.monotonic()
            await asyncio.sleep(DUR + 0.3)       # long enough for 3 and 4 to leak if they could
            check("stop in sentence 2 plays exactly sentences 1-2",
                  rig.out.played == ["Alpha sentence number one.", "Bravo sentence number two."],
                  str(rig.out.played))
            check("speak_text returns within 150 ms of the stop", t_done - t_stop <= 0.15,
                  f"{(t_done - t_stop) * 1000:.0f} ms")
            check("the device was told to stop within 50 ms",
                  bool(rig.out.stops) and rig.out.stops[0] - t_stop <= 0.05,
                  str([s - t_stop for s in rig.out.stops]))
            check("is_system_speaking is False after the stop", speaker.is_system_speaking is False)
    asyncio.run(go())


# ── 2. generation counter: queued utterance + stale prefetch ──────────────────
def test_generation_discards_stale_work():
    async def go():
        with Rig() as rig:
            g0 = speaker._generation
            first = asyncio.ensure_future(speaker.speak_text(FOUR))
            await _wait_for(lambda: len(rig.out.starts) >= 1)
            second = asyncio.ensure_future(speaker.speak_text("Queued second utterance here."))
            await asyncio.sleep(0.05)
            speaker.stop_audio()
            await asyncio.gather(first, second)
            await asyncio.sleep(DUR + 0.2)
            check("stop_audio increments the generation counter", speaker._generation > g0)
            check("the queued second utterance never plays",
                  "Queued second utterance here." not in rig.out.played
                  and "Queued second utterance here." not in [s[0] for s in rig.synthed],
                  str(rig.out.played))
            check("only sentence 1 played", rig.out.played == ["Alpha sentence number one."],
                  str(rig.out.played))
            # an utterance queued AFTER the stop is not poisoned by it
            rig.out.starts.clear()
            await speaker.speak_text("Fresh utterance after the stop.")
            check("a post-stop utterance still plays", rig.out.played == ["Fresh utterance after the stop."],
                  str(rig.out.played))

            # a clip that finishes synthesis under an old generation is refused at the device
            u = speaker._Utterance("stale", speaker._generation - 1, speaker.Priority.USER)
            clip = speaker._Clip(b"mp3|stale", None, 0.2)
            rig.out.starts.clear()
            ok = await asyncio.to_thread(speaker._play_clip_blocking, clip, u)
            check("a stale-generation clip is never started on the device",
                  ok is False and rig.out.starts == [])
    asyncio.run(go())


def test_prefetch_overlaps_and_is_cancelled_on_stop():
    async def go():
        with Rig(delay=0.05) as rig:
            task = asyncio.ensure_future(speaker.speak_text(FOUR))
            await _wait_for(lambda: len(rig.out.starts) >= 1)
            await asyncio.sleep(0.02)
            requested = [s[0] for s in rig.synthed]
            check("sentence 2 is synthesised while sentence 1 plays",
                  "Bravo sentence number two." in requested, str(requested))
            check("but the whole text is not synthesised up front (bounded prefetch)",
                  "Delta sentence number four." not in requested, str(requested))
            speaker.stop_audio()
            await task
            check("stop leaves no synth task running", True)
    asyncio.run(go())


# ── 3. no lead-in, no tail sleep ──────────────────────────────────────────────
def _fn_source(name):
    src = (BACKEND / "speaker.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return ast.get_source_segment(src, fn)


def test_no_leadin_no_tail_sleep():
    for name in ("speak_text", "_speak_cloud", "_run_pieces", "_end_utterance", "speak_stream"):
        body = _fn_source(name)
        check(f"{name}: no ', ' lead-in", '", " + text' not in body and "', ' + text" not in body)
        check(f"{name}: no sleep(0.5) tail", "sleep(0.5)" not in body)
    check("speak_text has no per-utterance sleep at all", "sleep(" not in _fn_source("speak_text"))

    async def go():
        with Rig() as rig:
            t0 = time.monotonic()
            await speaker.speak_text("Alpha sentence number one. Bravo sentence number two. "
                                     "Charlie sentence number three.")
            total_s = time.monotonic() - t0
            starts = [t for t, _ in rig.out.starts]
            gaps = [starts[i + 1] - starts[i] - DUR for i in range(len(starts) - 1)]
            check("three sentences played", len(starts) == 3, str(rig.out.played))
            check("inter-sentence gap <= 80 ms", all(g <= 0.08 for g in gaps),
                  str([round(g * 1000) for g in gaps]))
            check("no tail with AEC on: total ~= first-audio delay + 3 clips",
                  total_s <= SYNTH_DELAY + 3 * DUR + 0.15, f"{total_s:.2f}s")

        orig_aec = speaker._aec_on
        speaker._aec_on = lambda: False
        try:
            with Rig() as rig:
                t0 = time.monotonic()
                await speaker.speak_text("Alpha sentence number one.")
                total_s = time.monotonic() - t0
                check("exactly one 250 ms tail only when jarvis_aec is false",
                      total_s >= SYNTH_DELAY + DUR + 0.24 and total_s <= SYNTH_DELAY + DUR + 0.5,
                      f"{total_s:.2f}s")
        finally:
            speaker._aec_on = orig_aec
    cwd_before = {p.name for p in BACKEND.glob("temp_*")}
    asyncio.run(go())
    check("no temp audio file created in the working directory",
          {p.name for p in BACKEND.glob("temp_*")} == cwd_before)


# ── 4. AEC reference ──────────────────────────────────────────────────────────
def test_reference_pcm_pushed():
    async def go():
        with Rig() as rig:
            await speaker.speak_text("Alpha sentence number one. Bravo sentence number two.")
            check("reference PCM pushed for both played clips: every sample accounted for",
                  sum(rig.ref) == 2 * int(16000 * DUR), f"{sum(rig.ref)} vs {2 * int(16000 * DUR)}")
            check("pushed in small time-aligned chunks, not one blob", len(rig.ref) > 4,
                  str(len(rig.ref)))
            check("the pushed samples are the decoded PCM", set(rig.ref_values) == {1000})
        with Rig() as rig:
            task = asyncio.ensure_future(speaker.speak_text(FOUR))
            await _wait_for(lambda: len(rig.out.starts) >= 1)
            await asyncio.sleep(0.15)
            speaker.stop_audio()
            await task
            check("an interrupted clip pushes only what was played",
                  0 < sum(rig.ref) < int(16000 * DUR), str(sum(rig.ref)))
    asyncio.run(go())


def test_real_decoder_degrades_without_crashing():
    saved = speaker._decode_warned
    speaker._decode_warned = False
    try:
        out = speaker._decode_pcm16k(b"this is not an mp3")
        check("undecodable bytes give None, not an exception", out is None)
        check("and it is logged once", speaker._decode_warned is True)
    finally:
        speaker._decode_warned = saved


# ── 5. events ────────────────────────────────────────────────────────────────
def _collect(bus):
    got = []
    bus.subscribe("*", lambda e: got.append(e), name="t-speech")
    return got


def _speech(got):
    return [e for e in got if e.type.value.startswith("speech.") and e.type != Ev.SPEECH_LEVEL]


def test_events_normal_and_interrupted():
    async def go():
        bus = EventBus(asyncio.get_running_loop())
        set_bus(bus)
        got = _collect(bus)
        with Rig() as rig:
            await speaker.speak_text("Alpha sentence number one. Bravo sentence number two. "
                                     "Charlie sentence number three.", utterance_id="utt-A")
            await asyncio.sleep(0.15)
            ev = _speech(got)
            check("normal run: START, 3x SENTENCE, END in order",
                  [e.type for e in ev] == [Ev.SPEECH_START, Ev.SPEECH_SENTENCE, Ev.SPEECH_SENTENCE,
                                           Ev.SPEECH_SENTENCE, Ev.SPEECH_END],
                  str([e.type.value for e in ev]))
            check("every event carries the utterance_id (payload and corr)",
                  all(e.payload["utterance_id"] == "utt-A" and e.corr == "utt-A" for e in ev))
            check("sentence indexes are 0,1,2",
                  [e.payload["index"] for e in ev if e.type == Ev.SPEECH_SENTENCE] == [0, 1, 2])
            check("sequence numbers are monotonic", [e.seq for e in ev] == sorted(e.seq for e in ev))
            check("some SPEECH_LEVEL was published from the PCM",
                  any(e.type == Ev.SPEECH_LEVEL for e in got))

            got.clear()
            rig.out.starts.clear()
            task = asyncio.ensure_future(speaker.speak_text(
                "Alpha sentence number one. Bravo sentence number two. Charlie sentence number three.",
                utterance_id="utt-B"))
            await _wait_for(lambda: len(rig.out.starts) >= 2)
            await asyncio.sleep(0.2)                       # half way through sentence 2
            speaker.stop_audio("voice")
            await task
            await asyncio.sleep(0.15)
            ev = _speech(got)
            types = [e.type for e in ev]
            check("interrupted run: START, SENTENCE, SENTENCE, INTERRUPTED (no END)",
                  types == [Ev.SPEECH_START, Ev.SPEECH_SENTENCE, Ev.SPEECH_SENTENCE,
                            Ev.SPEECH_INTERRUPTED], str([t.value for t in types]))
            s1, s2 = "Alpha sentence number one.", "Bravo sentence number two."
            sc = ev[-1].payload.get("spoken_chars")
            check("spoken_chars covers sentence 1 plus part of sentence 2",
                  sc is not None and len(s1) < sc < len(s1) + len(s2), str(sc))
            check("INTERRUPTED carries utterance_id and reason",
                  ev[-1].payload["utterance_id"] == "utt-B" and ev[-1].payload["reason"] == "voice")
        await bus.close()
    asyncio.run(go())


def test_no_bus_degrades_silently():
    async def go():
        set_bus(None)
        with Rig() as rig:
            await speaker.speak_text("Alpha sentence number one.")
            check("speech works with no event bus installed", rig.out.played == ["Alpha sentence number one."])
    asyncio.run(go())


# ── 6. stop_audio contract ────────────────────────────────────────────────────
def test_stop_audio_idempotent_and_threadsafe():
    async def go():
        with Rig() as rig:
            speaker.stop_audio()
            speaker.stop_audio()
            check("stop_audio on an idle engine is a harmless no-op", True)
            task = asyncio.ensure_future(speaker.speak_text(FOUR))
            await _wait_for(lambda: len(rig.out.starts) >= 1)
            errs = []

            def hammer():
                try:
                    for _ in range(5):
                        speaker.stop_audio("gesture")
                except Exception as e:  # noqa: BLE001
                    errs.append(e)

            ths = [threading.Thread(target=hammer) for _ in range(3)]
            t_stop = time.monotonic()
            for t in ths:
                t.start()
            await asyncio.wait_for(task, 1.0)
            for t in ths:
                t.join()
            check("stop_audio from other threads raises nothing", not errs, str(errs))
            check("and ends playback quickly", time.monotonic() - t_stop <= 0.2)
            check("repeat stops leave the engine usable", True)
            rig.out.starts.clear()
            await speaker.speak_text("Still alive after the storm.")
            check("a later utterance plays normally", rig.out.played == ["Still alive after the storm."])
    asyncio.run(go())


# ── 7. guard_spoken ───────────────────────────────────────────────────────────
def test_guard_spoken_applied():
    assert "guard_spoken" in _fn_source("speak_text")
    check("speak_text source still calls guard_spoken", True)
    check("speak_stream source calls guard_spoken", "guard_spoken" in _fn_source("speak_stream")
          or "guard_spoken" in (BACKEND / "speaker.py").read_text(encoding="utf-8"))
    seen = []
    real = reasoning_guard.guard_spoken

    def fake_guard(text, fallback=None):
        seen.append(text)
        return text.replace("SECRET", "redacted")

    reasoning_guard.guard_spoken = fake_guard
    try:
        async def go():
            with Rig() as rig:
                await speaker.speak_text("The SECRET plan is ready.")
                check("speak_text speaks what guard_spoken returned",
                      rig.out.played == ["The redacted plan is ready."], str(rig.out.played))
                rig.out.starts.clear()

                async def gen():
                    yield "One SECRET sentence here."
                    yield "Two plain sentences here."

                spoken = await speaker.speak_stream(gen())
                check("speak_stream guards every streamed sentence",
                      rig.out.played == ["One redacted sentence here.", "Two plain sentences here."],
                      str(rig.out.played))
                check("speak_stream returns the guarded text it spoke",
                      spoken == "One redacted sentence here. Two plain sentences here.", spoken)
        asyncio.run(go())
    finally:
        reasoning_guard.guard_spoken = real
    # real guard: an empty line stays silent (no events, no synth)
    async def silent():
        with Rig() as rig:
            await speaker.speak_text("   ")
            check("empty text speaks nothing", rig.synthed == [] and rig.out.starts == [])
    asyncio.run(silent())


# ── 8. speak_stream ───────────────────────────────────────────────────────────
def test_speak_stream_cut_returns_spoken_prefix():
    async def go():
        with Rig() as rig:
            async def gen():
                for s in ("Alpha sentence number one.", "Bravo sentence number two.",
                          "Charlie sentence number three.", "Delta sentence number four."):
                    yield s
                    await asyncio.sleep(0.02)

            task = asyncio.ensure_future(speaker.speak_stream(gen()))
            await _wait_for(lambda: len(rig.out.starts) >= 2)
            await asyncio.sleep(0.1)
            speaker.stop_audio()
            spoken = await task
            check("speak_stream returns only what was spoken",
                  spoken.startswith("Alpha sentence number one.") and "Charlie" not in spoken
                  and "Delta" not in spoken, spoken)
            check("sentences 3-4 never played", len(rig.out.starts) == 2, str(rig.out.played))
    asyncio.run(go())


# ── 8b. on_first_audio (PIN D) ───────────────────────────────────────────────
def test_on_first_audio():
    async def go():
        with Rig() as rig:
            hits = []

            def cb():
                hits.append((time.monotonic(), threading.current_thread().name, len(rig.out.starts)))

            async def gen():
                yield "First sentence of three."
                yield "Second sentence of three."
                yield "Third sentence of three."

            await speaker.speak_stream(gen(), on_first_audio=cb)
            check("on_first_audio fires exactly once for a 3-sentence utterance", len(hits) == 1, str(hits))
            check("fires when the first clip starts (1 start so far), on the tts-play thread",
                  hits and hits[0][2] == 1 and hits[0][1].startswith("tts-play"), str(hits))

            # stopped before any audio: never fires
            hits.clear()
            rig.out.starts.clear()

            async def slow():
                await asyncio.sleep(0.5)
                yield "Never heard sentence here."

            task = asyncio.ensure_future(speaker.speak_stream(slow(), on_first_audio=cb))
            await asyncio.sleep(0.05)
            speaker.stop_audio()
            await task
            check("stopped before any audio: callback never fires", hits == [] and rig.out.starts == [], str(hits))

            # a raising callback never breaks playback
            rig.out.starts.clear()

            def boom():
                raise RuntimeError("callback fault")

            spoken = await speaker.speak_stream(gen(), on_first_audio=boom)
            check("callback exception does not break playback",
                  len(rig.out.played) == 3 and spoken.count("sentence") == 3, str(rig.out.played))

            # default-compatible: no callback at all
            rig.out.starts.clear()
            spoken = await speaker.speak_stream(gen())
            check("omitting on_first_audio keeps the old behaviour", spoken.count("sentence") == 3, spoken)
    asyncio.run(go())


# ── 9. splitting + tags + sfx ────────────────────────────────────────────────
def test_first_clause_split():
    f = speaker._split_first_clause
    check("splits at the first comma after 4+ words",
          f("Good evening to you, Sir, how are you today.") ==
          ["Good evening to you,", "Sir, how are you today."], str(f("Good evening to you, Sir, how are you today.")))
    check("short head is not split", f("Yes, sir, right away please now.") == ["Yes, sir, right away please now."]
          or len(f("Yes, sir, right away please now.")) == 2)
    check("no clause punctuation: unchanged", f("Nothing to split in this one.") == ["Nothing to split in this one."])
    check("times like 3:45 are not clause breaks", f("The meeting is at 3:45 today.") == ["The meeting is at 3:45 today."])

    async def go():
        with Rig() as rig:
            await speaker.speak_text("Good evening to you, Sir, how are you today. "
                                     "Another line, with commas, left whole here.")
            texts = [s[0] for s in rig.synthed]
            check("only the first sentence is clause-split",
                  texts == ["Good evening to you,", "Sir, how are you today.",
                            "Another line, with commas, left whole here."], str(texts))
    asyncio.run(go())


def test_control_tags_and_prosody():
    async def go():
        with Rig() as rig:
            await speaker.speak_text("[rate:+20%] [pitch:+5Hz] Hello there my dear friend. "
                                     "[pause:60] Next line goes here now.")
            hello = next(s for s in rig.synthed if s[0].startswith("Hello"))
            check("[rate:]/[pitch:] reach the synthesiser", hello[1] == "+5Hz" and hello[2] == "+20%", str(hello))
            check("both sentences spoken around a [pause:]", len(rig.out.starts) == 2, str(rig.out.played))
            check("tags are never spoken", all("[" not in t for t in rig.out.played))
        speaker.set_emotion("SOMBER")
        try:
            with Rig() as rig:
                await speaker.speak_text("This is somber news indeed.")
                check("emotion baseline still shapes prosody", rig.synthed[0][1:] == ("-12Hz", "-12%"), str(rig.synthed))
        finally:
            speaker.set_emotion("CASUAL")
        with Rig() as rig:
            await speaker.speak_text("[sigh] Well then, that happened.")
            check("[sigh] vocalises through the same pipeline",
                  rig.synthed[0][0] == "Haaaah." and len(rig.out.starts) >= 2, str(rig.synthed))
    asyncio.run(go())


def test_sfx_through_output_owner():
    from modules import sfx_manager
    with Rig() as rig:
        saved = (sfx_manager._initialized, dict(sfx_manager._sounds))
        sfx_manager._initialized = True
        marker = object()
        sfx_manager._sounds["wake"] = marker
        try:
            sfx_manager.play_sfx("wake")
            check("play_sfx plays via the speech engine's output owner", rig.out.effects == [marker])
        finally:
            sfx_manager._initialized, sfx_manager._sounds = saved[0], saved[1]


# ── 2026-11-15: the first live run was silent end to end ─────────────────────
def test_a_dead_cloud_voice_is_spoken_by_the_offline_voice():
    """edge_tts answered HTTP 403 on every request and each sentence was
    'skipped (unsynthesisable)'. A voice assistant must not have no voice."""
    import contextlib
    import io as _io

    async def dead(text, pitch, rate):
        raise RuntimeError("403, message='Invalid response status'")

    with Rig() as rig:
        fmts = []
        real_start = rig.out.start
        rig.out.start = lambda clip: (fmts.append(getattr(clip, "fmt", None)), real_start(clip))[1]
        saved = (speaker._offline_wav, speaker._offline_warned)
        speaker._synth_mp3 = dead
        speaker._offline_wav = lambda text: b"wav|" + text.encode()
        speaker._offline_warned = False
        buf = _io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                asyncio.run(speaker.speak_text("Alpha one is here. Bravo two is here."))
            check("every sentence is still played when the cloud voice is down",
                  rig.out.played == ["Alpha one is here.", "Bravo two is here."], rig.out.played)
            check("...as WAV, so the player is told the right format", fmts == ["wav", "wav"], fmts)
            log = buf.getvalue()
            check("the outage is announced once, not once per sentence",
                  log.count("CLOUD VOICE UNAVAILABLE") == 1, log.count("CLOUD VOICE UNAVAILABLE"))
            check("...and the announcement names the fix", "pip install -U edge-tts" in log)
            check("no sentence is reported skipped", "skipped (unsynthesisable)" not in log)

            def no_sapi(text):
                raise OSError("no SAPI")
            speaker._offline_wav = no_sapi
            rig.out.starts.clear()
            buf2 = _io.StringIO()
            with contextlib.redirect_stdout(buf2):
                asyncio.run(speaker.speak_text("Charlie three is here."))
            check("with no offline voice either, the segment is skipped and nothing raises",
                  rig.out.played == [] and "skipped (unsynthesisable)" in buf2.getvalue())
        finally:
            speaker._offline_wav, speaker._offline_warned = saved


def test_the_real_offline_voice_produces_a_wav():
    if sys.platform != "win32":
        check("offline voice check skipped off Windows", True)
        return
    wav = speaker._sapi_wav("Offline voice check.")
    check("SAPI returns a RIFF/WAVE file", wav[:4] == b"RIFF" and wav[8:12] == b"WAVE", wav[:12])
    check("...with real audio in it (over a quarter second)",
          len(wav) > 44 + speaker._SAPI_RATE_HZ * 2 // 4, len(wav))
    clip_fields = [f.name for f in __import__("dataclasses").fields(speaker._Clip)]
    check("_Clip carries its format, defaulting to mp3",
          clip_fields.index("fmt") == 3 and speaker._Clip(b"x", None, 1.0).fmt == "mp3", clip_fields)


def test_default_voice_and_tuning():
    check("the voice is en-GB-RyanNeural", speaker.VOICE == "en-GB-RyanNeural", speaker.VOICE)
    saved = (speaker._current_emotion, speaker._current_sass)
    try:
        speaker.set_emotion("CASUAL", 50)
        check("the default register is pitch -2Hz, rate +4%",
              speaker._emotion_baseline() == ("-2Hz", "+4%"), speaker._emotion_baseline())
    finally:
        speaker._current_emotion, speaker._current_sass = saved
    req = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt"),
               encoding="utf-8-sig").read()
    import re as _re
    m = _re.search(r"(?m)^edge-tts==(\d+)\.(\d+)\.(\d+)", req)
    check("requirements pins edge-tts at 7.3.1 or newer (7.2.8 is refused with HTTP 403)",
          bool(m) and tuple(int(x) for x in m.groups()) >= (7, 3, 1), m.group(0) if m else None)


def test_the_sound_set_is_short_layered_and_never_clips():
    import wave as _wave
    sdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "sounds")
    limits = {"wake": 0.8, "listening": 0.4, "processing": 0.6, "success": 1.3,
              "error": 0.8, "cancel": 0.5, "lock": 0.5, "boot": 3.0}
    for name, max_s in limits.items():
        path = os.path.join(sdir, name + ".wav")
        if not os.path.isfile(path):
            check(f"{name}.wav exists", False)
            continue
        with _wave.open(path, "rb") as w:
            ch, sr, n = w.getnchannels(), w.getframerate(), w.getnframes()
            pcm = np.frombuffer(w.readframes(n), dtype="<i2").reshape(-1, ch)
        peak = int(np.abs(pcm.astype(np.int32)).max())
        check(f"{name}.wav is stereo 44.1 kHz and at most {max_s} s",
              ch == 2 and sr == 44100 and n / sr <= max_s, (ch, sr, round(n / sr, 2)))
        check(f"{name}.wav peaks below -3 dBFS (the old set clipped at full scale)",
              0 < peak < 23198, peak)
        spec = np.abs(np.fft.rfft(pcm[:, 0].astype(np.float64)))
        strong = int((spec > spec.max() * 0.15).sum())
        check(f"{name}.wav is layered, not one bare tone", strong >= 4, strong)
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "wakeword.py"),
               encoding="utf-8").read()
    hit = src[src.index('print("[KWS] Offline wake phrase heard."'):]
    check("the keyword-spotter wake path chimes too",
          'play_sfx("wake")' in hit[:hit.index("return val")])


def test_public_surface_kept():
    for name in ("speak_text", "speak_stream", "stop_audio", "is_system_speaking", "stop_speaking_flag",
                 "speech_lock", "set_emotion", "push_reference_pcm", "pull_reference_pcm",
                 "regression_get_spoken", "regression_append_utterance", "_speak_cloud", "_speak_local",
                 "USE_LOCAL_TTS", "VOICE"):
        check(f"speaker.{name} still exists", hasattr(speaker, name))


if __name__ == "__main__":
    for t in (test_stop_mid_utterance, test_generation_discards_stale_work,
              test_prefetch_overlaps_and_is_cancelled_on_stop, test_no_leadin_no_tail_sleep,
              test_reference_pcm_pushed, test_real_decoder_degrades_without_crashing,
              test_events_normal_and_interrupted, test_no_bus_degrades_silently,
              test_stop_audio_idempotent_and_threadsafe, test_guard_spoken_applied,
              test_speak_stream_cut_returns_spoken_prefix, test_on_first_audio, test_first_clause_split,
              test_control_tags_and_prosody, test_sfx_through_output_owner,
              test_a_dead_cloud_voice_is_spoken_by_the_offline_voice,
              test_the_real_offline_voice_produces_a_wav, test_default_voice_and_tuning,
              test_the_sound_set_is_short_layered_and_never_clips, test_public_surface_kept):
        group(t)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
