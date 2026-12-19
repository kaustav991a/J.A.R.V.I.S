r"""run_evals.py — the eval set, in the two modes that answer different questions.

Roadmap §6.8.4 (Phase 4). ~40 real requests, each with the tool (or tools) that
should serve it. Run it after any change to a description, an alias or the
ranking, and the number moves or it does not.

    venv\Scripts\python.exe run_evals.py            # retrieval, offline, harmless
    venv\Scripts\python.exe run_evals.py --live     # ⚠ REAL actions on THIS machine
    venv\Scripts\python.exe run_evals.py --metrics  # what the live runs recorded

⚠ `--live` IS NOT A SIMULATION. It drives a real `ActionEngine`, so the tasks
close applications, lock the screen, read the inbox and spend the search key on
whatever desk it runs from. It prompts for confirmation now, and refuses
outright when there is no console to confirm on. Do not run it while you are
using the computer.

TWO MODES, AND THE DIFFERENCE IS THE POINT
------------------------------------------
**Offline (default)** measures the RETRIEVAL layer: given the request in plain
words, does `search_tools` surface the right tool at all? No model, no network,
no cost, deterministic — so it belongs in the suite and it fails a regression
the moment a rename or a reworded description breaks findability. It cannot tell
you whether the model then CHOOSES that tool.

**Live (`--live`)** measures the whole loop against real Groq: it runs each task
and records which tools were actually called. That is the honest end-to-end
number, and it costs rate limit and minutes, so it is not in the suite.

Neither is a substitute for the other, and quoting one as the other is how a
project ends up believing its agent is better than it is.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TASKS = HERE / "evals" / "agent_tasks.jsonl"

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def load_tasks(path: Path = TASKS) -> list:
    tasks = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            tasks.append(json.loads(line))
    return tasks


# ── offline: does the catalogue SURFACE the right tool? ─────────────────────

def score_retrieval(tasks: list, top_n: int = 3) -> dict:
    """For each task, search the shelf and see where the expected tool lands.

    `top_n` is 3 because that is `MAX_RESULTS` — a tool ranked fourth is found
    by the search and then not loaded, which for the model is the same as not
    being found at all.
    """
    from agent_tier_fixture import tier_lookup
    from modules.agent_search import ToolShelf
    from modules.agent_tools import build_default_registry

    registry = build_default_registry(tier_lookup())
    results = []
    for task in tasks:
        # A task marked `confirm` needs an attended run to be offered at all —
        # scoring it against an unattended shelf would count a correct refusal
        # as a miss.
        # The base set is EXCLUDED from search candidates (a resident tool is
        # not something to find), so the placeholder must be one no task
        # expects — scoring against `system_status` as the base counted a
        # correct answer as a miss, which is the eval measuring itself.
        shelf = ToolShelf(registry, base=["read_screen"],
                          allow_confirm=bool(task.get("confirm")))
        hits = [h.name for h in shelf.search(task["prompt"])]
        expected = set(task["expect"])
        rank = next((i for i, name in enumerate(hits) if name in expected), None)
        results.append({
            "id": task["id"], "category": task.get("category", "?"),
            "hit": rank is not None, "loaded": rank is not None and rank < top_n,
            "rank": rank, "top": hits[:3], "expect": task["expect"],
        })
    return summarise(results, "retrieval")


# A prompt whose subject was named in an EARLIER turn. `that file`, `that
# thread`, `the latest one`. Deliberately narrow: it matches a demonstrative
# attached to a noun, not the word "that" as a conjunction ("tell me that it
# worked"), and not "remember that i prefer tea", which is self-contained.
_FOLLOW_UP_RE = re.compile(
    r"\b(that|those|this)\s+(file|thread|one|report|config|email|message|note|"
    r"document|folder|page|link|song|video|task)\b"
    r"|\bthe\s+latest\s+one\b|\bthe\s+same\s+one\b|\bit\s+again\b",
    re.IGNORECASE,
)


def _refers_to_earlier_turn(prompt: str) -> bool:
    return bool(_FOLLOW_UP_RE.search(str(prompt or "")))


# ── live: does the MODEL choose it, and does the run finish? ────────────────

# Tasks whose ACTION this machine is not permitted to take. Not a failure of
# tool selection - the model may well pick the right tool - so they are reported
# as SKIPPED with a reason rather than scored either way. Counting a forbidden
# action as a miss would understate the agent; counting it as a hit would
# overstate it; leaving it out silently would be the worst of the three.
def forbidden_tasks(tasks: list, exclude: set) -> dict:
    """Map task prompt -> why it will not be run here."""
    out = {}
    try:
        from modules.lock_policy import never_lock
        locked_out = never_lock()
    except Exception:  # noqa: BLE001
        locked_out = False
    for t in tasks:
        expect = t.get("expect") or t.get("expected") or []
        expect = [expect] if isinstance(expect, str) else list(expect)
        prompt = str(t.get("prompt", ""))
        low = prompt.lower()
        # NOT skipped for being CONFIRM-tier. That was added here on
        # 2026-09-05 and removed the same hour: `score_live` already passes
        # `presence="at_desk"` for any task carrying `confirm: true`, so the
        # tool IS visible to those runs. The skip would have silently dropped
        # three runnable tasks from the denominator on the strength of a
        # diagnosis that was never checked against the caller.
        if locked_out and ("lock" in low or "os_control" in expect):
            # He set JARVIS_NEVER_LOCK after being locked out of his own desk
            # while away from home. An eval must not do the one thing the
            # machine has been told never to do, and the interlock would refuse
            # it anyway - which would score as a miss for a correct choice.
            out[prompt] = "JARVIS_NEVER_LOCK is set - this desk may not lock"
            continue
        hit = [e for e in expect if e in exclude]
        if hit:
            out[prompt] = f"excluded by --exclude ({', '.join(hit)})"
    return out


def score_dry(tasks: list, limit: int | None = None,
              exclude: set | None = None) -> dict:
    """The same measurement as `score_live`, with nothing executed.

    Tool SELECTION is decided when the model names a tool. Everything after that
    - opening Notepad, reaching for the TV, spending the search key - is the
    action layer doing its job, and none of it is the number row 2.1 asks for.
    `DryEngine` records the call and returns a plausible "[dry run]" reply, so
    the model keeps moving and the desk is untouched.

    This is the one to run unattended. `--live` remains the end-to-end number and
    remains something to do with a person at the desk.
    """
    import asyncio

    from modules import agent_runner
    from modules.dry_engine import DryEngine

    engine = DryEngine()
    results = []
    skipped = forbidden_tasks(tasks, exclude or set())
    if skipped:
        print(f"Skipping {len(skipped)} task(s): ")
        for prompt, why in skipped.items():
            print(f"  - {prompt[:52]!r}: {why}")
        print()
        tasks = [t for t in tasks if str(t.get("prompt", "")) not in skipped]

    async def send(_payload):
        return None

    for task in tasks[:limit]:
        engine.reset()
        # Declared per task in the eval set and carried ONLY by the DryEngine:
        # `score_live` never reads `dry_replies`, so a live run sees real data.
        engine.use_fixtures(task.get("dry_replies"))
        # A CONFIRM-tier call is approved without waiting: run_agent_command
        # gives a DryEngine `make_dry_authorizer`, never the desk's 120 s prompt
        # or the away path's park-and-ping.
        asyncio.run(agent_runner.run_agent_command(
            task["prompt"], engine, tool_set="files", send=send,
            presence="at_desk" if task.get("confirm") else "unknown"))
        called = engine.tools_called()
        confirmed = list(engine.confirmed)
        expect = task.get("expect") or []
        expect = [expect] if isinstance(expect, str) else list(expect)
        hit = any(e in called for e in expect)
        # Naming NO tool is not naming the WRONG one.
        #
        # Measured 2026-09-05: with Groq returning 400s on tool-call validation
        # and every Gemini key rate-limited, six of eight "misses" came back
        # `called=[]` - the model never got as far as choosing. Counting those as
        # selection failures measures the provider weather and reports it as the
        # agent's judgement. On the tasks where it did get to choose the score
        # was 15 of 17, which is the number row 2.1 is actually asking for.
        no_call = not called
        # `category`, `loaded` and `needs_context` are what `summarise` reads.
        # Leaving them out crashed the run AFTER all thirty-seven tasks had been
        # scored - the whole measurement done and then thrown away on a KeyError
        # in the reporting. `loaded` means the expected tool was actually used,
        # which for a dry run is the same fact as `hit`.
        results.append({"id": task.get("id"), "prompt": task["prompt"],
                        "expect": expect, "called": called,
                        "confirmed": confirmed,
                        "hit": hit, "loaded": hit, "no_call": no_call,
                        "category": task.get("category", "uncategorised"),
                        "needs_context": _refers_to_earlier_turn(task["prompt"]),
                        "follow_up": _refers_to_earlier_turn(task["prompt"])})
        mark = "-" if no_call else ("\u2713" if hit else "\u2717")
        note = "   (no tool named - provider, not choice)" if no_call else ""
        if confirmed:
            note += f"   (CONFIRM approved unasked, dry: {confirmed})"
        print(f"  {str(task.get('id')):12} {mark} called={called}{note}")
    chose = [r for r in results if not r["no_call"]]
    print(f"\n  Of {len(results)} task(s), the model named a tool in "
          f"{len(chose)}; {sum(1 for r in chose if r['hit'])} of those were the "
          f"expected one.")
    return summarise(results, "dry")


def score_live(tasks: list, limit: int | None = None,
               exclude: set | None = None) -> dict:
    """Run each task through the real loop and record the tools it called.

    Needs the real provider chain and a real `ActionEngine`, so it is deliberately
    not importable from the suite.
    """
    import asyncio

    from action_engine import ActionEngine
    from modules import agent_runner

    engine = ActionEngine()
    results = []
    skipped = forbidden_tasks(tasks, exclude or set())
    if skipped:
        print(f"Skipping {len(skipped)} task(s) this desk may not run:")
        for prompt, why in skipped.items():
            print(f"  - {prompt[:52]!r}: {why}")
        print()
        tasks = [t for t in tasks if str(t.get("prompt", "")) not in skipped]

    async def send(_payload):
        return None

    for task in tasks[:limit]:
        result = asyncio.run(agent_runner.run_agent_command(
            task["prompt"], engine, tool_set="files", send=send,
            presence="at_desk" if task.get("confirm") else "unknown"))
        # Five of the forty prompts are FOLLOW-UPS — "read me the latest one in
        # full", "reply to that thread", "change the timeout in that config
        # file". They are run here as standalone prompts with no prior
        # conversation, so nothing has ever established what "that file" IS.
        # Scoring them as misses blames the model for a question the harness
        # asked without its antecedent, and drags the reported accuracy down by
        # 12.5% before the model has done anything wrong.
        #
        # They are reported separately rather than deleted: a follow-up IS a
        # real thing users say, and wiring the eval to seed the prior turn is
        # the actual fix. Until then the number should not pretend otherwise.
        needs_context = _refers_to_earlier_turn(task["prompt"])

        # What the run ACTUALLY called, read from its own audit trail.
        #
        # This used to build a `called` list from a `watch(kind, data)` callback
        # that was defined and then never passed — `run_agent_command` takes no
        # event-callback parameter at all, so it could not have been. `called`
        # was therefore always empty and EVERY live task scored ✗, whatever the
        # model did. The 40/40 this project quotes is the RETRIEVAL eval; the
        # live number has never actually been measured.
        #
        # `tool_runs` is better than an event hook anyway: it is the loop's own
        # record of what executed, not a side channel that can drift from it.
        runs = list(getattr(result, "tool_runs", None) or [])
        called = [r.name for r in runs]
        # A DENIED call still means the model chose the right tool — governance
        # refusing it is a separate question from findability, and conflating the
        # two would score the loop down for working as designed.
        chosen = [r.name for r in runs if not getattr(r, "denied", False)]
        expected = set(task["expect"])
        hit = bool(expected & set(called))
        results.append({
            "id": task["id"], "category": task.get("category", "?"),
            "hit": hit, "loaded": hit,
            "rank": None, "top": called[:3], "expect": task["expect"],
            "ok": bool(result.ok), "stop": result.stop_reason,
            "denied": [r.name for r in runs if getattr(r, "denied", False)],
            "needs_context": needs_context,
        })
        mark = "✓" if hit else ("–" if needs_context else "✗")
        denied = [r.name for r in runs if getattr(r, "denied", False)]
        note = f" (denied: {denied})" if denied else ""
        print(f"  {task['id']:12} {mark} called={called}{note}", flush=True)
        if not called and not chosen:
            print(f"    ↳ no tool ran at all — stop_reason={result.stop_reason}",
                  flush=True)
    return summarise(results, "live")


def summarise(results: list, mode: str) -> dict:
    # A follow-up prompt run without its antecedent is unanswerable, not failed.
    # It is excluded from the SCORE and counted on its own line, so the headline
    # number measures the model rather than the harness. Offline retrieval sets
    # no such flag, so its arithmetic is unchanged.
    scored = [r for r in results if not r.get("needs_context")]
    unscorable = [r for r in results if r.get("needs_context")]

    by_category: dict = {}
    for row in scored:
        agg = by_category.setdefault(row["category"], {"n": 0, "loaded": 0})
        agg["n"] += 1
        agg["loaded"] += 1 if row["loaded"] else 0
    return {
        "mode": mode,
        "tasks": len(scored),
        "found": sum(1 for r in scored if r["hit"]),
        "loaded": sum(1 for r in scored if r["loaded"]),
        "accuracy": round(sum(1 for r in scored if r["loaded"]) / len(scored), 3)
        if scored else None,
        "misses": [r for r in scored if not r["loaded"]],
        "unscorable": unscorable,
        "by_category": by_category,
    }


def report(summary: dict) -> int:
    print(f"\n{summary['mode']}: {summary['loaded']}/{summary['tasks']} "
          f"({summary['accuracy']:.0%})")
    for category, agg in sorted(summary["by_category"].items()):
        mark = "" if agg["loaded"] == agg["n"] else "   <-- "
        print(f"  {category:10} {agg['loaded']}/{agg['n']}{mark}")
    if summary.get("unscorable"):
        print(f"\nNOT SCORED — {len(summary['unscorable'])} follow-up prompt(s) run "
              f"without the turn they refer back to:")
        for row in summary["unscorable"]:
            print(f"  {row['id']:12} expected {row['expect']}, got {row['top']}")
        print("  (unanswerable standalone — seed the prior turn to score these)")
    if summary["misses"]:
        print("\nMISSES — each one is a description, an alias or a ranking bug:")
        for miss in summary["misses"]:
            where = "not found at all" if miss["rank"] is None \
                else f"ranked {miss['rank'] + 1}"
            print(f"  {miss['id']:12} expected {miss['expect']}, {where}; "
                  f"got {miss['top']}")
    return 0 if not summary["misses"] else 1


def main(argv: list) -> int:
    tasks = load_tasks()
    if "--metrics" in argv:
        from modules import agent_metrics
        print(agent_metrics.format_summary(
            agent_metrics.summarise(agent_metrics.load_runs())))
        return 0
    exclude = set()
    for i, a in enumerate(argv):
        if a == "--exclude" and i + 1 < len(argv):
            exclude = {x.strip() for x in argv[i + 1].split(",") if x.strip()}
    if "--dry" in argv:
        print(f"Scoring {len(tasks)} tasks with a DRY engine - the model chooses "
              f"tools, nothing executes.\n")
        return report(score_dry(tasks, exclude=exclude))
    if "--live" in argv:
        # `--live` drives a REAL ActionEngine, so the tasks do not simulate
        # anything: they close apps, lock the screen, read the inbox and spend
        # the search key, on whatever machine this is run on. Learned by running
        # it on Kaustav's desk mid-session — it shut his browser and locked him
        # out while he was working, and the only warning was about rate limit.
        #
        # The eval is still worth running. It just must not be a surprise, and
        # it must not run unattended: the actions land on the desk of whoever
        # happens to be sitting there.
        print(f"\n{'!' * 68}")
        print("  --live drives the REAL ActionEngine on THIS machine.")
        print("  These tasks genuinely close applications, lock the screen,")
        print("  read your inbox, and spend your search-API quota.")
        print("  Writes are refused unattended, so nothing is deleted — but")
        print("  do not run this while you are using the computer.")
        print(f"{'!' * 68}\n")
        if "--yes" not in argv:
            try:
                reply = input("Type 'live' to continue, anything else aborts: ")
            except EOFError:
                # No console (CI, a pipe, a background shell). Refuse rather
                # than assume consent — an unattended yes is how this went wrong.
                print("No console to confirm on — aborting. Pass --yes if you "
                      "are certain and nobody is at the machine.")
                return 2
            if reply.strip().lower() != "live":
                print("Aborted. Nothing was run.")
                return 2
        print(f"Running {len(tasks)} tasks against the REAL model — this costs "
              f"rate limit and minutes.\n")
        return report(score_live(tasks, exclude=exclude))
    return report(score_retrieval(tasks))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
