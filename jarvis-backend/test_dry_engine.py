"""Harness: the dry engine must record everything and pretend nothing.

WHY THIS EXISTS
---------------
Row `2.1` asks one question — given a request in plain words, does the model
reach for the right tool? Until now the only way to measure it was
`run_evals.py --live`, which drives a real `ActionEngine`.

2026-09-05 is what that costs. Run while he was out, it opened Notepad, ran the
`deep_work` macro, spent search-API quota and fired seven TV commands. None of
that was the measurement: **which tool the model names is decided before
anything executes.**

`DryEngine` records the call and returns a reply, so the same number comes out of
an untouched desk. That puts two obligations on it, and they pull against each
other:

1. **It must never read as a real result.** A transcript that cannot tell a dry
   run from a completed action is worse than no measurement — it is a stored
   lie, which is the defect this whole project has spent a week removing.
2. **It must read as FINISHED.** The first version said *"{action} would have
   run. Nothing was executed."* — true, and to a model that is not an answer, so
   it called the same tool again: `tv_power` three times, `gmail_read_unread`
   five, until the step limit. Every task's tool list was inflated and the later
   ones starved.

WHAT THIS PINS
--------------
Both obligations, and that the recorder records.
"""

from __future__ import annotations

import asyncio
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules.dry_engine import DryEngine  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond: bool, label: str) -> None:
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _run(engine, payload, meta=True):
    return asyncio.run(engine.execute_with_retry(payload, meta, None))


def test_nothing_is_executed():
    """The whole point. There is no path from here to an ActionEngine."""
    src = (HERE / "modules" / "dry_engine.py").read_text(encoding="utf-8")
    for forbidden in ("import action_engine", "from action_engine",
                      "ActionEngine(", "subprocess", "os.system"):
        check(forbidden not in src,
              f"dry_engine does not reach for {forbidden!r}")


def test_the_call_is_recorded():
    e = DryEngine()
    _run(e, {"action_type": "tv_power", "target": ""})
    _run(e, {"action_type": "gmail_read", "target": "is:unread|5"})
    check(e.tools_called() == ["tv_power", "gmail_read"],
          f"both calls recorded in order: {e.tools_called()}")
    check(e.calls[1]["target"] == "is:unread|5", "with the target kept")


def test_the_reply_can_never_pass_for_a_real_result():
    e = DryEngine()
    out = _run(e, {"action_type": "gmail_read_unread", "target": "5"}, meta=False)
    check("[dry run]" in out,
          f"every reply is marked as a dry run: {out[:50]!r}")
    check("no work" in out.lower() or "returns no data" in out.lower(),
          "and says plainly that nothing was done")


def test_the_reply_reads_as_finished_so_the_model_stops():
    """Obligation 2, and the one that was got wrong first."""
    e = DryEngine()
    out = _run(e, {"action_type": "tv_power", "target": ""}, meta=False)
    check("completed" in out.lower(),
          f"the reply states completion: {out[:60]!r}")
    check("would have run" not in out.lower(),
          "not the conditional phrasing that made the model retry")
    check("do not call this tool again" in out.lower(),
          "and tells it explicitly not to repeat the call")


def test_the_meta_shape_matches_what_the_runner_expects():
    """`registry.executor` calls `execute_with_retry(payload, True, None)` and
    reads `result`. A shape mismatch would fail as a tool error and be scored as
    a selection miss."""
    e = DryEngine()
    meta = _run(e, {"action_type": "check_calendar", "target": ""})
    check(isinstance(meta, dict), "meta mode returns a dict")
    for key in ("trace_id", "state", "result", "used_fallback"):
        check(key in meta, f"...carrying {key!r}, as ActionEngine does")
    check(meta["state"] == "COMPLETED",
          "and a state the runner reads as success, so the loop advances")


def test_a_caller_can_override_a_reply():
    """Some tasks need a shaped answer to progress. It stays opt-in, and the
    override is the caller's claim, not the engine's."""
    e = DryEngine(replies={"system_status": "CPU 4%, RAM 61%."})
    check(_run(e, {"action_type": "system_status"}, meta=False)
          == "CPU 4%, RAM 61%.", "an explicit reply is used verbatim")


def test_reset_clears_between_tasks():
    """The scorer reuses one engine across forty tasks; leakage would attribute
    one task's tools to the next."""
    e = DryEngine()
    _run(e, {"action_type": "tv_power"})
    e.reset()
    check(e.tools_called() == [], "reset empties the recording")


