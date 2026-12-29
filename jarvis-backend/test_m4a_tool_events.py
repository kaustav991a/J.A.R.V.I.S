import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_m4a_tool_events.py - what a tool tells the HUD, and what it never does; two doors that said too much (M4A).

WHY THIS EXISTS
---------------
The HUD has had tool cards since phase 2 and nothing ever filled them: tool.start had one
publisher with no caller, and that one sent the arguments along, whole. Every "executing" frame
of the desk carried the action with its target: the message to a person, the path, the search.
GET /api/tasks answered with titles and results behind a lock, and /health of the cloud, which
anybody can read, told the time zone and the days on which nobody is at home.

The real worker, the real event bus, the real tools' reports and main.py's own route. The
engine, the model and Figma are not real. No network, no .env, and no row in logs/.

Run: venv\\Scripts\\python.exe test_m4a_tool_events.py
"""
import ast
import asyncio
import contextlib
import json
import sys
import threading
import time
import traceback
import types

import test_m4a_worker as w                  # first: it isolates .env and logs/
from modules import absence_lock, contracts, controllers, event_bus, soft_lock
from modules.contracts import Ev, Priority, Source, make_event

try:
    from modules import tool_events
except ImportError:                          # 87aaff5
    tool_events = None

with contextlib.redirect_stdout(w.io.StringIO()):         # it prints a code
    import gesture_daemon

q = w.q
MAIN = ast.parse((w.HERE / "main.py").read_text(encoding="utf-8"))
PROGRESS = getattr(Ev, "TOOL_PROGRESS", None)
CARDS = (Ev.TOOL_START, PROGRESS, Ev.TOOL_RESULT)
ALLOWED = {"trace_id", "task_id", "tool", "tool_name", "step_index", "step_total", "label", "stage", "percent", "status",
           "elapsed_ms", "summary", "ok", "verified", "denied", "error", "duration_ms"}
SECRETS = ("figd_not_real_1", "sk-not-real-2", "I am late", "mousumi", "C:/Users/him/diary.txt", "dear bank", "found: his mail")
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}", file=sys.__stdout__)


class Bus:
    def __init__(self):
        self.events = []

    def publish(self, evt):
        self.events.append((time.monotonic(), evt))

    publish_threadsafe = publish

    def of(self, *types_):
        return [e.payload for _, e in self.events if e.type in types_ and e.payload.get("kind") != "task_done"]


@contextlib.contextmanager
def heard():
    bus, real = Bus(), event_bus.get_bus
    event_bus.get_bus = lambda: bus
    try:
        yield bus
    finally:
        event_bus.get_bus = real


def private(payloads):
    text = json.dumps([p if isinstance(p, dict) else p.model_dump() for p in payloads], default=str)
    return [s for s in SECRETS if s.lower() in text.lower()]


# ── the contract ────────────────────────────────────────────────────────────
def t_the_contract():
    check(PROGRESS is not None and PROGRESS.value == "tool.progress", "there is a tool.progress")
    check(PROGRESS not in event_bus.STIMULUS_TYPES and PROGRESS not in contracts.COALESCED, "it wakes nobody, and is not coalesced")
    check(contracts.COALESCED == {Ev.GESTURE_CURSOR, Ev.VOICE_LEVEL, Ev.SPEECH_LEVEL, Ev.VISION_DETECTIONS, Ev.SYS_TELEMETRY},
          "COALESCED is what it was")
    body = getattr(contracts, "ToolProgressPayload", None)
    if body is None:
        return check(False, "it has a payload of its own")
    bus = Bus()
    tool_events.ToolFeed("web_search", bus=bus).start()
    good = bus.of(Ev.TOOL_START)[0]
    check(body(**good).tool == "web_search", "what the feed sends is one of these")
    for extra in ("arguments", "target", "evidence", "user"):
        try:
            body(**good, **{extra: "x"})
            refused = False
        except ValueError:
            refused = True
        check(refused, f"a payload with {extra!r} is refused")
    check(set(contracts.ToolResultPayload.model_fields) <= ALLOWED, f"nothing else has a place in it ({set(contracts.ToolResultPayload.model_fields) - ALLOWED})")


def t_two_a_second():
    if tool_events is None:
        return check(False, "tool.progress is held back at the source")
    bus, now = Bus(), [100.0]
    feed = tool_events.ToolFeed("run_autopilot", task_id="t1", step=2, steps=3, bus=bus, clock=lambda: now[0]).start()
    for i in range(1000):                             # ten seconds of a tool that talks all the time
        now[0] += 0.01
        feed.progress("writing the code", i / 10)
    n = len(bus.of(PROGRESS))
    check(18 <= n <= 20, f"ten seconds, a thousand reports: two a second ({n})")
    last = bus.of(PROGRESS)[-1]
    check(last["percent"] >= 97 and last["step_index"] == 2 and last["step_total"] == 3 and last["task_id"] == "t1",
          f"the newest state, not the oldest ({last})")
    feed.progress("checking the code", 99.5)          # held back
    feed.result("done")
    now[0] += 5
    check(feed.progress("working") is False and [e.type for _, e in bus.events[-1:]] == [Ev.TOOL_RESULT], "the result always comes, and it is the last")
    feed.result("failed")
    check(len(bus.of(Ev.TOOL_RESULT)) == 1 and bus.of(Ev.TOOL_RESULT)[0]["ok"] is True, "once")
    check(all(e.priority == Priority.AMBIENT and e.source == Source.TOOL for _, e in bus.events), "to be seen, not to be said")

    bus = Bus()
    feed = tool_events.ToolFeed("web_search", bus=bus).start()
    t0 = time.monotonic()

    def talk():
        while time.monotonic() - t0 < 1.2:
            feed.progress("working")
            time.sleep(0.001)
    threads = [threading.Thread(target=talk) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check(len(bus.of(PROGRESS)) == 2, f"six threads at once: the same ({len(bus.of(PROGRESS))})")
    two = Bus()
    feeds = [tool_events.ToolFeed(n, bus=two, gap_s=0).start() for n in ("web_search", "check_email")]
    [f.progress() for f in feeds]
    check(len(two.of(PROGRESS)) == 2 and len({p["trace_id"] for p in two.of(PROGRESS)}) == 2, "two tools have a card each")


def t_only_words_from_the_list():
    if tool_events is None:
        return check(False, "a stage is one of a list")
    bus = Bus()
    feed = tool_events.ToolFeed("Send to mousumi: I am late", bus=bus, gap_s=0).start()
    feed.progress("dear bank, figd_not_real_1", 400)
    feed.result("failed")
    check(private(bus.of(*CARDS)) == [] and bus.of(PROGRESS)[0]["percent"] == 100, f"a stage or a name that is none of ours ({private(bus.of(*CARDS))})")
    check(bus.of(Ev.TOOL_START)[0]["tool"] == "unknown", "a name a model made up")

    class Closed:
        def publish_threadsafe(self, evt):
            raise RuntimeError("closed")
    feed = tool_events.ToolFeed("web_search", bus=Closed(), gap_s=0).start()
    feed.progress()
    feed.result("done")
    check(True, "a closed bus costs the tool nothing")


# ── the queue ───────────────────────────────────────────────────────────────
def t_a_task_on_the_hud():
    from modules import tool_events as _t  # noqa: F401  (87aaff5: this test fails here)

    async def tool(action):
        _t.report("checking the code", 50)
        await asyncio.sleep(0.3)
        return "found: his mail"

    plan = [{"action_type": "web_search", "target": "dear bank sk-not-real-2"},
            {"action_type": "message_partner", "target": "mousumi|I am late"}]
    with heard() as bus, w.Desk(tool) as d:
        d.worker.BEAT_S = 0.05
        gap, _t.MIN_GAP_S = _t.MIN_GAP_S, 0.1
        _t.ToolFeed.__init__.__kwdefaults__["gap_s"] = 0.1
        try:
            tid = q.enqueue("write to her", plan)
            d.drain(d.is_(tid, q.NEEDS_CONFIRMATION))
            check(len(bus.of(Ev.TOOL_START)) == 1, "a step that waits for him has not started")
            q.approve_task(tid)
            d.drain(d.is_(tid, q.DONE))
        finally:
            _t.MIN_GAP_S = gap
            _t.ToolFeed.__init__.__kwdefaults__["gap_s"] = gap
        starts, results = bus.of(Ev.TOOL_START), bus.of(Ev.TOOL_RESULT)
        check([(p["tool"], p["step_index"], p["step_total"], p["task_id"]) for p in starts]
              == [("web_search", 1, 2, tid), ("message_partner", 2, 2, tid)], f"a card for each step, numbered in the whole plan ({starts})")
        check([(p["status"], p["ok"], p["percent"]) for p in results] == [("done", True, 100)] * 2, f"each has an end ({results})")
        check([p["trace_id"] for p in starts] == [p["trace_id"] for p in results], "...of its own")
        check(any(p["stage"] == "checking the code" and p["percent"] == 50 for p in bus.of(PROGRESS)), "what the tool says about itself is on it")
        check(len(bus.of(PROGRESS)) >= 4, f"and it moves while the tool is silent ({len(bus.of(PROGRESS))})")
        everything = [e.payload for _, e in bus.events if e.type in CARDS and e.payload.get("kind") != "task_done"]
        check(private(everything) == [] and set().union(*everything) <= ALLOWED, f"no argument and no result ({private(everything)})")
        check(private([f for f in d.frames if f["status"] != "task_needs_confirmation"]) == [],
              f"nor in the frames ({d.frames})")

    for do, want in ((lambda a: "error: sk-not-real-2 rejected", "failed"), (lambda a: asyncio.sleep(9), "timed_out"),
                     (lambda a: "GOVERNANCE_BLOCKED:web_search", "refused")):
        with heard() as bus, w.Desk(do, step_timeout_s=0.15) as d:
            tid = q.enqueue("x", plan[:1])
            d.drain(d.is_(tid, q.DONE, q.FAILED))
            got = bus.of(Ev.TOOL_RESULT)
            check(len(got) == 1 and got[0]["status"] == want and got[0]["ok"] is False and private(got) == [], f"{want}: the card says so, not why ({got})")


# ── the engine's controller, and the build ──────────────────────────────────
def t_the_controller():
    class Engine:
        async def execute_with_retry(self, payload, meta=False, trace_id=None, **kw):
            return {"result": "found: his mail", "state": "COMPLETE", "success": True}
    bus = Bus()
    asyncio.run(controllers.EngineController(Engine(), bus=bus).execute(
        "check_email", {"target": "C:/Users/him/diary.txt", "text": "dear bank", "key": "sk-not-real-2"},
        user="KAUSTAV", trace_id="t9"))
    got = bus.of(*CARDS)
    check(len(got) == 2 and private(got) == [] and set().union(*got) <= ALLOWED, f"start and result, and no arguments ({private(got)}, {got})")


def t_the_build():
    from modules import agent_worker, figma_parser, rag_cortex
    saved = figma_parser.extract_from_figma, rag_cortex.aquery_standards, agent_worker._generate_with_llm

    async def figma(key, token=None):
        await asyncio.sleep(0.02)
        return {"name": "dear bank"}

    async def standards(*a, **k):
        return []
    figma_parser.extract_from_figma, rag_cortex.aquery_standards = figma, standards
    agent_worker._generate_with_llm = lambda prompt: '{"x.py": "x = 1"}'
    stages, frames, spoken = [], [], []

    async def show(frame):
        frames.append(frame)

    async def say(text):
        spoken.append(text)

    try:
        with heard() as bus, contextlib.redirect_stdout(w.io.StringIO()):
            if tool_events is not None:
                real = tool_events.ToolFeed.progress
                tool_events.ToolFeed.progress = lambda self, stage=None, percent=None: stages.append((stage, percent)) or real(self, stage, percent)
            try:
                asyncio.run(agent_worker.run_autopilot_task("figd_not_real_1", out_dir=w._TMP.name + "/out", token="sk-not-real-2",
                                                            broadcast=show, speak=say))
            finally:
                if tool_events is not None:
                    tool_events.ToolFeed.progress = real
            cards = bus.of(*CARDS)
    finally:
        figma_parser.extract_from_figma, rag_cortex.aquery_standards, agent_worker._generate_with_llm = saved
    check([s for s, _ in stages][:3] == ["reading the design", "reading the standards", "writing the code"], f"the graph's nodes report ({stages})")
    percents = [p for _, p in stages if p is not None]
    check(percents == sorted(percents), f"and it only goes forward ({percents})")
    check(cards and cards[0]["tool"] == "run_autopilot" and cards[-1]["status"] in ("done", "failed"), f"a build from the HUD has a card of its own ({cards})")
    check(private(cards) == [] and private(frames) == [], f"no file key and no token ({cards}, {frames})")


def t_the_desks_own_frames():
    """Every {"status": "executing"} frame of main.py, as it is written there."""
    bad, n = [], 0
    for node in ast.walk(MAIN):
        if isinstance(node, ast.Dict) and any(isinstance(v, ast.Constant) and v.value == "executing" for v in node.values):
            n += 1
            for k, v in zip(node.keys, node.values):
                if getattr(k, "value", None) == "intent" and not isinstance(v, ast.Dict):
                    bad.append(f"line {node.lineno}: {ast.unparse(v)}")
                elif getattr(k, "value", None) == "intent" and [getattr(x, "value", None) for x in v.keys] != ["action_type"]:
                    bad.append(f"line {node.lineno}: {ast.unparse(v)}")
    check(n >= 2 and bad == [], f"they name the action and nothing else ({n} frames, {bad})")


# ── the list, behind a lock ─────────────────────────────────────────────────
def t_the_list_behind_a_lock():
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    app = FastAPI()
    body = [n for n in MAIN.body if getattr(n, "name", None) in ("list_tasks", "cancel_task", "_task_db", "_refused_while_locked")]
    ns = {"app": app, "asyncio": asyncio, "task_queue": q, "JSONResponse": JSONResponse, "Request": __import__("fastapi").Request}
    exec(compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec"), ns)

    def soft(up):
        soft_lock._proc = types.SimpleNamespace(poll=lambda: None) if up else None

    def gesture(up):
        gesture_daemon.gesture_state["locked"] = up

    def absence(up):
        if up:
            absence_lock.LOCK._up = True
        else:
            absence_lock.LOCK.disarm("test")

    with w.Desk() as d, TestClient(app, base_url="http://127.0.0.1") as http:
        tid = q.enqueue("dear bank", [{"action_type": "message_partner", "target": "mousumi|I am late"}])
        q.claim_next_pending()
        q.mark_needs_confirmation(tid, "found: his mail")
        r = http.get("/api/tasks")
        check(r.status_code == 200 and r.json()["count"] == 1 and "dear bank" in r.text, "an open desk has its list")
        check("step_log" not in r.text, "without the worker's own notes")
        for lock, name in ((soft, "lock the screen"), (gesture, "the gesture lock"), (absence, "the absence lock")):
            with contextlib.redirect_stdout(w.io.StringIO()):
                lock(True)
                try:
                    for url in ("/api/tasks", "/api/tasks?status=needs_confirmation", "/api/tasks?limit=1"):
                        r = http.get(url)
                        check(r.json().get("tasks") == [] and r.json().get("count") == 0 and r.json().get("locked") is True
                              and tid not in r.text and private([r.json()]) == [], f"{name}: {url} is empty ({r.text})")
                finally:
                    lock(False)
        check(http.get("/api/tasks").json()["count"] == 1, "open again, it is back")
        absence(True)
        try:
            with contextlib.redirect_stdout(w.io.StringIO()):
                r = http.post(f"/api/tasks/{tid}/cancel")
            check(r.status_code == 423 and d.row(tid)["status"] == q.NEEDS_CONFIRMATION, f"nobody cancels from an empty room ({r.status_code})")
        finally:
            absence(False)


def t_a_task_that_ends_behind_a_lock():
    import background_monitor
    for up in (False, True):
        with heard() as bus, w.Desk() as d:
            tid = q.enqueue("dear bank", [{"action_type": "web_search", "target": "sk-not-real-2"}])
            absence_lock.LOCK._up = up
            try:
                d.drain(d.is_(tid, q.DONE))
            finally:
                absence_lock.LOCK.disarm("test")
            news = [e.payload for _, e in bus.events if e.payload.get("kind") == "task_done"]
            said = background_monitor.ProactiveAgent._rule_task_done(news[0]).say if news else ""
            check(len(news) == 1 and news[0]["task_id"] == tid and ("dear bank" in said) is not up,
                  f"locked={up}: that it is done, {'and not what' if up else 'and what'} ({news}, {said!r})")
            check(("dear bank" in str(d.frames)) is not up and any(f["status"] == "task_done" for f in d.frames),
                  f"locked={up}: the frames too ({d.frames})")


def t_health_says_nothing_of_him():
    import test_m2b_desk_sync as sync
    cg = sync.cg
    saved = dict(cg._commute)
    cg._commute.update(tz="Asia/Kolkata", departures=["09:41", "18:07"], days=[True] * 5 + [False] * 2)
    try:
        body = asyncio.run(cg.health())
        text = json.dumps(body if isinstance(body, dict) else json.loads(body.body), default=str)
    finally:
        cg._commute.clear()
        cg._commute.update(saved)
    for word in ("commute", "departures", "days_on", "Kolkata", "09:41"):
        check(word not in text, f"/health does not say {word!r}")
    check('"apps_linked"' in text and '"push_targets"' in text, "the rest is as it was")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except Exception:  # noqa: BLE001
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised", file=sys.__stdout__)
            traceback.print_exc(file=sys.__stdout__)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
