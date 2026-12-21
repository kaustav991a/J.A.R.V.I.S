import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_partner_log_privacy.py - a partner's words never reach the desk console.

WHY THIS EXISTS
---------------
Desk run 2026-12-22 (desk-20261222-001004.log:171-172): main.py printed
"[REMOTE:bridge] Command from MOUSUMI (tier=vip_guest): 7 chars (content
withheld)" (review finding C4, main.py:2372) and the very next line, from
brain.process_command, printed her message in full. The console is the screen
the owner sits in front of, and a redirect or service wrapper keeps it on disk.

Real brain.process_command; the model and the recall stores are fakes.
"""
import contextlib
import io
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_checks = 0
_fails: list[str] = []

HER_TEXT = "zebra tangerine 4471 meet me at the usual place"
HIS_TEXT = "walrus marmalade 9902 status report"


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


@contextlib.contextmanager
def _offline_brain():
    import brain
    import memory
    from modules import fast_path

    class _Epi:
        def recall_past_sessions(self, *a, **k):
            return ""

    class _MM:
        def get_balanced_memories_for_prompt(self, *a, **k):
            return []

        def format_memory_block(self, *a, **k):
            return ""

    names = ("episodic_memory", "memory_manager", "classify_intent", "get_persona_instructions",
             "build_dynamic_prompt", "_should_force_action_json", "_action_likely",
             "universal_llm_call")
    saved = {n: getattr(brain, n) for n in names}
    saved_match, saved_recall = fast_path.match, memory.recall_semantic_context
    brain.episodic_memory = _Epi()
    brain.memory_manager = _MM()
    brain.classify_intent = lambda t: {"intent": "GENERAL", "brevity_mode": False, "classified": True}
    brain.get_persona_instructions = lambda u: ""
    brain.build_dynamic_prompt = lambda *a, **k: "SYSTEM"
    brain._should_force_action_json = lambda t: False
    brain._action_likely = lambda t: False
    brain.universal_llm_call = lambda *a, **k: "Good evening."
    fast_path.match = lambda t: None
    memory.recall_semantic_context = lambda *a, **k: ""
    memory.clear_working_memory()
    try:
        yield brain
    finally:
        for n, v in saved.items():
            setattr(brain, n, v)
        fast_path.match, memory.recall_semantic_context = saved_match, saved_recall
        memory.clear_working_memory()


def _console(brain, text, user) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        brain.process_command(text, user)
    return buf.getvalue()


def test_her_message_is_withheld_from_the_console():
    with _offline_brain() as brain:
        out = _console(brain, HER_TEXT, "MOUSUMI")
    check("zebra" not in out and "4471" not in out and "usual place" not in out,
          f"none of her words reach stdout ({[l for l in out.splitlines() if 'zebra' in l]})")
    line = next((l for l in out.splitlines() if l.startswith("[BRAIN] Processing:")), "")
    check(f"{len(HER_TEXT)} chars (content withheld)" in line and "MOUSUMI" in line,
          f"the line says how long it was and whose, as main.py does ({line!r})")


def test_the_owner_still_sees_his_own_words():
    with _offline_brain() as brain:
        out = _console(brain, HIS_TEXT, "KAUSTAV")
    check(f"[BRAIN] Processing: '{HIS_TEXT}' for user: KAUSTAV" in out,
          "his own command is still printed in full - it is his console")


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
