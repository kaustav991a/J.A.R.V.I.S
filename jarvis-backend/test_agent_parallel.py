"""Harness: WP-2.10 - parallel execution for the safe tool subset.

Fake tools, fake model, zero network. Sleeps are 0.4 s (three of them serial
would be 1.2 s), so the "finishes in < 1.5x one call" assertion stays meaningful.
"""
import modules.utf8_stdout  # noqa: F401

import asyncio
import dataclasses
import sys
import time
import traceback

from modules import agent_core as ac
from modules import agent_tools as at
from modules.agent_core import ToolFailure
from modules.tool_calls import ToolCall, ToolTurn

SLEEP = 0.4
SAFE = {"fetch_a", "fetch_b", "fetch_c"}
TOOLS = [{"name": n, "description": n,
          "input_schema": {"type": "object", "properties": {}}}
         for n in ("fetch_a", "fetch_b", "fetch_c", "write_x")]

passed = 0
total = 0


def check(cond, label):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"PASS  {label}")
    else:
        print(f"FAIL  {label}")


def _turns(*calls_per_turn):
    seq = []
    for i, names in enumerate(calls_per_turn):
        seq.append(ToolTurn(ok=True, text=None, provider="fake", model="fake",
                            tool_calls=[ToolCall(id=f"t{i}-{j}", name=n, arguments={})
                                        for j, n in enumerate(names)]))
    seq.append(ToolTurn(ok=True, text="done", tool_calls=[], provider="fake",
                        model="fake"))

    def call_model(messages, tools, **kw):
        return seq.pop(0)
    return call_model


def _tool_msgs(res):
    return [m for m in res.messages if m.get("role") == "tool"
            or (isinstance(m.get("content"), list)
                and any(isinstance(b, dict) and b.get("type") == "tool_result"
                        for b in m["content"]))]


def _result_ids(res):
    ids = []
    for m in res.messages:
        if m.get("role") == "tool":
            ids.append(m.get("tool_call_id"))
        elif isinstance(m.get("content"), list):
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    ids.append(b.get("tool_use_id"))
    return ids


def _run(names, execute, **kw):
    kw.setdefault("parallel_safe_tools", SAFE)
    return asyncio.run(ac.run_agent_loop("go", TOOLS, execute,
                                         call_model=_turns(names), **kw))


def _make_execute(log, behaviours=None, sleep=SLEEP):
    behaviours = behaviours or {}

    async def execute(call):
        log.append(("start", call.name, time.monotonic()))
        b = behaviours.get(call.name)
        if b == "fail":
            await asyncio.sleep(0.05)
            raise ToolFailure(f"{call.name} exploded")
        await asyncio.sleep(b if isinstance(b, float) else sleep)
        log.append(("end", call.name, time.monotonic()))
        return f"result-{call.name}"
    return execute


def test_three_fetches_overlap_in_order():
    log = []
    t0 = time.monotonic()
    res = _run(["fetch_a", "fetch_b", "fetch_c"], _make_execute(log))
    dt = time.monotonic() - t0
    check(res.ok and res.stop_reason == ac.ANSWERED, "run answers")
    check(dt < SLEEP * 1.5, f"three {SLEEP}s fetches finish in < {SLEEP*1.5:.2f}s ({dt:.2f}s)")
    check([r.name for r in res.tool_runs] == ["fetch_a", "fetch_b", "fetch_c"],
          "runs recorded in call order")
    check(_result_ids(res) == ["t0-0", "t0-1", "t0-2"], "results appended in call order")


def test_unsafe_call_splits_the_batch():
    log = []
    res = _run(["fetch_a", "fetch_b", "write_x", "fetch_c"], _make_execute(log))
    starts = [(k, n) for k, n, _ in log]
    # a+b overlap (both start before either ends); write_x starts only after both ended
    check(starts[:2] == [("start", "fetch_a"), ("start", "fetch_b")],
          "first run of safe calls starts together")
    idx = {e: i for i, e in enumerate(starts)}
    check(idx[("start", "write_x")] > idx[("end", "fetch_a")]
          and idx[("start", "write_x")] > idx[("end", "fetch_b")],
          "unsafe call waits for the batch before it")
    check(idx[("start", "fetch_c")] > idx[("end", "write_x")],
          "safe call after the unsafe one does not join the earlier batch")
    check(_result_ids(res) == ["t0-0", "t0-1", "t0-2", "t0-3"], "order preserved across split")


def test_confirm_tier_never_batched():
    log = []

    def authorize(call):
        return ac.Decision(True)
    # fetch_b is NOT in the safe set (as a CONFIRM-tier tool would not be)
    res = _run(["fetch_a", "fetch_b", "fetch_c"], _make_execute(log),
               parallel_safe_tools={"fetch_a", "fetch_c"}, authorize=authorize)
    starts = [(k, n) for k, n, _ in log]
    idx = {e: i for i, e in enumerate(starts)}
    check(idx[("start", "fetch_b")] > idx[("end", "fetch_a")]
          and idx[("start", "fetch_c")] > idx[("end", "fetch_b")],
          "non-safe middle call runs alone, safe neighbours not merged")
    check(res.ok, "run still answers")


