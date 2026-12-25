import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_fast_path_ack.py - "ok" is acknowledged, not obeyed; "my own screen" is
still his screen.

WHY THIS EXISTS
---------------
WP-4.8 run 000541. Two turns went wrong in the fast lane's absence:

  * After a read_screen turn he said "ok". The model saw "[Executed:
    read_screen. Done.]" as the last thing it had done, and read the screen
    again. "ok" asked for nothing.
  * "error you can see on my own screen" went to the model. Every
    screen-pointer form in `screen_error_intent` wanted "my screen" or "the
    screen", and the word "own" broke them all.

Now:
  * A bare acknowledgement ("ok", "okay", "alright", "got it", "thanks",
    and a few more) is answered by fast_path with a short line, with zero
    model calls and zero actions.
  * GUARDRAIL: a command that starts with "ok" ("ok fix this error",
    "okay open chrome", "ok mute the tv") is never an acknowledgement.
  * On the voice door, "okay" right after JARVIS asked a question is his
    answer, so it goes to the model.
  * `(?: own)?` is accepted wherever the screen regex names my/the screen.

Fakes only: the LLM, the classifier and memory are stubbed; no screen is read.
Settings are kept off .env.
"""
import json
import sys
import threading
import traceback
import types
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()
_real_dotenv = sys.modules.get("dotenv")
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: False)
try:
    import brain  # noqa: E402
    from modules import fast_path  # noqa: E402
finally:
    if _real_dotenv is not None:
        sys.modules["dotenv"] = _real_dotenv
    else:
        sys.modules.pop("dotenv", None)

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


def _is_ack(text):
    fp = fast_path.match(text)
    return bool(fp) and not fp.get("action") and bool(fp.get("ack"))


ACKS = ["ok", "Ok.", "okay", "Okay!", "alright", "all right", "got it", "thanks",
        "thank you", "ok thanks", "okay, thank you", "thanks jarvis", "Jarvis, okay",
        "got it, thanks", "ok ok", "perfect", "understood sir",
        # run 222558: three times "Yeah, thank you" went to the model
        "yeah thank you", "Yeah, thank you.", "yeah thanks jarvis", "okay thanks", "oh okay",
        "well, thank you", "yep, got it", "thank you so much", "thanks a lot sir", "ah, perfect",
        # run 011449: "yeah ok thanks" went there as well
        "yeah ok thanks", "Yeah, okay, thank you.", "okay yeah thanks", "oh yeah ok great thanks",
        "yeah good thanks jarvis", "alright fine thank you"]
NOT_ACKS = ["ok fix this error", "okay open chrome", "ok mute the tv", "ok mute",
            "yes", "no", "yeah", "sure", "okay what's the weather",
            "thanks, now open chrome", "okay google", "ok lock the screen",
            "great, play some music", "fine, read my screen",
            # "yeah okay" accepts an offer; "yes thank you" and "no thank you" answer one
            "yeah okay", "yeah fine", "yeah alright", "yes thank you", "no thank you", "oh", "well", "so",
            "yeah thank you, now open chrome", "yeah fix the error", "thank you note for my boss",
            "yeah thanks what's the time",
            "yeah ok", "ok yeah", "yeah no thanks", "yeah sure thanks", "yes ok thanks",
            "yeah ok thanks now open chrome", "ok thanks for nothing fix the error", "yeah ok fix the error"]


# ── the acknowledgement lane ────────────────────────────────────────────────
def test_bare_acknowledgements_are_answered_in_the_fast_lane():
    for t in ACKS:
        fp = fast_path.match(t)
        check(_is_ack(t) and isinstance(fp.get("say"), str) and fp["say"],
              f"{t!r} gets a short line, no action ({fp})")


def test_commands_that_start_with_ok_are_never_acknowledgements():
    for t in NOT_ACKS:
        check(not _is_ack(t), f"{t!r} is NOT an acknowledgement ({fast_path.match(t)})")
    mute = fast_path.match("ok mute")
    check(bool(mute) and mute.get("action", {}).get("target") == "mute",
          f"'ok mute' is still the mute command ({mute})")
    lock = fast_path.match("ok lock the screen")
    check(bool(lock) and lock.get("action", {}).get("target") == "lock_screen",
          f"'ok lock the screen' still locks ({lock})")
    check(fast_path.screen_error_intent("ok fix this error"),
          "'ok fix this error' still reads the screen")


# ── "my own screen" ─────────────────────────────────────────────────────────
OWN = ["error you can see on my own screen", "read my own screen",
       "what's on my own screen", "the error on my own monitor",
       "check it on my own screen"]


def test_my_own_screen_is_a_screen_read():
    for t in OWN:
        check(fast_path.screen_error_intent(t), f"reads the screen: {t!r}")
    check(not fast_path.screen_error_intent("don't read my own screen"),
          "a refusal still wins")
    check(not fast_path.screen_error_intent("put the weather on my own screen"),
          "a non-read phrase still does not")


# ── brain, with the model and memory faked, and the REAL fast path ──────────
class _Mem:
    def __init__(self, buf=None):
        self.buf = list(buf or [])

    def get_working_memory(self, user=None):
        return list(self.buf)

    def add_to_working_memory(self, role, content, user=None):
        self.buf.append({"role": role, "content": content})

    def get_context_window(self, limit=None, user=None):
        return list(self.buf)

    def recall_semantic_context(self, *a, **k):
        return ""


class _Rig:
    NAMES = ("memory", "episodic_memory", "memory_manager", "classify_intent",
             "get_persona_instructions", "build_dynamic_prompt",
             "_should_force_action_json", "_action_likely", "universal_llm_call",
             "_security_locked_for")

    def __init__(self, history=None):
        self.history = history

    def __enter__(self):
        self.saved = {n: getattr(brain, n) for n in self.NAMES}
        self.mem = _Mem(self.history)
        self.llm_calls = 0
        self.classify_calls = 0

        def fake_llm(*a, **kw):
            self.llm_calls += 1

            def gen():
                yield "Opening it now, Sir."
            return gen() if kw.get("stream") else "Opening it now, Sir."

        def fake_classify(t):
            self.classify_calls += 1
            return {"intent": "GENERAL", "brevity_mode": False, "classified": True}

        brain.memory = self.mem
        brain.episodic_memory = SimpleNamespace(recall_past_sessions=lambda *a, **k: "")
        brain.memory_manager = SimpleNamespace(
            get_balanced_memories_for_prompt=lambda *a, **k: [],
            format_memory_block=lambda *a, **k: "")
        brain.classify_intent = fake_classify
        brain.get_persona_instructions = lambda u: "PERSONA"
        brain.build_dynamic_prompt = lambda *a, **k: a[2]
        brain._should_force_action_json = lambda t: False
        brain._action_likely = lambda t: False
        brain.universal_llm_call = fake_llm
        brain._security_locked_for = lambda u: False
        return self

    def __exit__(self, *exc):
        for n, v in self.saved.items():
            setattr(brain, n, v)
        return False


def _turn(text, history=None):
    with _Rig(history) as rig:
        evs = list(brain.process_command_stream(text, "KAUSTAV", cancel=threading.Event()))
    return rig, evs


AFTER_READ = [{"role": "user", "content": "error you can see on the screen"},
              {"role": "assistant", "content": "[Executed: read_screen. Done.]"}]


def test_ok_after_a_screen_read_reads_nothing_and_asks_nobody():
    rig, evs = _turn("ok", AFTER_READ)
    check(not any(e[0] == "action" for e in evs), f"no action at all ({evs})")
    check(rig.llm_calls == 0 and rig.classify_calls == 0,
          f"zero model calls ({rig.llm_calls} llm, {rig.classify_calls} classify)")
    check([e for e in evs if e[0] == "sentence"] == [("sentence", fast_path.ACK_REPLY)]
          if hasattr(fast_path, "ACK_REPLY") else False,
          f"one short spoken line ({evs})")
    check(rig.mem.buf[-1]["role"] == "assistant" and "read_screen" not in rig.mem.buf[-1]["content"],
          "the last assistant turn is no longer the read_screen stub")


def test_yeah_thank_you_asks_nobody():
    rig, evs = _turn("Yeah, thank you.", AFTER_READ)
    check(evs == [("sentence", fast_path.ACK_REPLY), ("final", fast_path.ACK_REPLY)],
          f"'Yeah, thank you.' is one short line ({evs})")
    check(rig.llm_calls == 0 and rig.classify_calls == 0,
          f"with zero model calls ({rig.llm_calls} llm, {rig.classify_calls} classify)")
    for asked in ("I found it, Sir. Shall I open it?",
                  "[Executed: read_screen. Done.] A division by zero, Sir. Shall I show the fix?"):
        rig, evs = _turn("yeah thank you", [{"role": "assistant", "content": asked}])
        check(rig.llm_calls >= 1, f"after a question the model hears it ({asked!r}, {rig.llm_calls} calls)")


ASKED = ["Which script file contains the line you wish to correct, Sir?",      # N:953, verbatim
         "Which error are you encountering, Sir, and which file or code segment is involved?",
         "Noted. What is it called, Sir?", "Is that the one, Sir?", "Will that be all, Sir?",
         "And which line, Sir?"]
OFFERS = ["Shall I send it?", "It is ready, Sir. Shall I send it to her now?", "Should I open it, Sir?",
          "Would you like me to read the rest, Sir?", "Do you want the details, Sir?", "May I close it, Sir?",
          "Which file shall I open, Sir?", "Is it all right for me to restart it, Sir?", "Proceed, Sir?",
          "Send it to the printer, Sir?", "Shall I delete it, Sir? It cannot be undone.",
          "You\u2019d like me to call, Sir?", "Are you sure, Sir?"]


def test_thanks_passes_a_question_but_never_an_offer():
    for said in ("yeah thank you", "Yeah, ok, thanks.", "thank you"):
        for asked in ASKED:
            rig, evs = _turn(said, [{"role": "assistant", "content": asked}])
            check(evs == [("sentence", fast_path.ACK_REPLY), ("final", fast_path.ACK_REPLY)]
                  and rig.llm_calls + rig.classify_calls == 0,
                  f"{said!r} after {asked!r}: one short line, no model ({rig.llm_calls} calls)")
        for asked in OFFERS:
            rig, evs = _turn(said, [{"role": "assistant", "content": asked}])
            check(rig.llm_calls >= 1 and ("sentence", fast_path.ACK_REPLY) not in evs,
                  f"{said!r} after {asked!r} is a yes: the model hears it ({rig.llm_calls} calls)")
    for asked in ASKED + OFFERS:
        rig, evs = _turn("ok", [{"role": "assistant", "content": asked}])
        check(rig.llm_calls >= 1, f"a bare 'ok' after {asked!r} goes to the model")
    rig, evs = _turn("yeah ok thanks", [{"role": "assistant", "content": "Shall I send it?"},
                                        {"role": "user", "content": "yes"},
                                        {"role": "assistant", "content": "Sent, Sir."}])
    check(rig.llm_calls == 0, "an offer that was answered already does not count")


def test_the_typed_and_the_phone_door_ask_too():
    src = (HERE / "main.py").read_text(encoding="utf-8")
    check(src.count("fast_path.match(command_text)") == 2
          and src.count("_fp = fast_path.settle_ack(_fp, memory.get_working_memory(") == 2,
          "both doors of main.py check for an offer before they acknowledge")
    settle = getattr(fast_path, "settle_ack", None)
    if settle is None:
        check(False, "fast_path.settle_ack exists")
        return
    mute = fast_path.match("ok mute")
    offer = [{"role": "assistant", "content": "Shall I send it?"}]
    check(settle(mute, offer) is mute and settle(None, offer) is None, "a command is never held back by it")
    check(settle(fast_path.match("yeah ok thanks"), offer) is None
          and settle(fast_path.match("yeah ok thanks"), [])["say"] == fast_path.ACK_REPLY
          and settle(fast_path.match("ok"), None)["ack"], "an offer holds the thanks back, no history does not")


def test_okay_answering_a_question_goes_to_the_model():
    asked = [{"role": "user", "content": "find the report"},
             {"role": "assistant", "content": "I found it, Sir. Shall I open it?"}]
    rig, evs = _turn("okay", asked)
    check(rig.llm_calls >= 1, f"the model hears his yes ({rig.llm_calls} calls)")
    check(not any(e == ("sentence", getattr(fast_path, "ACK_REPLY", None)) for e in evs),
          "and the acknowledgement line is not spoken")


def test_my_own_screen_reads_the_screen_with_zero_model_calls():
    rig, evs = _turn("error you can see on my own screen")
    acts = [e for e in evs if e[0] == "action"]
    names = [a.get("action_type") for a in json.loads(acts[0][1]).get("actions", [])] if acts else []
    check(names == ["read_screen"], f"one read_screen action ({evs})")
    check(rig.llm_calls == 0 and rig.classify_calls == 0,
          f"zero model calls ({rig.llm_calls} llm, {rig.classify_calls} classify)")


def test_okay_open_chrome_is_not_swallowed():
    rig, evs = _turn("okay open chrome", AFTER_READ)
    check(not any(e == ("sentence", getattr(fast_path, "ACK_REPLY", None)) for e in evs)
          and rig.llm_calls >= 1, f"a command after 'okay' still reaches the model ({evs})")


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
