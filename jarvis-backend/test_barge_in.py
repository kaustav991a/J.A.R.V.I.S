import modules.utf8_stdout  # noqa: F401  -- must be first
import asyncio
import os
import re
import sys
import threading
import traceback
import queue as _queue

os.environ["JARVIS_LOG_JSONL"] = "false"

import numpy as np  # noqa: E402

from modules.config import BACKEND_DIR  # noqa: E402
from modules.contracts import Ev, Source, VoiceState, make_event  # noqa: E402
from modules.event_bus import EventBus  # noqa: E402
from modules.barge_in import BargeIn  # noqa: E402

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
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(fn())
        else:
            fn()
    except Exception:  # noqa: BLE001
        total += 1
        print(f"  FAIL {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FakeSpotter:
    def __init__(self):
        self.modes = []

    def set_mode(self, m):
        self.modes.append(m)


class Rig:
    """Real bus; a fake 'speaker' whose stop publishes ONE SPEECH_INTERRUPTED per utterance
    (what speaker._end_utterance does) -- so any extra publish by BargeIn shows up as count 2."""

    def __init__(self, has_ref=True):
        self.bus = EventBus(asyncio.get_running_loop())
        self.clock = Clock()
        self.spotter = FakeSpotter()
        self.flag = threading.Event()
        self.stops = []
        self.states = []
        self.interrupted = []
        self.utt_live = False
        self.registered = []
        self.hub = None
        self.bus.subscribe(Ev.SPEECH_INTERRUPTED, lambda e: self.interrupted.append(e), name="rig.int")

        def stop_fn(reason):
            self.stops.append(reason)
            if self.utt_live:
                self.utt_live = False
                self.bus.publish(make_event(Ev.SPEECH_INTERRUPTED, Source.VOICE,
                                            {"utterance_id": "u1", "reason": reason}))

        async def set_state(state, *, reason=""):
            self.states.append(state)

        self.bi = BargeIn(self.bus, stop_fn=stop_fn, spotter=self.spotter, interrupt_flag=self.flag,
                          set_state=set_state, clock=self.clock, has_reference=lambda: has_ref,
                          register_preroll=self.registered.append, enabled=True)
        self.bi.start()

    async def drain(self):
        for _ in range(4):
            await asyncio.sleep(0.01)

    async def pub(self, ev, payload):
        self.bus.publish(make_event(ev, Source.VOICE, payload))
        await self.drain()

    async def speak(self, *sentences, tail=2.0):
        self.utt_live = True
        await self.pub(Ev.SPEECH_START, {"utterance_id": "u1"})
        self.clock.t += tail            # scenarios interrupt him mid-speech, not in the wake tail
        for i, s in enumerate(sentences):
            await self.pub(Ev.SPEECH_SENTENCE, {"utterance_id": "u1", "text": s, "index": i})

    async def close(self):
        self.bi.stop()
        await self.bus.close()


async def test_sources():
    for name, ev, payload, reason in (
            ("voice", Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"}, "voice"),
            ("gesture", Ev.GESTURE_INTENT, {"intent": "stop"}, "gesture"),
            ("hud", Ev.HUD_COMMAND, {"cmd": "stop"}, "hud")):
        r = Rig()
        await r.speak("The weather is mild today.")
        await r.pub(ev, payload)
        check(f"{name}: stop_audio called once with reason {reason}", r.stops == [reason], str(r.stops))
        check(f"{name}: exactly one SPEECH_INTERRUPTED", len(r.interrupted) == 1, str(len(r.interrupted)))
        check(f"{name}: interrupt_flag set", r.flag.is_set())
        check(f"{name}: state INTERRUPTED then LISTENING",
              r.states == [VoiceState.INTERRUPTED, VoiceState.LISTENING], str(r.states))
        check(f"{name}: spotter back to wake grammar", r.spotter.modes[-1] == "wake", str(r.spotter.modes))
        # two rapid triggers on the same utterance still one interrupt
        await r.pub(ev, payload)
        await r.pub(Ev.HUD_COMMAND, {"cmd": "stop"})
        check(f"{name}: repeat triggers on the same utterance stay at one",
              len(r.interrupted) == 1 and len(r.stops) == 1, f"{len(r.interrupted)} {r.stops}")
        await r.close()

    r = Rig()
    await r.speak("One.")
    r.bus.publish(make_event(Ev.HUD_COMMAND, Source.VOICE, {"cmd": "stop"}))
    r.bus.publish(make_event(Ev.GESTURE_INTENT, Source.VOICE, {"intent": "stop"}))
    r.bus.publish(make_event(Ev.VOICE_WAKE, Source.VOICE, {"phrase": "jarvis stop", "mode": "stop"}))
    await r.drain()
    check("three simultaneous sources on one utterance: one interrupt", len(r.interrupted) == 1,
          str(len(r.interrupted)))
    await r.pub(Ev.HUD_COMMAND, {"cmd": "pause"})
    await r.pub(Ev.VOICE_WAKE, {"phrase": "wake up", "mode": "wake"})
    check("non-stop payloads ignored", len(r.stops) == 1)
    # a fresh utterance can be interrupted again
    await r.speak("Second.")
    await r.pub(Ev.HUD_COMMAND, {"cmd": "stop"})
    check("next utterance interruptible again", len(r.stops) == 2 and len(r.interrupted) == 2)
    src = open(os.path.join(str(BACKEND_DIR), "modules", "barge_in.py"), encoding="utf-8").read()
    check("barge_in never publishes SPEECH_INTERRUPTED itself",
          not re.search(r"make_event\(\s*Ev\.SPEECH_INTERRUPTED|\.publish(?:_threadsafe)?\([^)]*SPEECH_INTERRUPTED", src))
    await r.close()


async def test_noop_without_speech():
    r = Rig()
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    await r.pub(Ev.GESTURE_INTENT, {"intent": "stop"})
    await r.pub(Ev.HUD_COMMAND, {"cmd": "stop"})
    check("no speech: no stop, no event, no state change, no flag",
          r.stops == [] and r.interrupted == [] and r.states == [] and not r.flag.is_set()
          and r.registered == [])
    await r.speak("Hello.")
    await r.pub(Ev.SPEECH_END, {"utterance_id": "u1"})
    await r.pub(Ev.HUD_COMMAND, {"cmd": "stop"})
    check("after SPEECH_END a trigger is a no-op", r.stops == [] and r.interrupted == [])
    await r.close()


async def test_self_echo():
    r = Rig(has_ref=True)
    await r.speak("You can say stop whenever you like.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    check("sentence containing 'stop' does not interrupt itself", r.stops == [] and r.interrupted == [])
    r.clock.t += 1.0                                      # still inside the playback window
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    check("still ignored mid-sentence", r.stops == [])
    await r.pub(Ev.SPEECH_SENTENCE, {"utterance_id": "u1", "text": "Anything else?", "index": 1})
    r.clock.t += 1.0                                      # within +1.5 s of the old window's end
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    check("still ignored within 1.5 s after that sentence", r.stops == [])
    r.clock.t += 2.0                                      # beyond the window
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    check("a bare 'stop' after the window still does not interrupt (D4)",
          r.stops == [] and r.interrupted == [])
    await r.close()

    r = Rig(has_ref=True)
    await r.speak("You can say jarvis stop whenever you like.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    check("a sentence containing 'jarvis stop' does not interrupt itself", r.stops == [])
    await r.pub(Ev.SPEECH_SENTENCE, {"utterance_id": "u1", "text": "Anything else?", "index": 1})
    r.clock.t += 3.0                                      # beyond the echo window
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    check("a real 'jarvis stop' after the window interrupts",
          r.stops == ["voice"] and len(r.interrupted) == 1)
    await r.close()

    r = Rig(has_ref=True)
    await r.speak("You can say stop whenever you like.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    check("'jarvis stop' is not in his sentence so it interrupts", r.stops == ["voice"])
    await r.close()

    r = Rig(has_ref=True)
    await r.speak("Think of it as a hard stop.")
    await r.pub(Ev.HUD_COMMAND, {"cmd": "stop"})
    check("HUD stop bypasses the echo guard", r.stops == ["hud"])
    await r.close()


async def test_reference_rule():
    r = Rig(has_ref=False)
    await r.speak("The forecast is clear.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    await r.pub(Ev.VOICE_WAKE, {"phrase": "quiet", "mode": "stop"})
    check("no AEC reference: single-word stop rejected", r.stops == [] and r.interrupted == [])
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    check("no AEC reference: 'jarvis stop' accepted", r.stops == ["voice"] and len(r.interrupted) == 1)
    await r.close()

    # 2026-11-15, the desk: Bluetooth speaker into an open headset mic, AEC flag on.
    # "stop" fired 9.6 s into a briefing and "enough" inside "Yes, sir?" - his own voice.
    r = Rig(has_ref=True)
    await r.speak("The forecast is clear.")
    for bare in ("stop", "enough", "cancel", "quiet", "silence"):
        await r.pub(Ev.VOICE_WAKE, {"phrase": bare, "mode": "stop"})
    check("with an AEC reference a bare stop word is STILL rejected while he speaks",
          r.stops == [] and r.interrupted == [], str(r.stops))
    check("...and each one is counted as ignored", r.bi.ignored == 5, str(r.bi.ignored))
    await r.close()

    for phrase in ("jarvis stop", "jarvis cancel", "jarvis enough", "jarvis quiet"):
        r = Rig(has_ref=True)
        await r.speak("The forecast is clear.")
        r.clock.t += 2.0                      # well into the utterance
        await r.pub(Ev.VOICE_WAKE, {"phrase": phrase, "mode": "stop"})
        check(f"'{phrase}' interrupts him", r.stops == ["voice"] and len(r.interrupted) == 1,
              str(r.stops))
        await r.close()

    # Desk 2026-11-15: the wake phrase that summoned him cut off his "Yes, sir?"
    # after 3 characters, because its tail was still in the recogniser.
    r = Rig(has_ref=True)
    await r.speak("Yes, sir?", tail=0.0)
    r.clock.t += 0.3
    await r.pub(Ev.VOICE_WAKE, {"phrase": "hey jarvis", "mode": "stop"})
    check("'hey jarvis' in the first moment of an utterance is the wake tail, not a stop",
          r.stops == [], str(r.stops))
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    check("...nor is 'jarvis stop' there: the name is the summons, the stop is bleed",
          r.stops == [], str(r.stops))
    r.clock.t += 1.5
    await r.pub(Ev.VOICE_WAKE, {"phrase": "enough", "mode": "stop"})
    check("...and nothing heard in the tail is kept for pairing", r.stops == [], str(r.stops))
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    check("...but once the tail has passed, 'jarvis stop' is honoured", r.stops == ["voice"], str(r.stops))
    await r.close()

    r = Rig(has_ref=True)
    await r.speak("The forecast is clear.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis", "mode": "stop"})
    check("'jarvis' on its own is not a stop", r.stops == [])
    await r.pub(Ev.GESTURE_INTENT, {"intent": "stop"})
    check("the open-palm gesture is still instant", r.stops == ["gesture"])
    await r.close()

    r = Rig(has_ref=False)
    await r.speak("The forecast is clear.")
    await r.pub(Ev.HUD_COMMAND, {"cmd": "stop"})
    check("the HUD stop is still instant", r.stops == ["hud"])
    await r.close()

    from modules.config import Settings
    stop_grammar = [p.strip() for p in Settings.model_fields["jarvis_kws_stop"].default.split(",")]
    check("the stop grammar carries every addressed phrase",
          all(p in stop_grammar for p in ("jarvis stop", "jarvis cancel", "jarvis enough",
                                          "jarvis quiet", "hey jarvis")), str(stop_grammar))
    check("...and keeps the bare words as somewhere for a near-miss to land",
          all(p in stop_grammar for p in ("stop", "enough", "cancel", "quiet")))


async def test_calling_him_is_not_a_stop():
    """D9. WP-4.8 run 222558: "hey jarvis" out of his own voice cut him off 1.4 s and
    1.7 s after his first sound (:644, :1292). His sentence had neither word, and the
    own-voice map had not heard them either. Only a stop word stops him."""
    for at in (0.0, 0.5, 3.0, 20.0):                     # after the 2 s that speak() lets pass
        r = Rig(has_ref=True)
        await r.speak("The Aurora Borealis is a natural light display.")
        r.clock.t += at
        for _ in range(3):
            await r.pub(Ev.VOICE_WAKE, {"phrase": "hey jarvis", "mode": "stop"})
        check(f"'hey jarvis' {2 + at:.1f} s into a line leaves him speaking",
              r.stops == [] and r.interrupted == [] and r.states == [] and not r.flag.is_set()
              and r.registered == [], f"{r.stops} {r.states}")
        check("...the stop grammar stays on and each one is counted",
              r.spotter.modes == ["stop"] and r.bi.ignored == 3, f"{r.spotter.modes} {r.bi.ignored}")
        await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
        check("...and 'jarvis stop' right after it cuts him, once",
              r.stops == ["voice"] and len(r.interrupted) == 1, str(r.stops))
        await r.close()

    for ev, payload, reason in ((Ev.GESTURE_INTENT, {"intent": "stop"}, "gesture"),
                                (Ev.HUD_COMMAND, {"cmd": "stop"}, "hud")):
        r = Rig(has_ref=True)
        await r.speak("The Aurora Borealis is a natural light display.", tail=0.0)
        await r.pub(Ev.VOICE_WAKE, {"phrase": "hey jarvis", "mode": "stop"})
        await r.pub(ev, payload)
        check(f"the {reason} stop still works at once, from the first moment",
              r.stops == [reason] and len(r.interrupted) == 1, str(r.stops))
        await r.close()

    # "Hey Jarvis" ... "stop": two results, the way he may well say it.
    r = Rig(has_ref=True)
    await r.speak("The forecast is clear.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "hey jarvis", "mode": "stop"})
    check("'hey jarvis' on its own waits for the stop word", r.stops == [], str(r.stops))
    r.clock.t += 1.0
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    check("...and 'stop' a second later completes it", r.stops == ["voice"], str(r.stops))
    await r.close()


async def test_token_cooccurrence():
    """D5. Desk 2026-11-15 03:16: 167 bare stop-word hits against 3 clean
    'jarvis stop'. A speaker syllable landed between his 'jarvis' and his 'stop',
    so the contiguous phrase never formed. Name + stop word, within two words of
    each other, either order, is a stop."""
    from modules.barge_in import addressed_stop

    for said, want in (
            ("jarvis stop", "jarvis stop"),
            ("jarvis enough stop", "jarvis enough"),           # nearest stop word wins
            ("jarvis [unk] stop", "jarvis stop"),              # one bleed word
            ("jarvis [unk] [unk] stop", "jarvis stop"),        # two bleed words
            ("hey stop", "jarvis stop"),
            ("hey [unk] cancel", "jarvis cancel"),
            ("stop stop jarvis", "jarvis stop"),               # what cloud STT heard at 03:33
            ("jarvis shut up", "jarvis shut"),
            ("quiet jarvis", "jarvis quiet"),
            ("silence [unk] [unk] [unk] jarvis [unk] stop", "jarvis stop")):
        check(f"co-occurrence: {said!r} -> {want!r}", addressed_stop(said.split()) == want,
              str(addressed_stop(said.split())))
    for said in ("stop", "enough", "jarvis", "hey jarvis", "hey", "",
                 "jarvis [unk] [unk] [unk] stop",               # three bleed words: too far
                 "jarvis a b c d e f g h stop"):                # outside the rolling tail
        check(f"co-occurrence: {said!r} is not a stop", addressed_stop(said.split()) is None,
              str(addressed_stop(said.split())))

    for phrase in ("jarvis enough stop", "hey stop", "stop stop jarvis", "jarvis [unk] [unk] cancel"):
        r = Rig(has_ref=True)
        await r.speak("The forecast is clear.")
        await r.pub(Ev.VOICE_WAKE, {"phrase": phrase, "mode": "stop"})
        check(f"'{phrase}' interrupts him (bleed between the words)",
              r.stops == ["voice"] and len(r.interrupted) == 1, str(r.stops))
        await r.close()

    # Split across two recogniser results inside the rolling window.
    r = Rig(has_ref=True)
    await r.speak("The forecast is clear.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis", "mode": "stop"})
    check("'jarvis' alone still stops nothing", r.stops == [])
    r.clock.t += 1.0
    await r.pub(Ev.VOICE_WAKE, {"phrase": "enough", "mode": "stop"})
    check("'jarvis' ... then 'enough' 1 s later does not (D10, run 011449)", r.stops == [], str(r.stops))
    r.clock.t += 0.5
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    check("'jarvis' ... then 'stop' 1.5 s later interrupts", r.stops == ["voice"], str(r.stops))
    await r.close()

    r = Rig(has_ref=True)
    await r.speak("The forecast is clear.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    r.clock.t += 0.8
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis", "mode": "stop"})
    check("a stop word ... THEN 'jarvis' is not a stop across results: that order is bleed "
          "(live: 'silence' + 'jarvis' cut off the lock's exit instructions)", r.stops == [], str(r.stops))
    await r.close()

    r = Rig(has_ref=True)
    await r.speak("The forecast is clear.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis", "mode": "stop"})
    r.clock.t += 6.0
    await r.pub(Ev.VOICE_WAKE, {"phrase": "stop", "mode": "stop"})
    check("a 'jarvis' from 6 s ago does not pair with a stop word now", r.stops == [], str(r.stops))
    for bare in ("enough", "silence", "stop", "quiet", "enough"):
        r.clock.t += 0.4
        await r.pub(Ev.VOICE_WAKE, {"phrase": bare, "mode": "stop"})
    check("a run of bare stop words (speaker bleed) never pairs with itself", r.stops == [], str(r.stops))
    await r.close()

    # D3 on tokens: his own sentence holding both words is his own echo.
    r = Rig(has_ref=True)
    await r.speak("Say jarvis and then stop if you want me quiet.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis enough stop", "mode": "stop"})
    check("a pairing his own sentence contains does not interrupt him", r.stops == [], str(r.stops))
    await r.close()


async def test_grammar_swap():
    r = Rig()
    check("idle: no mode change yet", r.spotter.modes == [])
    await r.speak("Hello there.")
    check("SPEECH_START -> stop grammar", r.spotter.modes == ["stop"], str(r.spotter.modes))
    await r.pub(Ev.SPEECH_END, {"utterance_id": "u1"})
    check("SPEECH_END -> wake grammar", r.spotter.modes == ["stop", "wake"], str(r.spotter.modes))
    await r.speak("Again.")
    await r.pub(Ev.SPEECH_INTERRUPTED, {"utterance_id": "u1", "reason": "preempt"})
    check("SPEECH_INTERRUPTED (any cause) -> wake grammar",
          r.spotter.modes == ["stop", "wake", "stop", "wake"], str(r.spotter.modes))
    await r.close()

    bus = EventBus(asyncio.get_running_loop())
    off = BargeIn(bus, stop_fn=lambda reason: None, enabled=False)
    check("jarvis_barge_in off: controller subscribes nothing", off.start() is False
          and bus.stats()["subscribers"] == 0)
    await bus.close()


def _fake_hub(seconds_of_silence):
    class Hub:
        state = "running"

        def __init__(self):
            self.q = _queue.Queue()
            for _ in range(int(seconds_of_silence / 0.02)):
                self.q.put(np.zeros(320, dtype=np.int16))
            self.recent_asked = []

        def noise_floor(self):
            return 0.001

        def tap(self, name):
            return self.q

        def untap(self, name):
            pass

        def recent(self, secs):
            self.recent_asked.append(secs)
            n = int(secs * 16000)
            return np.full(n, 6000, dtype=np.int16) if secs > 0.5 else np.zeros(n, dtype=np.int16)
    return Hub()


async def test_preroll():
    import recorder
    r = Rig()
    r.bi._register_preroll = recorder.set_preroll_provider
    hub = _fake_hub(2.6)
    r.bi._hub = hub
    await r.speak("A long answer.")
    await r.pub(Ev.VOICE_WAKE, {"phrase": "jarvis stop", "mode": "stop"})
    r.clock.t += 1.5                                      # "open the terminal" spoken, then listen starts
    kw = dict(pause_s=2.5, phrase_limit_s=30.0, start_timeout_s=0.2, provisional_s=1.0)
    audio, reason = await asyncio.to_thread(recorder.capture_utterance, hub, **kw)
    check("pre-roll: command spoken after the trigger is captured",
          audio is not None and reason == "ok" and len(audio.frame_data) >= int(1.5 * 16000) * 2,
          f"{reason} {None if audio is None else len(audio.frame_data)}")
    check("pre-roll covers the time since the trigger", any(abs(s - 1.55) < 0.01 for s in hub.recent_asked),
          str(hub.recent_asked))
    hub2 = _fake_hub(0.6)
    audio2, reason2 = await asyncio.to_thread(recorder.capture_utterance, hub2, **kw)
    check("pre-roll is one-shot (next capture hears only live audio)", audio2 is None and reason2 == "timeout",
          f"{reason2}")
    recorder.set_preroll_provider(None)
    await r.close()


class _Settings:
    def __init__(self, on):
        self.jarvis_barge_in = on


def test_deafen_guards():
    import modules.config as cfg
    import recorder
    import speaker
    import wakeword

    here = str(BACKEND_DIR)
    ww = open(os.path.join(here, "wakeword.py"), encoding="utf-8").read()
    rc = open(os.path.join(here, "recorder.py"), encoding="utf-8").read()
    pin = "is_system_speaking and not get_settings().jarvis_barge_in"
    # Only the HUB paths are flag-gated. The legacy raw-microphone loops have no
    # AEC and no stop grammar, so they deafen whatever the flag says.
    check("wakeword.py: the hub wake loop's deafen guard is flag-gated", ww.count(pin) == 1, str(ww.count(pin)))
    check("recorder.py: the hub capture's deafen guard is flag-gated", rc.count(pin) == 1, str(rc.count(pin)))
    legacy = rc.split("def _listen_legacy", 1)[-1][:600]
    check("recorder.py: legacy microphone deafens regardless of the flag",
          "if speaker.is_system_speaking:" in legacy and "jarvis_barge_in" not in legacy.split("recognizer")[0].replace("`jarvis_barge_in`", ""))

    real_gs, real_time, real_speaking = cfg.get_settings, recorder.time, speaker.is_system_speaking
    real_hub, real_listen = recorder._get_hub, recorder._listen_hub

    class SleepStub:
        sleeps = 0

        @staticmethod
        def sleep(s):
            SleepStub.sleeps += 1
            speaker.is_system_speaking = False

    try:
        recorder._get_hub = lambda: object()
        recorder._listen_hub = lambda hub, cb=None: "HEARD"
        recorder.time = SleepStub
        for on in (True, False):
            cfg.get_settings = lambda on=on: _Settings(on)
            SleepStub.sleeps = 0
            speaker.is_system_speaking = True
            out = recorder.listen_to_mic()
            if on:
                check("barge-in on: listen_to_mic does not deafen while speaking",
                      out == "HEARD" and SleepStub.sleeps == 0, f"{out} {SleepStub.sleeps}")
            else:
                check("barge-in off: listen_to_mic deafen loop still waits",
                      out == "HEARD" and SleepStub.sleeps >= 1, f"{out} {SleepStub.sleeps}")
    finally:
        cfg.get_settings, recorder.time, speaker.is_system_speaking = real_gs, real_time, real_speaking
        recorder._get_hub, recorder._listen_hub = real_hub, real_listen

    from modules import wake_kws

    class Spot:
        def add_listener(self, fn):
            return lambda: None

    real_spot = wake_kws.get_spotter
    try:
        wake_kws.get_spotter = lambda: Spot()
        for on in (True, False):
            cfg.get_settings = lambda on=on: _Settings(on)
            speaker.is_system_speaking = True
            wakeword.listen_request.clear()
            wakeword.listen_request.request("hud")
            calls = {"n": 0}

            def abort():
                calls["n"] += 1
                return calls["n"] > 3

            res = wakeword._kws_wait(lambda p: True, abort)
            wakeword.listen_request.clear()
            if on:
                check("barge-in on: wake loop reaches a click while speaking", res == ("click", "hud"), str(res))
            else:
                check("barge-in off: wake loop deafened while speaking", res == ("abort", None), str(res))
    finally:
        wake_kws.get_spotter = real_spot
        cfg.get_settings, speaker.is_system_speaking = real_gs, real_speaking


if __name__ == "__main__":
    for g in (test_sources, test_noop_without_speech, test_self_echo, test_reference_rule,
              test_calling_him_is_not_a_stop, test_token_cooccurrence, test_grammar_swap, test_preroll, test_deafen_guards):
        group(g)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