def test_denied_call_splits_and_keeps_order():
    log = []

    def authorize(call):
        return ac.Decision(call.name != "fetch_b", "no b")
    res = _run(["fetch_a", "fetch_b", "fetch_c"], _make_execute(log), authorize=authorize)
    check(_result_ids(res) == ["t0-0", "t0-1", "t0-2"], "denied call keeps its slot in order")
    check([r.denied for r in res.tool_runs] == [False, True, False], "denial recorded for b only")


def test_one_failure_does_not_cancel_siblings():
    log = []
    res = _run(["fetch_a", "fetch_b", "fetch_c"],
               _make_execute(log, {"fetch_b": "fail"}))
    ends = {n for k, n, _ in log if k == "end"}
    check(ends == {"fetch_a", "fetch_c"}, "siblings ran to completion")
    check([r.ok for r in res.tool_runs] == [True, False, True], "only b recorded as failed")
    msgs = repr(res.messages)
    check("fetch_b exploded" in msgs and "ERROR" in msgs,
          "failure reported as that call's tool-result error")
    check(res.ok, "run continues and answers")


def test_timeout_hits_only_that_call():
    log = []
    limits = ac.AgentLimits(parallel_tool_timeout_s=0.2)
    res = _run(["fetch_a", "fetch_b", "fetch_c"],
               _make_execute(log, {"fetch_b": 5.0}, sleep=0.05), limits=limits)
    check([r.ok for r in res.tool_runs] == [True, False, True], "only the slow call fails")
    check("timed out" in (res.tool_runs[1].error or ""), "timeout named in the error")
    check(res.tool_runs[0].output == "result-fetch_a" and res.tool_runs[2].output == "result-fetch_c",
          "siblings keep their results")


def test_single_safe_call_is_serial():
    log = []
    lock = asyncio.Lock()
    res = _run(["fetch_a"], _make_execute(log, sleep=0.05), lock=lock)
    check(res.ok and [r.name for r in res.tool_runs] == ["fetch_a"]
          and res.tool_runs[0].output == "result-fetch_a", "single call behaves as serial")


def test_registry_audit():
    reg = at.build_default_registry(lambda atype: at.AUTO)
    entries = [reg.get(n) for n in reg.names()] if hasattr(reg, "names") else None
    if entries is None:
        entries = list(reg._tools.values())
    flagged = [e for e in entries if e.parallel_safe]
    check(len(flagged) >= 1, "at least one tool is parallel_safe")
    check(all(e.tier == at.AUTO for e in flagged), "every parallel_safe entry is AUTO")
    check(at.ToolEntry.__dataclass_fields__["parallel_safe"].default is False,
          "default is False")
    check(not any(e.name in ("web_browse", "workspace_write", "gmail_send",
                             "remember_fact", "os_control") for e in flagged),
          "stateful/writing tools are not flagged")
    # CONFIRM tier: registration refuses the flag outright, and a re-tier drops it
    creg = at.ToolRegistry(lambda atype: at.CONFIRM)
    ce = creg.register("x", "d", {"type": "object", "properties": {}},
                       action_type="x", parallel_safe=True)
    check(ce.tier == at.CONFIRM and ce.parallel_safe is False,
          "CONFIRM-tier tool registered parallel_safe is downgraded to False")
    tier = {"v": at.AUTO}
    rreg = at.ToolRegistry(lambda atype: tier["v"])
    rreg.register("y", "d", {"type": "object", "properties": {}}, parallel_safe=True)
    tier["v"] = at.CONFIRM
    rreg.refresh_tiers()
    check(not rreg.get("y").parallel_safe, "re-tier to CONFIRM clears parallel_safe")
    creg2 = at.build_default_registry(lambda atype: at.CONFIRM)
    check(not any(e.parallel_safe for e in creg2._tools.values()),
          "no CONFIRM-tier entry is parallel_safe")
    check(dataclasses.is_dataclass(at.ToolEntry), "ToolEntry still a dataclass")


def main():
    for fn in (test_three_fetches_overlap_in_order, test_unsafe_call_splits_the_batch,
               test_confirm_tier_never_batched, test_denied_call_splits_and_keeps_order,
               test_one_failure_does_not_cancel_siblings, test_timeout_hits_only_that_call,
               test_single_safe_call_is_serial, test_registry_audit):
        try:
            fn()
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stdout)
            check(False, f"{fn.__name__} raised")


if __name__ == "__main__":
    try:
        main()
    except BaseException:  # noqa: BLE001
        traceback.print_exc(file=sys.stdout)
        check(False, "harness crashed")
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