def test_the_dry_results_carry_what_the_reporter_reads():
    """The whole run was measured and then thrown away on a KeyError.

    `score_dry` built its result rows without `category`, `loaded` or
    `needs_context` - the three keys `summarise` reads. All thirty-seven tasks
    scored, then the reporting crashed and the numbers were lost. A measurement
    that cannot be printed was not taken.
    """
    import run_evals
    rows = [
        {"id": "a", "hit": True, "loaded": True, "no_call": False,
         "category": "mail", "needs_context": False, "called": ["gmail_read"]},
        {"id": "b", "hit": False, "loaded": False, "no_call": True,
         "category": "mail", "needs_context": False, "called": []},
        {"id": "c", "hit": False, "loaded": False, "no_call": False,
         "category": "git", "needs_context": True, "called": ["find_file"]},
    ]
    out = run_evals.summarise(rows, "dry")
    check(out["mode"] == "dry", "the mode is carried through")
    check(out["tasks"] == 2,
          f"a follow-up with no antecedent is excluded from the score "
          f"({out['tasks']})")
    check(out["found"] == 1, f"hits are counted ({out['found']})")
    check(out["accuracy"] == 0.5, f"and the accuracy computed ({out['accuracy']})")


def test_score_dry_emits_those_keys():
    """Pinned against the source, because the crash was three missing keys."""
    src = (HERE / "run_evals.py").read_text(encoding="utf-8")
    body = src.split("def score_dry")[1].split("def score_live")[0]
    for key in ('"category"', '"loaded"', '"needs_context"'):
        check(key in body, f"score_dry emits {key}")


# ── 2026-12-19: CONFIRM tools and per-task fixtures, DryEngine only ─────────
# A CONFIRM-tier tool could never score in --dry: at the desk the authorizer
# waited 120 s for an approval nobody gives; away, the call was PARKED - a real
# task in the durable queue and a ping to the owner's phone. And git-03 needs a
# status reply with something in it before "commit" makes sense to the model.

import os  # noqa: E402
import time  # noqa: E402

os.environ["JARVIS_AGENT_METRICS"] = "0"     # these runs must not reach metrics/

from modules import agent_confirm as _acf  # noqa: E402
from modules import agent_runner as _ar  # noqa: E402
from modules import agent_tools as _at  # noqa: E402
from modules.tool_calls import ToolCall, ToolTurn  # noqa: E402
from agent_tier_fixture import TIERS as _TIERS  # noqa: E402

_STATUS_FIXTURE = "On branch main. modified: notes/todo.md"


def _registry():
    return _at.build_default_registry(lambda a: _TIERS.get(a, "BLOCK"))


async def _no_hud(_payload):
    return None


def _call(name, cid="t1", **args):
    return ToolTurn(ok=True, provider="fake",
                    tool_calls=[ToolCall(id=cid, name=name, arguments=args)])


def _script(*turns):
    seq = list(turns)
    return lambda m, t, **k: seq.pop(0) if seq else ToolTurn(ok=True, text="Done.",
                                                             provider="fake")


class _SpyConfirms(_acf.ConfirmRegistry):
    """Real registry, counting how often anyone was ASKED."""

    def __init__(self):
        super().__init__()
        self.asked = 0

    def open(self, *a, **k):
        self.asked += 1
        return super().open(*a, **k)


class _LiveEngine:
    """Not a DryEngine: what every live path hands the runner."""

    def __init__(self):
        self.seen = []

    async def execute_with_retry(self, payload, return_meta=False, trace_id=None, **k):
        self.seen.append(payload["action_type"])
        return {"state": "COMPLETED", "result": "ok"}


def test_a_fixture_reply_is_used_and_still_marked():
    e = DryEngine()
    e.use_fixtures({"github_status": _STATUS_FIXTURE})
    out = _run(e, {"action_type": "github_status"}, meta=False)
    check(_STATUS_FIXTURE in out, f"the declared reply reaches the model: {out[:60]!r}")
    check(out.startswith("[dry run fixture"),
          "and is marked as a fixture, never this machine's data")
    other = _run(e, {"action_type": "tv_power"}, meta=False)
    check("[dry run]" in other, "a tool without a fixture keeps the generic reply")
    e.reset()
    check(e.fixtures == {} and e.confirmed == [],
          "reset clears the fixtures and the confirmed list too (no task leaks)")


def test_the_dry_authorizer_refuses_a_live_engine():
    raised = False
    try:
        _ar.make_dry_authorizer(_registry(), _LiveEngine())
    except TypeError:
        raised = True
    check(raised, "make_dry_authorizer will not be built for a non-DryEngine")


def _find_commit():
    # agent_core runs only RESIDENT tools; git-03's shelf preloads github_status
    # and nothing else, and on a full shelf a plain search only NAMES the rest
    # ("Also available to load: ..."). The model's route is "select:<name>".
    return _call("search_tools", cid="q1", query="select:github_commit")


# (presence, tool_set, the CONFIRM call). Away, the shelf hides a CONFIRM tool
# the model goes LOOKING for (by design), so the away case is a CONFIRM tool in
# the WIRED set - the one that used to be parked.
_CONFIRM_CASES = (
    ("at_desk", "files", [_find_commit(), _call("github_commit", message="plants")],
     "github_commit"),
    ("unknown", "authoring",
     [_call("workspace_write", path=r"F:\work\a.txt", content="x")], "workspace_write"),
)


