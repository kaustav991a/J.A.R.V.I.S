import modules.utf8_stdout  # noqa: F401

import ast
import asyncio
import json
import sys
import traceback
from pathlib import Path

import socket_manager as sm
from modules import ws_commands as wc
from modules.contracts import Ev, Priority

passed = 0
total = 0


def check(name, ok, detail=""):
    global passed, total
    total += 1
    if ok:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


class _State:
    value = 1


class FakeWS:
    def __init__(self, script):
        self.client_state = _State()
        self.script = list(script)
        self.sent = []
        self.headers = {}

    async def receive(self):
        if self.script:
            await asyncio.sleep(0)
            return self.script.pop(0)
        raise RuntimeError("closed")

    async def send_json(self, obj):
        self.sent.append(obj)


class FakeBus:
    def __init__(self):
        self.events = []

    def publish(self, evt):
        self.events.append(evt)

    def snapshot(self):
        return {"voice.state": {"ev": "voice.state"}}

    def last_seq(self):
        return 42


def _no_bus():
    raise RuntimeError("no bus")


def cmd_msg(cmd, args=None):
    return {"type": "websocket.receive",
            "text": json.dumps({"ev": "hud.command", "p": {"cmd": cmd, "args": args or {}}})}


DISC = {"type": "websocket.disconnect"}


async def run_reader(script, origin_ok=True, bus=None, stops=None, caps=None):
    ws = FakeWS(script)
    gone = asyncio.Event()
    closed = []
    sent = []
    deps = wc.Deps(bus_getter=(lambda: bus) if bus else _no_bus,
                   send=lambda w, f: sent.append(f),
                   stop_audio=(lambda: stops.append(1)) if stops is not None else (lambda: None),
                   set_captions=(lambda w, on: caps.append(on)) if caps is not None else (lambda w, on: None),
                   clock=lambda: 123.0)
    await wc.reader_loop(ws, gone, origin_ok=origin_ok, deps=deps, on_close=lambda: closed.append(1))
    return gone, closed, sent


async def t_publish():
    bus = FakeBus()
    gone, closed, _ = await run_reader(
        [cmd_msg("listen"), cmd_msg("stop"), cmd_msg("open_widget", {"w": "x"}), DISC], bus=bus)
    pr = [(e.payload["cmd"], e.priority) for e in bus.events]
    check("3 commands published", len(pr) == 3, str(pr))
    check("stop is SAFETY", ("stop", Priority.SAFETY) in pr)
    check("listen is USER", ("listen", Priority.USER) in pr)
    check("event type hud.command", all(e.type == Ev.HUD_COMMAND for e in bus.events))
    check("disconnect sets gone + on_close", gone.is_set() and closed == [1])


async def t_invalid():
    bus = FakeBus()
    bad = [{"type": "websocket.receive", "text": "not json"},
           cmd_msg("bogus_cmd"),
           {"type": "websocket.receive", "text": json.dumps({"ev": "other", "p": {"cmd": "stop"}})},
           {"type": "websocket.receive", "text": json.dumps([1, 2])},
           {"type": "websocket.receive", "text": json.dumps({"ev": "hud.command", "p": "x"})},
           {"type": "websocket.receive", "bytes": b"x"},
           DISC]
    await run_reader(bad, bus=bus)
    check("invalid frames publish nothing", bus.events == [], str(bus.events))


async def t_rate():
    bus = FakeBus()
    await run_reader([cmd_msg("listen") for _ in range(25)] + [DISC], bus=bus)
    check("25 in one second -> 20 published", len(bus.events) == 20, str(len(bus.events)))
    t = [0.0]
    rl = wc.RateLimiter(20, 1.0, clock=lambda: t[0])
    ok1 = sum(rl.allow() for _ in range(25))
    t[0] = 1.5
    ok2 = sum(rl.allow() for _ in range(5))
    check("limiter window rolls", ok1 == 20 and ok2 == 5)


async def t_origin():
    bus = FakeBus()
    gone, closed, sent = await run_reader([cmd_msg("stop"), cmd_msg("ping"), DISC], origin_ok=False, bus=bus)
    check("bad origin: nothing published or answered", bus.events == [] and sent == [])
    check("bad origin: disconnect duty still done", gone.is_set() and closed == [1])


async def t_local():
    bus = FakeBus()
    stops, caps = [], []
    _, _, sent = await run_reader(
        [cmd_msg("ping", {"t": 7.5}), cmd_msg("snapshot", {"captions": True}), cmd_msg("stop"), DISC],
        bus=bus, stops=stops, caps=caps)
    check("ping -> sys.pong echoing t", sent[0] == {"ev": "sys.pong", "p": {"t": 7.5, "server_ts": 123.0}}, str(sent[:1]))
    hello = sent[1]
    check("snapshot -> sys.hello re-sent", hello["ev"] == "sys.hello" and hello["p"]["server_seq"] == 42
          and hello["p"]["schema"] == 1 and "voice.state" in hello["p"]["snapshot"])
    check("snapshot captions forwarded", caps == [True])
    check("stop calls stop_audio", stops == [1])
    check("ping/snapshot not published; stop is", [e.payload["cmd"] for e in bus.events] == ["stop"])
    stops2 = []
    _, _, sent2 = await run_reader([cmd_msg("listen"), cmd_msg("snapshot"), cmd_msg("stop"), DISC], stops=stops2)
    check("no bus: empty hello, seq 0", sent2[0]["p"] == {"snapshot": {}, "server_seq": 0, "schema": 1}, str(sent2[:1]))
    check("no bus: stop still stops audio", stops2 == [1])


