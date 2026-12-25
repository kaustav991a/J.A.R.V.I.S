import modules.utf8_stdout  # noqa: F401  -- must be first
import json
import os
import queue
import sys
import threading
import time
import traceback

os.environ["JARVIS_LOG_JSONL"] = "false"

import numpy as np  # noqa: E402

from modules.config import get_settings  # noqa: E402

get_settings.cache_clear()

from modules import wake_kws  # noqa: E402
from modules.wake_kws import KeywordSpotter  # noqa: E402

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
        fn()
    except Exception:  # noqa: BLE001
        total += 1
        print(f"  FAIL {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)


LOUD = np.ones(320, dtype=np.int16) * 3000
QUIET = np.zeros(320, dtype=np.int16)


class FakeRec:
    """Scripted results: ('p', text) partials or ('f', text) finals."""

    def __init__(self, grammar, script):
        self.grammar = grammar
        self.script = list(script)
        self.cur = ("p", "")
        self.resets = 0

    def AcceptWaveform(self, data):
        self.cur = self.script.pop(0) if self.script else ("p", "")
        return self.cur[0] == "f"

    def Result(self):
        return json.dumps({"text": self.cur[1]})

    def PartialResult(self):
        return json.dumps({"partial": self.cur[1]})

    def Reset(self):
        self.resets += 1


class FakeHub:
    def __init__(self, floor=0.001):
        self.q = queue.Queue(maxsize=500)
        self.taps = []
        self.untapped = []
        self.floor = floor

    def tap(self, name, maxframes=500):
        self.taps.append(name)
        return self.q

    def untap(self, name):
        self.untapped.append(name)

    def noise_floor(self):
        return self.floor


def make(scripts, **kw):
    recs = {}

    def factory(grammar):
        mode = "stop" if "quiet" in json.loads(grammar) else "wake"
        recs[mode] = FakeRec(grammar, scripts.get(mode, []))
        return recs[mode]
    events = []
    hub = kw.pop("hub", FakeHub())
    sp = KeywordSpotter(hub, recognizer_factory=factory, publish=events.append, **kw)
    return sp, hub, recs, events


def test_wake_on_stable_partial():
    sp, hub, recs, events = make({"wake": [("p", "hey"), ("p", "hey jarvis"), ("p", "hey jarvis"),
                                           ("p", "hey jarvis")]})
    got = []
    sp.add_listener(lambda p, m, ms: got.append((p, m, ms)))
    sp.process([LOUD])
    sp.process([LOUD])
    check("unstable partial does not fire", not got)
    sp.process([LOUD, LOUD])
    check("stable partial fires within one batch, once", len(got) == 1 and got[0][0] == "hey jarvis", str(got))
    check("latency < 300 ms", bool(got) and got[0][2] < 300, str(got))
    check("grammar has phrases + [unk]", "[unk]" in recs["wake"].grammar and "hey jarvis" in recs["wake"].grammar)
    check("bus event is USER VOICE_WAKE with payload",
          len(events) == 1 and events[0].type.value == "voice.wake"
          and events[0].priority.name == "USER" and events[0].payload["phrase"] == "hey jarvis"
          and events[0].payload["mode"] == "wake" and events[0].payload["kind"] == "wake")


def test_final_fires_at_once():
    sp, *_ = make({"wake": [("f", "hello jarvis")]})
    got = []
    sp.add_listener(lambda p, m, ms: got.append(p))
    sp.process([LOUD])
    check("final result fires immediately", got == ["hello jarvis"], str(got))


def test_unk_and_noise_ignored():
    sp, *_ = make({"wake": [("p", "[unk]"), ("p", "[unk]"), ("f", "[unk]"), ("p", "hello there"),
                            ("p", "hello there"), ("f", "")]})
    got = []
    sp.add_listener(lambda p, m, ms: got.append(p))
    sp.process([LOUD] * 6)
    check("[unk] / non-keywords never fire", not got, str(got))
    sp2, *_ = make({"wake": [("f", "jarvis")]})
    g2 = []
    sp2.add_listener(lambda p, m, ms: g2.append(p))
    sp2.process([QUIET])
    check("silent frame under the 6 dB gate does not fire", not g2)


def test_debounce():
    now = [100.0]
    sp, *_ = make({"wake": [("f", "jarvis")] * 4}, clock=lambda: now[0])
    got = []
    sp.add_listener(lambda p, m, ms: got.append(now[0]))
    sp.process([LOUD])
    now[0] += 0.5
    sp.process([LOUD])
    check("repeat inside refractory suppressed", len(got) == 1)
    now[0] += 1.6
    sp.process([LOUD])
    check("fires again after refractory", len(got) == 2)


def test_stop_mode_grammar():
    sp, hub, recs, ev = make({"wake": [("f", "quiet")], "stop": [("f", "quiet")]}, refractory_s=0.0)
    got = []
    sp.add_listener(lambda p, m, ms: got.append((p, m)))
    sp.process([LOUD])
    check("'quiet' inert while in wake mode", not got)
    sp.set_mode("stop")
    sp.process([LOUD])
    check("'quiet' fires in stop mode", got == [("quiet", "stop")], str(got))
    check("stop event carries kind=stop", ev[-1].payload["kind"] == "stop" and ev[-1].payload["mode"] == "stop")
    check("grammars differ", "quiet" in recs["stop"].grammar and "quiet" not in recs["wake"].grammar)
    sp.set_mode("wake")
    check("mode switches back", sp.mode == "wake")
    try:
        sp.set_mode("bogus")
        check("bad mode rejected", False)
    except ValueError:
        check("bad mode rejected", True)


def test_stop_mode_cooccurrence():
    """barge_in D5: in stop mode a name word and a stop word co-occurring in the
    rolling utterance are reported as 'jarvis <stop>', and a bare stop word no
    longer resets the recogniser (that reset is what threw his 'jarvis' away)."""
    stop = ["jarvis stop", "jarvis enough", "hey jarvis", "jarvis", "stop", "quiet", "enough"]
    script = [("p", "enough"), ("p", "enough"),                      # speaker bleed, stable
              ("p", "enough jarvis"), ("p", "enough jarvis"),        # he starts: "jarvis"
              ("p", "enough jarvis enough stop"), ("p", "enough jarvis enough stop")]
    sp, hub, recs, ev = make({"stop": script}, stop_phrases=stop, refractory_s=1.5)
    got = []
    sp.add_listener(lambda p, m, ms: got.append(p))
    sp.set_mode("stop")
    sp.process([LOUD] * 2)
    check("the bare word is still reported", got == ["enough"], str(got))
    check("...but the recogniser is NOT reset for it", recs["stop"].resets == 0, str(recs["stop"].resets))
    sp.process([LOUD] * 4)
    check("'jarvis <bleed> stop' in the rolling partial fires an addressed stop, inside "
          "the bare word's refractory window", got[-1] in ("jarvis enough", "jarvis stop"), str(got))
    check("the addressed hit resets the recogniser", recs["stop"].resets == 1, str(recs["stop"].resets))

    sp, hub, recs, ev = make({"stop": [("p", "enough")] * 6}, stop_phrases=stop, refractory_s=0.0)
    got = []
    sp.add_listener(lambda p, m, ms: got.append(p))
    sp.set_mode("stop")
    sp.process([LOUD] * 6)
    check("an unchanged bare partial is reported once, not once per frame", got == ["enough"], str(got))

    # barge_in D9: "hey jarvis" stops nothing while he speaks, so it must not reset the
    # recogniser either. "Hey Jarvis, stop" has to arrive whole, inside the refractory time.
    sp, hub, recs, ev = make({"stop": [("p", "hey jarvis")] * 2 + [("p", "hey jarvis stop")] * 2},
                             stop_phrases=stop, refractory_s=1.5)
    got = []
    sp.add_listener(lambda p, m, ms: got.append(p))
    sp.set_mode("stop")
    sp.process([LOUD] * 2)
    check("stop mode: 'hey jarvis' is reported without a reset",
          got == ["hey jarvis"] and recs["stop"].resets == 0, f"{got} {recs['stop'].resets}")
    sp.process([LOUD] * 2)
    check("...so 'hey jarvis stop' becomes an addressed stop", got[1:] == ["jarvis stop"], str(got))

    sp, hub, recs, ev = make({"wake": [("f", "hey stop")]}, refractory_s=0.0)
    got = []
    sp.add_listener(lambda p, m, ms: got.append(p))
    sp.process([LOUD])
    check("co-occurrence is a stop-mode rule only", got == [], str(got))


def test_admin_phrase_not_in_grammar():
    sp, *_ = make({}, wake_phrases=["wake up", "admin override", "jarvis"])
    check("admin override filtered out of grammar", "admin override" not in sp.phrases("wake"))


def test_thread_and_untap():
    sp, hub, recs, events = make({"wake": [("p", "jarvis")] * 3})
    got = threading.Event()
    sp.add_listener(lambda p, m, ms: got.set())
    check("start ok", sp.start())
    for _ in range(3):
        hub.q.put(LOUD)
    check("thread delivers hit", got.wait(3.0))
    check("tap named kws", hub.taps == ["kws"])
    sp.stop()
    check("untap on stop", hub.untapped == ["kws"])
    check("thread gone", sp._thread is None)


def test_model_missing():
    class NoModel:
        def available(self):
            return False
    hub = FakeHub()
    sp = KeywordSpotter(hub, recognizer_factory=lambda g: None)
    sp._vosk = NoModel()
    check("unavailable reported", not sp.available())
    check("start returns False, no tap", sp.start() is False and hub.taps == [])
    f = wake_kws._VoskFactory(model_path=os.path.join(os.getcwd(), "definitely-not-a-model"))
    check("missing model dir -> unavailable", f.available() is False)


def test_wakeword_routing():
    import wakeword
    real_get = wake_kws.get_spotter
    real_sr = wakeword.sr
    calls = {"legacy": 0}

    class Boom:
        class Recognizer:
            def __init__(self):
                calls["legacy"] += 1
                raise RuntimeError("legacy path reached")
    wakeword.sr = Boom
    wakeword.listen_request.clear()
    try:
        wake_kws.get_spotter = lambda: None
        wakeword.is_shutting_down.clear()
        try:
            wakeword.wait_for_wake_word()
        except RuntimeError:
            pass
        check("spotter unavailable -> legacy path", calls["legacy"] == 1)

        sp, _, _, _ = make({}, hub=FakeHub())
        wake_kws.get_spotter = lambda: sp
        out = {}
        th = threading.Thread(target=lambda: out.__setitem__("v", wakeword.wait_for_wake_word()))
        th.start()
        time.sleep(0.3)
        sp._fire("jarvis", "wake", 5.0)
        time.sleep(0.3)
        check("offline ignores non-'wake up'", th.is_alive())
        sp._fire("wake up", "wake", 5.0)
        th.join(3.0)
        check("KWS 'wake up' returned, legacy untouched", out.get("v") == "wake up" and calls["legacy"] == 1,
              str(out))

        out2 = {}
        th2 = threading.Thread(target=lambda: out2.__setitem__("v", wakeword.wait_for_jarvis()))
        th2.start()
        time.sleep(0.3)
        sp._fire("hey jarvis", "wake", 5.0)
        th2.join(3.0)
        check("wait_for_jarvis True on KWS hit", out2.get("v") is True)

        check("should_abort honoured on KWS path", wakeword.wait_for_wake_word(should_abort=lambda: True) == "")
        wakeword.listen_request.request("test")
        r = wakeword.wait_for_wake_word()
        check("click-to-talk honoured on KWS path", r == wakeword.CLICK_WAKE_PHRASE, str(r))
        check("no listener leaked", len(sp._listeners) == 0)
        wakeword.is_shutting_down.set()
        check("shutdown returns None", wakeword.wait_for_wake_word() is None)
    finally:
        wakeword.is_shutting_down.clear()
        wakeword.listen_request.clear()
        wakeword.sr = real_sr
        wake_kws.get_spotter = real_get


def test_flag_and_hub_gating():
    real_hub = wake_kws._HUB
    try:
        wake_kws.set_hub(None)
        check("no hub -> get_spotter None", wake_kws.get_spotter() is None)
        os.environ["JARVIS_KWS"] = "0"
        get_settings.cache_clear()
        wake_kws.set_hub(FakeHub())
        check("flag off -> get_spotter None", wake_kws.get_spotter() is None)
    finally:
        os.environ.pop("JARVIS_KWS", None)
        get_settings.cache_clear()
        wake_kws.set_hub(real_hub)


def test_no_blocking_in_async():
    import ast
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "modules", "wake_kws.py"),
               encoding="utf-8").read()
    tree = ast.parse(src)
    check("wake_kws has no async def (nothing can block a loop)",
          not any(isinstance(n, ast.AsyncFunctionDef) for n in ast.walk(tree)))


if __name__ == "__main__":
    for fn in (test_wake_on_stable_partial, test_final_fires_at_once, test_unk_and_noise_ignored,
               test_debounce, test_stop_mode_grammar, test_stop_mode_cooccurrence,
               test_admin_phrase_not_in_grammar,
               test_thread_and_untap, test_model_missing, test_wakeword_routing,
               test_flag_and_hub_gating, test_no_blocking_in_async):
        group(fn)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
