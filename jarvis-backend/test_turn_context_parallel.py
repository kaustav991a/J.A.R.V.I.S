import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_turn_context_parallel.py - a streamed turn reads its memory while
classify_intent waits on its model, and says how long the reads took.

WHY THIS EXISTS
---------------
WP-4.8 run 000541 (desk-20261224-000541.log). `_stream_turn_messages` ran the
semantic recall (Chroma), the episodic recall (Chroma), classify_intent (an LLM
call, 1758 ms p50) and the long-term memory read (SQLite) one after another.
Only after all four could it build the prompt.

  * The reads do not depend on the classification, so they now run on a
    bounded pool (`turn-ctx`, 4 workers) while classify_intent runs in the
    caller.
  * The two Chroma reads stay in one worker, one after the other: both
    collections live in one on-disk store, and concurrent reads through it
    have never been exercised.
  * The SQLite read opens its own connection per call, so it gets its own
    worker.
  * `context_ms` records the reads' wall time.
  * The prompt is byte-identical: same arguments, same order, same values.

Fakes only: memory, episodic memory, the memory manager, classify_intent and
the prompt builder are stubbed. Nothing dials. dotenv is stubbed and the
settings never read the desk's .env file.
"""
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()
_saved_dotenv = sys.modules.get("dotenv")
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: False)
try:
    import brain  # noqa: E402
finally:
    if _saved_dotenv is not None:
        sys.modules["dotenv"] = _saved_dotenv
    else:
        sys.modules.pop("dotenv", None)
from modules import turn_timing as tt  # noqa: E402
from modules.contracts import LatencyPayload  # noqa: E402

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


class _Locked(Exception):
    """Stands in for MemoryLockedError."""


class _Rig:
    def __init__(self, sem_s=0.10, epi_s=0.10, ltm_s=0.20, cls_s=0.20, ltm_raises=False):
        self.spans: dict[str, tuple[float, float, str]] = {}
        self.prompt_args = None
        rig = self

        def span(name, secs, value):
            t0 = time.perf_counter()
            time.sleep(secs)
            rig.spans[name] = (t0, time.perf_counter(), threading.current_thread().name)
            return value

        class Mem:
            def recall_semantic_context(self, user, query, n_results=3):
                return span("semantic", sem_s, f"SEM[{user}|{query}|{n_results}]")

            def get_context_window(self, limit=None, user=None):
                return [{"role": "assistant", "content": f"earlier[{user}]"}]

        class Epi:
            def recall_past_sessions(self, user, query, n_results=3):
                return span("episodic", epi_s, f"EPI[{user}|{query}]")

        class MM:
            def get_balanced_memories_for_prompt(self, user, total_limit=14, **k):
                if ltm_raises:
                    span("ltm", ltm_s, None)
                    raise _Locked("memory store locked")
                return span("ltm", ltm_s, [{"content": f"LTM[{user}|{total_limit}]"}])

            def format_memory_block(self, records):
                return "BLOCK:" + ";".join(r["content"] for r in records)

        def classify(text):
            return span("classify", cls_s, {"intent": "CHAT", "brevity_mode": False,
                                             "classified": True})

        def build(*a, **k):
            rig.prompt_args = (a, k)
            return "SYSTEM PROMPT"

        self.patch = {
            "memory": Mem(), "episodic_memory": Epi(), "memory_manager": MM(),
            "classify_intent": classify,
            "get_persona_instructions": lambda u: f"PERSONA[{u}]",
            "build_dynamic_prompt": build,
            "_should_force_action_json": lambda t: False,
            "_action_likely": lambda t: False,
        }

    def __enter__(self):
        self.saved = {k: getattr(brain, k) for k in self.patch}
        for k, v in self.patch.items():
            setattr(brain, k, v)
        return self

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            setattr(brain, k, v)
        return False


def _turn(rig_kwargs=None, text="tell me about my dog", user="KAUSTAV"):
    with _Rig(**(rig_kwargs or {})) as rig:
        rec = tt.begin_turn()
        t0 = time.perf_counter()
        try:
            out = brain._stream_turn_messages(text, user, False)
        finally:
            wall = time.perf_counter() - t0
            tt.end_turn()
    return rig, rec, out, wall


# ── the reads overlap classify ──────────────────────────────────────────────
def test_the_reads_run_while_classify_waits():
    rig, rec, out, wall = _turn()
    check(wall < 0.33, f"classify 200 ms + reads 200 ms finish in ~200 ms, not ~600 ({wall:.3f} s)")
    cls = rig.spans["classify"]
    check(cls[2] == threading.current_thread().name, "classify_intent stays in the caller")
    for name in ("semantic", "episodic", "ltm"):
        s = rig.spans[name]
        check(s[2].startswith("turn-ctx") and s[0] < cls[1] and cls[0] < s[1],
              f"the {name} read runs on the turn-ctx pool, inside classify ({s[2]})")


def test_the_chroma_reads_stay_one_after_the_other():
    rig, rec, out, wall = _turn()
    sem, epi = rig.spans["semantic"], rig.spans["episodic"]
    check(sem[2] == epi[2], f"both Chroma reads share one worker ({sem[2]}, {epi[2]})")
    check(epi[0] >= sem[1], "the episodic read starts after the semantic read ends")
    check(rig.spans["ltm"][2] != sem[2], "the SQLite read has its own worker")


def test_the_prompt_is_unchanged():
    rig, rec, out, wall = _turn()
    messages, temperature, deterministic = out
    a, k = rig.prompt_args
    check(a[0] == {"intent": "CHAT", "brevity_mode": False, "classified": True}
          and a[1] == "KAUSTAV" and a[2] == "PERSONA[KAUSTAV]" and a[3] == "",
          f"classification, user and persona in place ({a[:4]})")
    check(a[6] == "System normal. Full access.", f"security state in place ({a[6]})")
    check(a[7] == "SEM[KAUSTAV|tell me about my dog|2]" and a[8] == "EPI[KAUSTAV|tell me about my dog]",
          f"semantic and episodic context in their slots ({a[7]}, {a[8]})")
    check(a[9] == "Optical sensors offline." or a[9].startswith(("People", "Objects", "Camera")),
          f"the visual context in its slot ({a[9]})")
    check(k == {"long_term_memory_block": "BLOCK:LTM[KAUSTAV|14]", "include_actions": False,
                "user_text": "tell me about my dog"},
          f"the long-term memory block and flags ({k})")
    check(messages == [{"role": "system", "content": "SYSTEM PROMPT"},
                       {"role": "assistant", "content": "earlier[KAUSTAV]"},
                       {"role": "user", "content": "tell me about my dog"}],
          f"the messages ({messages})")
    check(temperature == 0.7 and deterministic is False, f"temperature and action flag ({temperature})")


# ── context_ms ──────────────────────────────────────────────────────────────
def test_context_ms_is_recorded():
    rig, rec, out, wall = _turn()
    ms = rec["steps"].get("context_ms")
    check(ms is not None and 180.0 <= ms < 330.0, f"context_ms = the reads' wall time ({ms})")
    cls = rec["steps"].get("classify_intent_ms")
    check(cls is not None and 180.0 <= cls < 330.0, f"classify_intent_ms is still its own ({cls})")


def test_outside_a_turn_nothing_is_recorded():
    with _Rig(sem_s=0.0, epi_s=0.0, ltm_s=0.0, cls_s=0.0):
        out = brain._stream_turn_messages("hello", "KAUSTAV", False)
    check(out[0][-1] == {"role": "user", "content": "hello"} and not tt.turn_open(),
          "a turn-less call still builds the prompt")


def test_a_locked_store_still_raises():
    raised = None
    try:
        _turn({"ltm_raises": True})
    except _Locked as e:
        raised = e
    check(isinstance(raised, _Locked), f"the long-term read's error reaches the caller ({raised!r})")


def test_the_pool_is_bounded_and_reused():
    p1, p2 = brain._turn_ctx_pool(), brain._turn_ctx_pool()
    check(p1 is p2 and p1._max_workers == 4, f"one pool of 4 workers ({p1._max_workers})")


def test_context_ms_is_published_and_parsed():
    check("context_ms" in tt.STEPS, f"turn_timing publishes it ({tt.STEPS})")
    dumped = LatencyPayload(path="stream", context_ms=210.0).model_dump(mode="json", exclude_none=True)
    check(dumped.get("context_ms") == 210.0, f"the latency payload carries it ({sorted(dumped)})")
    import measure_latency as ml
    check(set(tt.STEPS) <= set(ml.STEPS), f"measure_latency knows every step ({ml.STEPS})")
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "desk-20991231-000000.log"
        log.write_text(f"[VOICE_LATENCY] {dumped}\n", encoding="utf-8")
        got = ml.collect([log])
        agg = ml.aggregate(got["latency"])
    rows = {r["step"]: r for r in agg.get("steps", [])}
    check(got["malformed"] == 0 and rows.get("context_ms", {}).get("p50") == 210.0,
          f"and it is aggregated ({sorted(rows)})")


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