async def t_manager():
    sm._reset_for_tests()
    sm.set_app_loop(asyncio.get_running_loop())
    ws = FakeWS([cmd_msg("ping", {"t": 1}), DISC])
    sm.register_client(ws)
    sm.send_to_client(ws, wc.build_hello(lambda: FakeBus()))
    gone = asyncio.Event()
    deps = wc.Deps(bus_getter=lambda: FakeBus(), send=sm.send_to_client)
    await wc.reader_loop(ws, gone, origin_ok=True, deps=deps, on_close=lambda: None)
    await asyncio.sleep(0.05)
    check("hello is FIRST frame, cseq 1", bool(ws.sent) and ws.sent[0]["ev"] == "sys.hello" and ws.sent[0]["cseq"] == 1,
          str(ws.sent[:1]))
    p = ws.sent[0]["p"]
    check("hello carries snapshot/server_seq/schema", p["server_seq"] == 42 and p["schema"] == 1 and bool(p["snapshot"]))
    check("pong enqueued via manager with cseq 2",
          len(ws.sent) > 1 and ws.sent[1]["ev"] == "sys.pong" and ws.sent[1]["cseq"] == 2, str(ws.sent))
    check("send_to_client unknown ws -> False, no raise", sm.send_to_client(FakeWS([]), {"a": 1}) is False)
    # a second registered client (writer is gone for the first after the reader ended only if unregistered)
    ws2 = FakeWS([])
    sm.register_client(ws2)
    sm.schedule_to_client(ws2, {"status": "x"})
    sm.send_to_client(ws2, {"status": "y"})
    await asyncio.sleep(0.05)
    check("schedule_to_client + send_to_client gap-free cseq",
          [f["cseq"] for f in ws2.sent] == [1, 2] and {f["status"] for f in ws2.sent} == {"x", "y"}, str(ws2.sent))
    sm._reset_for_tests()


def t_ast():
    src = Path(__file__).with_name("main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fns = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    ep = fns["websocket_endpoint"]
    sends = [n for n in ast.walk(ep) if isinstance(n, ast.Attribute) and n.attr == "send_json"]
    check("no websocket.send_json in websocket_endpoint", not sends)
    check("_watch_for_disconnect gone, _ws_reader present", "_watch_for_disconnect" not in fns and "_ws_reader" in fns)

    def has_weather(node):
        return any(isinstance(x, ast.Attribute) and x.attr == "get_weather_data" for x in ast.walk(node))

    inline = []
    for st in ep.body:
        if isinstance(st, ast.Try):
            inline += [s for s in st.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and has_weather(s)]
        elif not isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and has_weather(st):
            inline.append(st)
    check("get_weather_data only inside a background function, not inline", not inline)
    nested = [n for n in ep.body if isinstance(n, ast.AsyncFunctionDef) and has_weather(n)]
    check("weather fetch lives in a nested async task", len(nested) == 1)
    names = {n.id for n in ast.walk(fns["_ws_reader"]) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(fns["_ws_reader"]) if isinstance(n, ast.Attribute)}
    check("_ws_reader delegates to ws_commands.reader_loop", "reader_loop" in attrs and "_ws_commands" in names)
    check("hello sent before reader started",
          src.index("build_hello(_get_event_bus)") < src.index("_ws_reader(websocket, gone, origin_ok="))


def t_pure():
    c = wc.parse_command(json.dumps({"ev": "hud.command", "p": {"cmd": "stop"}}))
    check("parse ok", c is not None and c.cmd == "stop" and c.args == {})
    check("priority_for", wc.priority_for("stop") == Priority.SAFETY and wc.priority_for("text") == Priority.USER)
    check("parse_command(None) is None", wc.parse_command(None) is None)


if __name__ == "__main__":
    for nm, f in [("publish", t_publish), ("invalid", t_invalid), ("rate", t_rate), ("origin", t_origin),
                  ("local handling", t_local), ("manager path", t_manager)]:
        print(nm)
        try:
            asyncio.run(f())
        except Exception:
            check(f"{nm} (no exception)", False)
            traceback.print_exc(file=sys.stdout)
    for nm, f in [("pure", t_pure), ("ast pins", t_ast)]:
        print(nm)
        try:
            f()
        except Exception:
            check(f"{nm} (no exception)", False)
            traceback.print_exc(file=sys.stdout)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