def test_a_confirm_tool_counts_in_dry_mode_without_blocking():
    reg, confirms = _registry(), _SpyConfirms()
    for presence, tool_set, turns, tool in _CONFIRM_CASES:
        e = DryEngine()
        parked = []
        orig = _ar.agent_yield.park_for_approval

        async def _park(*a, **k):
            parked.append(1)
            return await orig(*a, **k)
        _ar.agent_yield.park_for_approval = _park
        t0 = time.monotonic()
        try:
            asyncio.run(_ar.run_agent_command(
                "commit these changes for me", e, registry=reg, tool_set=tool_set,
                send=_no_hud, presence=presence, confirms=confirms,
                call_model=_script(*turns)))
        finally:
            _ar.agent_yield.park_for_approval = orig
        took = time.monotonic() - t0
        check(tool in e.tools_called(),
              f"{presence}: the CONFIRM tool the model named is recorded "
              f"({e.tools_called()})")
        check(e.confirmed == [tool],
              f"{presence}: and listed as approved unasked ({e.confirmed})")
        check(took < 5.0, f"{presence}: with no 120 s wait ({took:.2f}s)")
        check(parked == [], f"{presence}: nothing parked, no phone ping")
    check(confirms.asked == 0, f"nobody was asked ({confirms.asked})")


def test_a_dry_run_still_refuses_a_malformed_confirm_call():
    """`allow_confirm` lifts the wait, not the checks."""
    e = DryEngine()
    asyncio.run(_ar.run_agent_command(
        "commit", e, registry=_registry(), tool_set="files", send=_no_hud,
        presence="at_desk",
        call_model=_script(_find_commit(), _call("github_commit", message="a | b"))))
    check("github_commit" not in e.tools_called() and e.confirmed == [],
          f"the pipe-in-message precondition still refuses it ({e.tools_called()})")


def test_a_live_engine_still_asks_and_never_auto_approves():
    eng, confirms = _LiveEngine(), _SpyConfirms()
    res = asyncio.run(_ar.run_agent_command(
        "commit these changes for me", eng, registry=_registry(), tool_set="files",
        send=_no_hud, presence="at_desk", confirms=confirms, confirm_timeout=0.05,
        call_model=_script(_find_commit(), *[_call("github_commit", message="x")] * 3)))
    check(confirms.asked >= 1, f"the live desk path asked the owner ({confirms.asked})")
    check("github_commit" not in eng.seen,
          f"and nothing ran unapproved ({eng.seen}, stop={res.stop_reason})")


def test_fixtures_and_dry_approval_live_only_behind_the_dryengine():
    src = (HERE / "run_evals.py").read_text(encoding="utf-8")
    live = src.split("def score_live")[1].split("def summarise")[0]
    check("dry_replies" not in live and "fixture" not in live,
          "score_live never reads the dry fixtures")
    runner = (HERE / "modules" / "agent_runner.py").read_text(encoding="utf-8")
    body = runner.split("async def run_agent_command")[1]
    check("dry = isinstance(engine, DryEngine)" in body
          and body.count("make_dry_authorizer(") == 1,
          "the runner picks the dry authorizer on the engine's type, in one place")


def test_git03_scores_through_its_fixture():
    """The two-step git-03 shape through the REAL score_dry, model faked: read
    the status, see something to commit, commit it."""
    import functools
    import run_evals
    task = next(t for t in run_evals.load_tasks() if t["id"] == "git-03")
    check("github_status" in (task.get("dry_replies") or {}),
          "git-03 declares a github_status fixture in the eval set")
    saw = {}

    # The real route on the post-f450bde shelf: its one free slot is preloaded
    # with github_commit, so reading the status first means swapping it in with
    # select:, then swapping github_commit back (the shelf evicts the older one).
    def model(messages, tools, **k):
        results = [m for m in messages if m.get("role") == "tool"]
        if not results:
            return _call("search_tools", cid="q0", query="select:github_status")
        if len(results) == 1:
            return _call("github_status", cid="s1")
        if len(results) == 2:
            saw["status"] = str(results[-1].get("content"))
            if "todo.md" in saw["status"]:
                return _call("search_tools", cid="q1", query="select:github_commit")
            return ToolTurn(ok=True, text="What should I commit?", provider="fake")
        if len(results) == 3:
            return _call("github_commit", cid="c1", message="Add plant reminder")
        return ToolTurn(ok=True, text="Committed.", provider="fake")

    orig = run_evals.__dict__.get("agent_runner")
    real = _ar.run_agent_command
    _ar.run_agent_command = functools.partial(real, registry=_registry(), call_model=model)
    t0 = time.monotonic()
    try:
        summary = run_evals.score_dry([task])
    finally:
        _ar.run_agent_command = real
    took = time.monotonic() - t0
    check("todo.md" in saw.get("status", ""), "the model read the fixture, not 'no data'")
    check(summary["found"] == 1 and summary["tasks"] == 1,
          f"git-03 scores as a hit ({summary['found']}/{summary['tasks']})")
    check(took < 5.0, f"without waiting on a confirm prompt ({took:.2f}s)")
    del orig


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
