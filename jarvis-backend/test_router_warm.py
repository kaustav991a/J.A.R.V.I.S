"""Harness: the action router warms in the background, never on a spoken turn.

WHY THIS EXISTS
---------------
Desk run 2026-12-21 (desk-20261221-224514.log:211-246): the first "close
Chrome" turn loaded the embedding model, asked the Hugging Face Hub about it
(:239) and started rebuilding the Chroma index - all inside the turn. The
server stopped answering /health and the watchdog killed it mid-sentence.

Now the warm-up runs once on a daemon thread started by main.py's lifespan.
Until it is ready, build_catalogue() answers None at once and the keyword
catalogue is used. The embedder is loaded with local_files_only when the
model is already in the Hugging Face cache, so nothing waits on the network.

No Chroma, no embedder, no network: the slow parts are replaced with fakes.
"""
import modules.utf8_stdout  # noqa: F401  -- must be first

import ast
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import action_router as ar  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


class _FakeCollection:
    def __init__(self):
        self.queries = 0

    def query(self, query_texts, n_results):
        self.queries += 1
        a = ar.ACTIONS[0]
        return {"metadatas": [[{"action_type": a[0], "domain": a[1], "line": a[2]}]]}


class _Swap:
    """Replace the router's slow internals for one test, then put them back."""

    def __init__(self, ensure, index=None):
        self.ensure, self.index = ensure, index

    def __enter__(self):
        self.saved = (ar._ensure, ar._index, ar._collection, ar._index_ready,
                      ar._warm_state, ar._warm_thread)
        ar._ensure = self.ensure
        ar._index = self.index or (lambda col: setattr(ar, "_index_ready", True))
        ar._collection, ar._index_ready = None, False
        ar._warm_state, ar._warm_thread = "cold", None
        return self

    def __exit__(self, *exc):
        (ar._ensure, ar._index, ar._collection, ar._index_ready,
         ar._warm_state, ar._warm_thread) = self.saved


def test_a_cold_router_answers_none_at_once_and_loads_nothing():
    loaded = []
    with _Swap(lambda: loaded.append(1) or _FakeCollection()):
        t0 = time.perf_counter()
        out = ar.build_catalogue("PC_OP", "close Chrome")
        took = time.perf_counter() - t0
        check(out is None, "not warmed -> None, so the keyword catalogue is used")
        check(took < 0.05, f"...immediately ({took * 1000:.1f} ms)")
        check(loaded == [], "...and the turn never loads the embedder itself")
        check(ar._warm_state == "cold" and ar._warm_thread is None,
              "a turn does not start the warm-up either - only main.py's lifespan does")


def test_a_warming_router_answers_none_without_waiting_for_it():
    gate = threading.Event()

    def slow_ensure():
        gate.wait(5)               # an embedder load that takes its time
        return _FakeCollection()

    with _Swap(slow_ensure):
        th = ar.start_background_warm()
        try:
            check(ar._warm_state == "warming", f"warming has begun ({ar._warm_state})")
            t0 = time.perf_counter()
            out = ar.build_catalogue("PC_OP", "close Chrome")
            took = time.perf_counter() - t0
            check(out is None and took < 0.05,
                  f"mid-warm-up a turn gets None at once ({took * 1000:.1f} ms), never a wait")
        finally:
            gate.set()
            th.join(5)


def test_the_background_warm_becomes_ready_and_then_serves_the_turn():
    col = _FakeCollection()
    with _Swap(lambda: col):
        th = ar.start_background_warm()
        check(th is not None and th.daemon and th.name == "action-router-warm",
              "the warm-up runs on a named daemon thread")
        check(ar.start_background_warm() is th, "a second start does not spawn a second warm-up")
        th.join(5)
        check(ar._warm_state == "ready", f"the warm-up finishes ready ({ar._warm_state})")
        out = ar.build_catalogue("PC_OP", "close Chrome")
        check(isinstance(out, str) and ar.ACTIONS[0][2] in out and col.queries == 1,
              "once ready, the turn gets the retrieved catalogue")


def test_a_failed_warm_up_falls_back_for_good_without_raising():
    def broken():
        raise RuntimeError("no embedder on this machine")

    with _Swap(broken):
        th = ar.start_background_warm()
        th.join(5)
        check(ar._warm_state == "failed", f"a failed load is recorded ({ar._warm_state})")
        check(ar.build_catalogue("PC_OP", "close Chrome") is None,
              "and every later turn uses the keyword catalogue")

    with _Swap(lambda: _FakeCollection(), index=lambda col: None):
        th = ar.start_background_warm()
        th.join(5)
        check(ar._warm_state == "failed",
              "an index that never became ready is a failed warm-up, not a ready one")


def test_the_embedder_loads_from_the_local_cache_when_the_model_is_there():
    with tempfile.TemporaryDirectory() as hub:
        check(ar._embedder_kwargs("all-MiniLM-L6-v2", hub_dirs=[hub]) == {},
              "no cached copy -> the normal load (it may need to download once)")
        snap = Path(hub, "models--sentence-transformers--all-MiniLM-L6-v2", "snapshots", "abc")
        snap.mkdir(parents=True)
        check(ar._embedder_kwargs("all-MiniLM-L6-v2", hub_dirs=[hub]) == {"local_files_only": True},
              "a cached copy -> local_files_only, so no Hugging Face Hub round trip")
        check(ar._embedder_kwargs("sentence-transformers/all-MiniLM-L6-v2", hub_dirs=[hub])
              == {"local_files_only": True}, "a fully qualified id resolves to the same cache entry")
    src = ast.unparse(next(n for n in ast.walk(ast.parse(Path(ar.__file__).read_text(encoding="utf-8")))
                           if isinstance(n, ast.FunctionDef) and n.name == "_ensure"))
    check("**_embedder_kwargs(" in src, "_ensure passes those options to the embedder")


def test_main_starts_the_warm_up_in_lifespan():
    src = (HERE / "main.py").read_text(encoding="utf-8")
    life = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    body = ast.unparse(life)
    w = body.find("action_router.start_background_warm()")
    check(-1 < w < body.find("yield"), "lifespan starts the background warm-up before serving")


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
