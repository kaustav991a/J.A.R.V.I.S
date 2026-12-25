import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_wake_tail_anchor.py - the wake-tail guard starts at his first sound.

WHY THIS EXISTS
---------------
WP-4.8 run 170819 (desk-20261225-170819.log), 2026-12-25. For the first 1.2 s of
a line nothing spoken is a stop, because the words that summoned him are still in
the recogniser. That time ran from SPEECH_START, which the speaker publishes
before it asks the cloud for the audio. The audio took about a second, so the
guard was over when he became audible.

  * :770, :928, :1029 - "hey jarvis" cut him off 6, 9 and 15 characters in.
  * :2045-2054 - nobody was at the desk. A "jarvis" from before his first sound
    paired with a "shut up" from after it, and cut the "stepped away" line.

Now the 1.2 s run from the first sound the speaker reports, and a word heard
before that sound never pairs with a word heard after it. The palm and the HUD
stop are not speech, and work from the first moment.

The last group runs the real speaker engine with a fake device. No microphone, no
speaker, no network, no .env, and no row in logs/.
"""
import asyncio
import contextlib
import io
import os
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-waketail-", ignore_cleanup_errors=True)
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

from modules.barge_in import BargeIn, OwnVoice, WAKE_TAIL_S  # noqa: E402
from modules.contracts import Ev, Source, make_event  # noqa: E402
from modules.event_bus import EventBus, set_bus  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


class Clip:
    """The fields of speaker._Clip the own-voice map reads."""
    duration, pcm = 3.0, None


class Rig:
    """Real bus, BargeIn and own-voice map. The clock and the speaker are fake."""

    def __init__(self):
        self.bus = EventBus(asyncio.get_running_loop())
        self.t = 100.0
        self.stops, self.log = [], io.StringIO()

        def stop_fn(reason):
            self.stops.append(reason)
            self.bus.publish(make_event(Ev.SPEECH_INTERRUPTED, Source.VOICE,
                                        {"utterance_id": "u1", "reason": reason}))
        self.bi = BargeIn(self.bus, stop_fn=stop_fn, clock=lambda: self.t, has_reference=lambda: True,
                          register_preroll=lambda p: None, enabled=True,
                          own_voice=OwnVoice(None))
        self.bi.start()

    async def pub(self, ev, payload):
        with contextlib.redirect_stdout(self.log):
            self.bus.publish(make_event(ev, Source.VOICE, payload))
            for _ in range(4):
                await asyncio.sleep(0.002)

    async def line(self, download, text="The forecast is clear and mild."):
        """One line: SPEECH_START, `download` seconds of nothing, then his first sound."""
        await self.pub(Ev.SPEECH_START, {"utterance_id": "u1", "text": text})
        self.t += download
        await self.pub(Ev.SPEECH_SENTENCE, {"utterance_id": "u1", "text": text, "index": 0})
        self.sound()

    def sound(self):
        self.t0 = self.t
        self.bi.own_voice.clip_started(Clip(), self.t)

    async def hear(self, phrase, at=None):
        """The live spotter reports `phrase`, `at` seconds after the last clip began."""
        if at is not None:
            self.t = self.t0 + at
        await self.pub(Ev.VOICE_WAKE, {"phrase": phrase, "mode": "stop"})

    async def close(self):
        self.bi.stop()
        await self.bus.close()


# ── the guard ────────────────────────────────────────────────────────────────

async def t_a_slow_download_does_not_use_the_guard_up():
    for download in (0.0, 1.1, 1.3, 3.0, 9.0):
        r = Rig()
        await r.line(download)
        for at, phrase in ((0.3, "hey jarvis"), (0.7, "jarvis stop"), (1.15, "jarvis silence")):
            await r.hear(phrase, at)
        check(r.stops == [], f"audio after {download} s: nothing spoken cuts his first 1.2 s ({r.stops})")
        await r.hear("jarvis stop", WAKE_TAIL_S + 0.05)
        check(r.stops == ["voice"],
              f"...and 'jarvis stop' right after it cuts him, once ({r.stops})")
        await r.close()


async def t_words_from_before_the_sound_do_not_pair():
    r = Rig()                                            # run 170819, :2045-2054
    await r.pub(Ev.SPEECH_START, {"utterance_id": "u1"})
    r.t += 1.5
    await r.hear("jarvis")
    r.t += 0.2
    r.sound()
    await r.hear("shut up", 2.2)
    check(r.stops == [], f"'jarvis' before his first sound, 'shut up' 2.4 s later: no stop ({r.stops})")
    await r.hear("jarvis stop", 3.0)
    check(r.stops == ["voice"], f"...and a real 'jarvis stop' after that cuts him ({r.stops})")
    await r.close()

    r = Rig()
    await r.line(1.5)
    await r.hear("jarvis", 1.1)
    await r.hear("stop", 1.3)
    check(r.stops == [], f"a 'jarvis' inside the guard does not pair with a 'stop' after it ({r.stops})")
    await r.close()

    r = Rig()
    await r.line(1.5)
    await r.hear("jarvis", 1.3)
    await r.hear("stop", 2.2)
    check(r.stops == ["voice"], f"'jarvis' ... 'stop', both after the guard, still pair ({r.stops})")
    await r.close()


async def t_palm_and_hud_are_instant():
    for ev, payload, reason in ((Ev.GESTURE_INTENT, {"intent": "stop"}, "gesture"),
                                (Ev.HUD_COMMAND, {"cmd": "stop"}, "hud")):
        r = Rig()
        await r.line(2.0)
        await r.hear("jarvis stop", 0.2)
        r.t = r.t0 + 0.25
        await r.pub(ev, payload)
        check(r.stops == [reason], f"{reason} stop 0.25 s into his first sound cuts him ({r.stops})")
        await r.close()
        r = Rig()
        await r.pub(Ev.SPEECH_START, {"utterance_id": "u1"})
        r.t += 0.1
        await r.pub(ev, payload)
        check(r.stops == [reason], f"{reason} stop before his first sound cancels the line ({r.stops})")
        await r.close()


async def t_before_the_first_sound():
    r = Rig()
    await r.pub(Ev.SPEECH_START, {"utterance_id": "u1"})
    r.t += 0.4
    await r.hear("hey jarvis")
    check(r.stops == [], f"the summons that is still arriving does not cancel the answer ({r.stops})")
    r.t += 4.0
    await r.hear("stop")
    check(r.stops == [], "a bare 'stop' while he is silent is nothing")
    await r.hear("jarvis stop")
    check(r.stops == ["voice"], f"'jarvis stop' while the audio hangs cancels the line ({r.stops})")
    await r.close()


async def t_the_guard_does_not_come_back():
    r = Rig()
    await r.line(1.4)
    for _ in range(12):                                  # the map remembers eight clips
        r.t += 2.0
        r.sound()
    await r.hear("jarvis stop", 0.3)
    check(r.stops == ["voice"], f"a later clip of the same line does not start it again ({r.stops})")
    await r.close()

    r = Rig()
    await r.line(1.4)
    r.bi.own_voice.clip_started(Clip(), r.t0 + 1.0)      # he paused for the network and went on
    await r.hear("jarvis stop", 1.4)
    check(r.stops == ["voice"], f"nor does a pause inside a clip ({r.stops})")
    await r.close()


async def t_the_next_line_of_the_same_answer():
    """A search answer is one utterance per sentence. Nobody summons him between them."""
    async def two(gap, *, wake=False, first=2.0):
        r = Rig()
        await r.line(1.0, "The first sentence.")
        r.t += first
        await r.pub(Ev.SPEECH_END, {"utterance_id": "u1"})
        if wake:
            await r.pub(Ev.VOICE_WAKE, {"phrase": "hey jarvis", "mode": "wake"})
        r.t += gap
        await r.line(1.0, "The second sentence.")
        return r
    r = await two(0.1)
    await r.hear("jarvis stop", 0.3)
    check(r.stops == ["voice"], f"the next sentence of an answer has no guard of its own ({r.stops})")
    await r.close()

    r = await two(0.1)
    r.t = r.t0 - 0.3
    await r.hear("jarvis")
    await r.hear("stop", 0.5)
    check(r.stops == [], f"...but a word from the silence before it still does not pair ({r.stops})")
    await r.close()

    r = await two(0.1, first=0.1)
    await r.hear("jarvis stop", 0.05)
    check(r.stops == ["voice"], f"the guard counts from the first sentence's sound ({r.stops})")
    await r.close()

    for kw, why in (({"gap": 0.1, "wake": True}, "he was called in between"),
                    ({"gap": 3.0}, "there were 3 s of silence in between")):
        r = await two(**kw)
        await r.hear("hey jarvis", 0.4)
        check(r.stops == [], f"a second line has the guard when {why} ({r.stops})")
        await r.close()

    r = Rig()
    await r.line(1.0)
    await r.hear("jarvis stop", 1.5)
    await r.line(0.3)
    await r.hear("jarvis stop", 0.3)
    check(r.stops == ["voice"], f"so has a line that follows a cut-off one ({r.stops})")
    await r.close()


async def t_the_log_says_when():
    r = Rig()
    await r.line(3.0)
    await r.hear("hey jarvis", 0.4)
    log = r.log.getvalue()
    check("inside the wake-phrase tail" in log and "after_sound_ms=400" in log,
          f"an ignored stop is logged with its time after the first sound ({log.strip()[-120:]!r})")
    await r.close()


# ── the real speaker ─────────────────────────────────────────────────────────

class Device:
    """A fake sound device: a clip plays for its duration."""

    def __init__(self):
        self.until, self.started = 0.0, []

    def start(self, clip):
        self.started.append(time.monotonic())
        self.until = time.monotonic() + clip.duration

    def busy(self):
        return time.monotonic() < self.until

    def stop(self):
        self.until = 0.0


async def _spoken(download, script):
    """Speak one line through speaker.py; its audio arrives after `download` seconds.
    `script`: (seconds from the first sound, event, payload). Returns the stop reasons."""
    import speaker
    bus = EventBus(asyncio.get_running_loop())
    set_bus(bus)
    dev, stops = Device(), []

    def stop_fn(reason):
        stops.append((reason, round(time.monotonic() - dev.started[0], 2) if dev.started else None))
        speaker.stop_audio(reason)
    bi = BargeIn(bus, stop_fn=stop_fn, enabled=True, register_preroll=lambda p: None)
    bi.start()

    async def synth(text, pitch, rate, timed=False):
        await asyncio.sleep(download)
        return speaker._Clip(b"x", np.full(16000 * 4, 900, dtype=np.int16), 4.0)
    real = speaker._synth_clip_uncached, speaker._get_output()
    speaker._synth_clip_uncached = synth
    speaker._set_output(dev)
    speaker.set_own_voice(bi.own_voice)
    try:
        t_ask = time.monotonic()
        with contextlib.redirect_stdout(io.StringIO()):
            line = asyncio.ensure_future(speaker.speak_text("I notice you have stepped away."))
            for at, ev, payload in script:
                while at >= 0 and not dev.started and not line.done():
                    await asyncio.sleep(0.005)
                due = (t_ask + download if at < 0 else dev.started[0]) + at
                await asyncio.sleep(max(0.0, due - time.monotonic()))
                bus.publish(make_event(ev, Source.VOICE, payload))
            await asyncio.sleep(0.05)
            cut = line.done()
            speaker.stop_audio("shutdown")
            await line
        return [r for r, _t in stops], cut
    finally:
        speaker.set_own_voice(None)
        speaker._synth_clip_uncached = real[0]
        speaker._set_output(real[1])
        bi.stop()
        set_bus(None)
        await bus.close()


def _said(phrase):
    return Ev.VOICE_WAKE, {"phrase": phrase, "mode": "stop"}


async def t_through_the_real_speaker():
    async def run(*a):
        try:
            return await _spoken(*a)
        except Exception as e:  # noqa: BLE001 -- one broken case must not hide the others
            return f"{type(e).__name__}: {e}", None
    # one after the other: they share speaker.py's state
    got, cut = await run(1.35, [(-0.1, *_said("jarvis")), (0.3, *_said("hey jarvis")),
                                (1.3, *_said("shut up"))])
    check(got == [] and cut is False,
          f"1.35 s of download: neither his summons nor a pair from before the sound cuts him ({got})")
    got, cut = await run(1.35, [(0.2, *_said("hey jarvis")), (1.3, *_said("jarvis stop"))])
    check(got == ["voice"] and cut is True, f"'jarvis stop' 1.3 s into the sound does ({got})")
    got, cut = await run(0.05, [(0.2, Ev.GESTURE_INTENT, {"intent": "stop"})])
    check(got == ["gesture"] and cut is True, f"a palm 0.2 s into the sound does ({got})")


def t_the_old_players_report_their_sound_too():
    """USE_LOCAL_TTS and USE_LEGACY_PIPELINE play through _play_audio."""
    import speaker
    own, busy = OwnVoice(None), [True, False]
    music = types.SimpleNamespace(load=lambda f: None, play=lambda: None, unload=lambda: None,
                                  stop=lambda: None, get_busy=lambda: busy.pop(0) if busy else False)
    real = speaker.pygame
    speaker.pygame = types.SimpleNamespace(
        mixer=types.SimpleNamespace(music=music),
        time=types.SimpleNamespace(Clock=lambda: types.SimpleNamespace(tick=lambda n: None)))
    speaker.set_own_voice(own)
    try:
        t = time.monotonic()
        speaker.stop_speaking_flag.clear()
        speaker._play_audio(os.path.join(_TMP.name, "none.wav"))
        at = getattr(own, "sound_t", None)
        check(at is not None and 0 <= at - t < 0.5, f"the file player reports when its sound starts ({at})")
    finally:
        speaker.pygame = real
        speaker.set_own_voice(None)


if __name__ == "__main__":
    for fn in [v for k, v in list(globals().items()) if k.startswith("t_") and callable(v)]:
        try:
            r = fn()
            if asyncio.iscoroutine(r):
                asyncio.run(r)
        except Exception:  # noqa: BLE001
            _checks += 1
            _fails.append(fn.__name__)
            print(f"FAIL  {fn.__name__} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
