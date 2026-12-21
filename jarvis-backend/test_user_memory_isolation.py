import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_user_memory_isolation.py - one working-memory buffer per user.

WHY THIS EXISTS
---------------
Desk run 2026-12-22 (desk-20261222-001004.log): working memory was ONE
process-wide list. Mousumi's bridge turns and Kaustav's desk turns shared it,
so the prompt payload grew across both users (3 -> 5 -> 6 -> 7 -> 11 -> 13 ->
14 messages). Her prompt carried his "open the calculator" and she got an
app-launch refusal (:290); his prompts carried her words - a guest-tier user
writing into the admin's context.

Real memory module, real brain.process_command_stream; only the model, the
recall stores and the prompt builder are faked. No network, no model.
"""
import ast
import sys
import threading
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import memory  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _texts(msgs) -> str:
    return " | ".join(str(m.get("content", "")) for m in msgs)


def test_alternating_turns_stay_in_their_own_buffer():
    memory.clear_working_memory()
    try:
        memory.add_to_working_memory("user", "open the calculator", user="KAUSTAV")
        memory.add_to_working_memory("user", "hello from her", user="MOUSUMI")
        memory.add_to_working_memory("assistant", "[Executed: open_calculator. Done.]", user="KAUSTAV")
        memory.add_to_working_memory("assistant", "Good evening, Miss.", user="MOUSUMI")
        his = _texts(memory.get_context_window(user="KAUSTAV"))
        hers = _texts(memory.get_context_window(user="MOUSUMI"))
        check("hello from her" not in his and "Good evening, Miss" not in his,
              f"his context window holds none of her turns ({his!r})")
        check("calculator" not in hers, f"her context window holds none of his turns ({hers!r})")
        check(len(memory.get_working_memory("KAUSTAV")) == 2 and len(memory.get_working_memory("MOUSUMI")) == 2,
              "each buffer holds exactly its own two messages")
        check(memory.get_context_window(user="mousumi ") == memory.get_context_window(user="MOUSUMI"),
              "the user key is case- and space-insensitive")
        check(memory.get_working_memory() == memory.get_working_memory("KAUSTAV")
              and memory.get_context_window() == memory.get_context_window(user="KAUSTAV"),
              "no user given = the owner, so every desk caller is unchanged")
        memory.clear_working_memory()
        check(memory.get_working_memory("KAUSTAV") == [] and memory.get_working_memory("MOUSUMI") == [],
              "clear_working_memory (sleep, reset) wipes every user's buffer")
    finally:
        memory.clear_working_memory()


def test_compression_and_recap_touch_only_their_user():
    from modules import groq_key_manager as gkm

    class _C:
        def __init__(self):
            self.choices = [type("x", (), {"message": type("m", (), {"content": "her summary"})()})()]

    saved = gkm.run_with_key_rotation
    gkm.run_with_key_rotation = lambda fn: _C()        # no network
    memory.clear_working_memory()
    try:
        memory.add_to_working_memory("user", "his only line", user="KAUSTAV")
        for i in range(31):
            memory.add_to_working_memory("user", f"her line {i}", user="MOUSUMI")
        hers = memory.get_working_memory("MOUSUMI")
        check(hers[0]["content"] == "[CONTEXT SUMMARY] her summary",
              "her 31st message compresses HER oldest 15")
        check(memory.get_working_memory("KAUSTAV") == [{"role": "user", "content": "his only line"}],
              "his buffer is untouched by her compression")

        saved_get = memory.get_last_session_digest
        memory.get_last_session_digest = lambda u: ("They were reviewing the desk logs together today."
                                                    if u == "KAUSTAV" else None)
        try:
            memory.seed_from_last_digest("KAUSTAV")
        finally:
            memory.get_last_session_digest = saved_get
        check(any(str(m["content"]).startswith(memory.SESSION_RECAP_PREFIX)
                  for m in memory.get_working_memory("KAUSTAV")), "his recap is seeded into his buffer")
        check(not any(str(m["content"]).startswith(memory.SESSION_RECAP_PREFIX)
                      for m in memory.get_working_memory("MOUSUMI")), "and not into hers")
    finally:
        gkm.run_with_key_rotation = saved
        memory.clear_working_memory()


def test_a_brain_turn_reads_and_writes_only_its_users_memory():
    import brain
    from modules import fast_path

    captured: list[list] = []

    def fake_llm(**kw):
        captured.append(list(kw.get("messages") or []))

        def gen():
            yield "Certainly."
        return gen()

    class _Epi:
        def recall_past_sessions(self, *a, **k):
            return ""

    class _MM:
        def get_balanced_memories_for_prompt(self, *a, **k):
            return []

        def format_memory_block(self, *a, **k):
            return ""

    saved = {n: getattr(brain, n) for n in ("episodic_memory", "memory_manager", "classify_intent",
                                            "get_persona_instructions", "build_dynamic_prompt",
                                            "_should_force_action_json", "_action_likely",
                                            "universal_llm_call")}
    saved_match = fast_path.match
    saved_recall = memory.recall_semantic_context
    brain.episodic_memory = _Epi()
    brain.memory_manager = _MM()
    brain.classify_intent = lambda t: {"intent": "GENERAL", "brevity_mode": False, "classified": True}
    brain.get_persona_instructions = lambda u: f"PERSONA[{u}]"
    brain.build_dynamic_prompt = lambda *a, **k: "SYSTEM"
    brain._should_force_action_json = lambda t: False
    brain._action_likely = lambda t: False
    brain.universal_llm_call = fake_llm
    fast_path.match = lambda t: None
    memory.recall_semantic_context = lambda *a, **k: ""
    memory.clear_working_memory()
    try:
        for text, user in (("tell me about the desk logs", "KAUSTAV"),
                           ("hello there", "MOUSUMI"),
                           ("and the watchdog", "KAUSTAV"),
                           ("good night", "MOUSUMI")):
            list(brain.process_command_stream(text, user, cancel=threading.Event()))
        check(len(captured) == 4, f"four model calls were made ({len(captured)})")
        if len(captured) == 4:
            her2, his2 = _texts(captured[3]), _texts(captured[2])
            check("desk logs" not in her2 and "watchdog" not in her2,
                  f"her prompt carries none of his turns ({her2!r})")
            check("hello there" in her2, "but does carry her own earlier turn")
            check("hello there" not in his2, f"his prompt carries none of her turns ({his2!r})")
            check("desk logs" in his2, "but does carry his own earlier turn")
        check(all("hello" not in str(m["content"]) and "good night" not in str(m["content"])
                  for m in memory.get_working_memory("KAUSTAV")), "her turns were written to her buffer only")
    finally:
        for n, v in saved.items():
            setattr(brain, n, v)
        fast_path.match = saved_match
        memory.recall_semantic_context = saved_recall
        memory.clear_working_memory()


def test_a_lockdown_still_locks_every_caller():
    import brain
    memory.clear_working_memory()
    try:
        memory.add_to_working_memory("system", brain._LOCK_MARKER, user="KAUSTAV")
        check(brain._security_locked_for("KAUSTAV"), "a lock in his buffer locks him")
        check(brain._security_locked_for("MOUSUMI"), "and still locks a guest: the lock is desk-wide")
        memory.clear_working_memory()
        memory.add_to_working_memory("system", brain._LOCK_MARKER, user="MOUSUMI")
        check(brain._security_locked_for("MOUSUMI"), "a lock in her buffer locks her")
        check(not brain._security_locked_for("KAUSTAV"), "but a guest's buffer cannot lock the owner")
    finally:
        memory.clear_working_memory()


def test_every_brain_call_site_names_its_user():
    tree = ast.parse((HERE / "brain.py").read_text(encoding="utf-8"))
    unscoped = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if "active_user" not in {a.arg for a in fn.args.args + fn.args.kwonlyargs}:
            continue
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "memory"
                    and node.func.attr in ("add_to_working_memory", "get_context_window",
                                           "get_working_memory")):
                named = any(k.arg == "user" for k in node.keywords) or (
                    node.func.attr == "get_working_memory" and node.args)
                if not named:
                    unscoped.append(f"{fn.name}:{node.lineno} {node.func.attr}")
    check(not unscoped, f"every working-memory call in a per-user function names the user: {unscoped}")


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
