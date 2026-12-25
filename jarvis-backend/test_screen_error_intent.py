import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_screen_error_intent.py - "fix this error" reads the screen; no model decides it.

WHY THIS EXISTS
---------------
Desk run 2026-12-22 (desk-20261222-221437.log), WP-4.8 step 8. Turn 1:

  desk:536  You said: 'yeah fix fix this error see on the screen'
  desk:541  the classifier picked CODER; the model asked him to share the error

Only turn 2 ('it's on the screen ... check it on the screen', desk:561) got a
read_screen. The prompt carries the active window's TITLE, never its contents
(screen_context.prompt_line), so the model had no way to know there was an
error to read. brain_mode's "screen" pattern matched both turns, but it only
picks a provider route; it never triggered a read.

Now, like the camera `look`, a DEICTIC screen/error phrase is decided in
fast_path.screen_error_intent and brain emits read_screen with no model call.
A coding question without a pointer ("how do I fix a KeyError in Python")
must stay with the model.

Fakes only: the LLM, the classifier and memory are stubbed; no screen is read.
"""
import json
import sys
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import brain  # noqa: E402
from modules import fast_path  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _intent(text):
    fn = getattr(fast_path, "screen_error_intent", None)
    return bool(fn(text)) if fn else False


POSITIVE = [
    "yeah fix fix this error see on the screen",           # 221437 turn 1, verbatim
    "it's on the screen you know right now so you can check it on the screen",  # turn 2
    "fix this error",
    "what is this error",
    "what's this error?",
    "check this traceback",
    "what does this error mean",
    "explain that exception",
    "help me with these warnings",
    "Jarvis, why is this python error happening",
    "there's an error on my screen",
    "the error in the terminal, what is it",
    "read my screen",
    "what's on my screen",
    "can you read the error message on the screen",
]
NEGATIVE = [
    "how do I fix a KeyError in Python",                   # the guardrail in the brief
    "what is a traceback",
    "explain python exceptions to me",
    "how do I handle errors in javascript",
    "write a function that raises an error",
    "what is the error rate of this model",
    "put the weather on the screen",
    "show my calendar on the screen",
    "can you see me",
    "what am I holding",
    "don't read my screen",
    "ignore this error",
    "never mind that bug",
    "tell me about the black hole",
    "fix the bug in my code",
    "this error " + "and more words " * 8,                 # long dictation: not a pointer
]


# Run 170819, 2026-12-25: "fix the error" and "yeah fix the error" pointed at the
# traceback on his screen and went to the model instead (R:1630, R:1673). "the error"
# points at nothing by itself, so it counts only when it is the whole request.
WHOLE = [
    "fix the error",                                       # R:1630, verbatim
    "yeah fix the error",                                  # R:1673, verbatim
    "Please fix the error.",
    "okay, fix the error",
    "Hey Jarvis, fix the error",
    "can you fix the error please",
    "fix the errors",
    "yeah fix fix the error",
    # run 011449 (N:848), verbatim: the model asked "Which error are you encountering?"
    "I said fix the error",
    "I told you to fix the error",
    "No, I said fix the error.",
    "Jarvis, I said to fix the error",
    "I asked you to please fix the error",
    "yes please fix the error",
]
NOT_WHOLE = [
    "how do I fix the error in my recipe",
    "explain how to fix the error later",
    "fix the error in my recipe",
    "fix the error handling in the login code",
    "remind me to fix the error",
    "how do you fix the error",
    "can you tell me how to fix the error",
    "did you fix the error",
    "don't fix the error",
    "yeah I will fix the error tomorrow",
    "fix the error rate",
    "I said don't fix the error",
    "I said I will fix the error",
    "I said fix the error in the invoice",
    "he said fix the error",
    "she told me to fix the error",
    "I told him to fix the error",
    "I told you I fixed the error",
    "I said the error",
    "the error",
    "fix the tap",
]


def test_fix_the_error_counts_only_as_the_whole_request():
    for t in WHOLE:
        check(_intent(t), f"reads the screen: {t!r}")
        check(not fast_path.look_intent(t), f"...and is no camera look: {t!r}")
    for t in NOT_WHOLE:
        check(not _intent(t), f"does NOT force read_screen: {t!r}")


def test_deictic_screen_and_error_phrases_are_screen_reads():
    for t in POSITIVE:
        check(_intent(t), f"reads the screen: {t!r}")


def test_coding_questions_without_a_pointer_stay_with_the_model():
    for t in NEGATIVE:
        check(not _intent(t), f"does NOT force read_screen: {t!r}")


def test_a_look_and_a_screen_read_never_both_claim_a_turn():
    for t in POSITIVE:
        check(not fast_path.look_intent(t), f"no camera look for a screen phrase: {t!r}")


# ── brain, with the model and memory faked ──────────────────────────────────
class _Mem:
    def __init__(self):
        self.buf = []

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
             "_should_force_action_json", "_action_likely", "universal_llm_call")

    def __enter__(self):
        self.saved = {n: getattr(brain, n) for n in self.NAMES}
        self.saved_match = fast_path.match
        self.mem = _Mem()
        self.llm_calls = 0
        self.classify_calls = 0

        def fake_llm(*a, **kw):
            self.llm_calls += 1

            def gen():
                yield "Use a try and except block around the lookup. "
                yield "That handles a missing key."
            return gen() if kw.get("stream") else "Use a try and except block."

        def fake_classify(t):
            self.classify_calls += 1
            return {"intent": "CODER", "brevity_mode": False, "classified": True}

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
        fast_path.match = lambda t: None
        return self

    def __exit__(self, *exc):
        for n, v in self.saved.items():
            setattr(brain, n, v)
        fast_path.match = self.saved_match
        return False


def _actions(raw):
    try:
        return [a.get("action_type") for a in json.loads(raw).get("actions", [])]
    except Exception:  # noqa: BLE001
        return []


TURN1 = "yeah fix fix this error see on the screen"


def test_the_stream_reads_the_screen_with_zero_model_calls():
    with _Rig() as rig:
        evs = list(brain.process_command_stream(TURN1, "KAUSTAV", cancel=threading.Event()))
    acts = [e for e in evs if e[0] == "action"]
    check(len(acts) == 1 and _actions(acts[0][1]) == ["read_screen"],
          f"turn 1 becomes exactly one read_screen action ({evs})")
    check(acts and json.loads(acts[0][1])["actions"][0].get("target") == "screen",
          "with target=screen, as the action table documents")
    check(rig.llm_calls == 0, f"zero LLM calls ({rig.llm_calls})")
    check(rig.classify_calls == 0, f"zero classifier calls ({rig.classify_calls})")
    check(not any(e[0] == "sentence" for e in evs), "nothing is spoken before the read")
    check([m["role"] for m in rig.mem.buf] == ["user", "assistant"]
          and "read_screen" in rig.mem.buf[-1]["content"],
          f"working memory records the turn and the read ({rig.mem.buf})")


def test_fix_the_error_reads_the_screen_on_both_paths():
    for said in ("fix the error", "yeah fix the error"):
        with _Rig() as rig:
            evs = list(brain.process_command_stream(said, "KAUSTAV", cancel=threading.Event()))
            streamed = rig.llm_calls
            raw = brain.process_command(said, "KAUSTAV")
        check([_actions(e[1]) for e in evs if e[0] == "action"] == [["read_screen"]],
              f"{said!r} on the stream is one read_screen ({evs})")
        check(_actions(raw) == ["read_screen"] and rig.llm_calls == 0 and streamed == 0,
              f"{said!r} on the one-shot path too, with no model asked ({raw!r:.80}, {rig.llm_calls})")


def test_a_speculative_pre_think_does_not_read_the_screen():
    with _Rig() as rig:
        evs = list(brain.process_command_stream(TURN1, "KAUSTAV", cancel=threading.Event(),
                                                persist=False))
    check(evs == [("final", "")], f"speculation ends at once: not speculable ({evs})")
    check(rig.mem.buf == [] and rig.llm_calls == 0, "and writes nothing, asks nothing")


def test_the_one_shot_path_reads_the_screen_with_zero_model_calls():
    with _Rig() as rig:
        raw = brain.process_command(TURN1, "KAUSTAV")
    check(_actions(raw) == ["read_screen"], f"process_command returns read_screen ({raw!r:.120})")
    check(rig.llm_calls == 0 and rig.classify_calls == 0,
          f"zero model calls ({rig.llm_calls} llm, {rig.classify_calls} classify)")


def test_a_coding_question_still_goes_to_the_model():
    with _Rig() as rig:
        evs = list(brain.process_command_stream("how do I fix a KeyError in Python",
                                                "KAUSTAV", cancel=threading.Event()))
    check(not any(e[0] == "action" and "read_screen" in e[1] for e in evs),
          "no read_screen for a question without a pointer")
    check(rig.llm_calls >= 1 and any(e[0] == "sentence" for e in evs),
          f"the model answers it ({rig.llm_calls} calls)")


def test_a_locked_desk_does_not_read_the_screen():
    saved_lock, saved_pc = brain._security_locked_for, brain.process_command
    brain._security_locked_for = lambda u: True
    brain.process_command = lambda t, u="KAUSTAV", *a, **k: "LOCKDOWN REPLY"
    try:
        with _Rig():
            evs = list(brain.process_command_stream(TURN1, "KAUSTAV",
                                                    cancel=threading.Event()))
    finally:
        brain._security_locked_for, brain.process_command = saved_lock, saved_pc
    check(not any(e[0] == "action" and "read_screen" in e[1] for e in evs),
          f"locked: the lockdown answers, the screen is not read ({evs})")


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
