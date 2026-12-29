"""M4B: an external tool server gets no secret, does only what is on its list, and ends when it is told to.

    venv/Scripts/python.exe test_m4b_mcp.py

Real processes over real pipes: test_mcp_server_fake.py is the server, with a flag for each
way to misbehave. No model, no network, no .env; every key in here is made up. What it needs
on disk is in one temporary folder.
"""
import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import tracemalloc
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="jarvis-m4b-"))
os.environ["JARVIS_LOG_DIR"] = str(TMP)
os.environ["JARVIS_TASKS_DB"] = str(TMP / "tasks.db")

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()

import psutil  # noqa: E402

from agent_tier_fixture import tier_lookup  # noqa: E402
from modules import agent_confirm, agent_runner as ar, agent_tools as at, event_bus  # noqa: E402
from modules import log_redact, mcp_bridge as mb, mcp_client as mc, tool_events  # noqa: E402
from modules.agent_search import CompositeRegistry  # noqa: E402
from modules.tool_calls import ToolCall, ToolTurn  # noqa: E402

HERE = Path(__file__).resolve().parent
FAKE = [sys.executable, str(HERE / "test_mcp_server_fake.py"), f"--tag={TMP.name}"]
WINDOWS = os.name == "nt"
SECRETS = {"GROQ_API_KEY": "gsk_madeup0123456789abcdef", "BRIDGE_SECRET": "made-up-bridge-77aa",
           "SYNC_SEAL_KEY": "made-up-seal-88bb", "TELEGRAM_BOT_TOKEN": "123456789:made-up-telegram-99cc"}
BASE = {"SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP", "PATHEXT", "PATH", "USERPROFILE",
        "LOCALAPPDATA", "APPDATA"} if WINDOWS else {"PATH", "HOME", "TMPDIR"}
_checks, _fails, _n = 0, [], 0


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
    print(f"{'PASS' if cond else 'FAIL'}  {label}", file=sys.__stdout__, flush=True)


def file(name):
    global _n
    _n += 1
    return TMP / f"{_n}-{name}"


@contextlib.contextmanager
def swapped(where, **new):
    old = {k: getattr(where, k) for k in new if hasattr(where, k)}
    for k, v in new.items():
        setattr(where, k, v)
    try:
        yield
    finally:
        for k in new:
            setattr(where, k, old[k]) if k in old else delattr(where, k)


@contextlib.contextmanager
def environ(**new):
    old = {k: os.environ.get(k) for k in new}
    for k, v in new.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def entry(*flags, name="fake", tools=("echo",), **more):
    return {"name": name, "command": FAKE + list(flags), "tools": tools, "enabled": True, **more}


@contextlib.contextmanager
def bridge(*flags, governance="CONFIRM", **more):
    """A connected registry, and what the desk log gets."""
    reg, log = mb.McpRegistry(get_tier=lambda a: governance), io.StringIO()
    reg.log = log
    with contextlib.redirect_stdout(log):
        reg.ok = reg.connect(entry(*flags, **more))
        try:
            yield reg
        finally:
            reg.close()


def ask(reg, tool="echo", **args):
    return asyncio.run(reg.executor()(ToolCall(id="1", name=f"mcp__fake__{tool}", arguments=args)))


def written(path, wait=6.0):
    end = time.monotonic() + wait
    while time.monotonic() < end and not path.exists():
        time.sleep(0.02)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"env": {}, "pid": 0, "child": 0}


def got(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def ours():
    """Every process of this machine that was started by a test in here: all of them have the
    name of TMP on their command line. Not a list kept here, which could miss the one that matters."""
    found = []
    for p in psutil.process_iter():
        with contextlib.suppress(psutil.Error):
            if p.pid != os.getpid() and TMP.name in " ".join(p.cmdline()):
                found.append(p)
    return found


def gone(*pids, wait=3.0):
    """Are all of these processes over? What is left is ended here, so that a failed check leaves nothing."""
    end = time.monotonic() + wait
    while time.monotonic() < end and any(psutil.pid_exists(p) for p in pids):
        time.sleep(0.02)
    left = [p for p in pids if psutil.pid_exists(p)]
    for p in left:
        with contextlib.suppress(psutil.Error):
            psutil.Process(p).kill()
    return all(pids) and not left


# ── 1. what a server is given ───────────────────────────────────────────────
def t_no_secret_reaches_it():
    out = file("env.json")
    with environ(**SECRETS, NOTES_DIR="D:/made-up/notes", NOT_NAMED="made-up-not-named"):
        with bridge(f"--env-to={out}", env={"LOG_LEVEL": "warn"}, env_allow=["NOTES_DIR", "IS_NOT_SET"]) as reg:
            told = written(out)
            check(reg.ok and told["pid"] > 0, "it runs with that little")
    env = {k.upper(): v for k, v in told["env"].items()}
    check([n for n in SECRETS if n in env] == [], f"none of his keys is in its environment ({[n for n in SECRETS if n in env]})")
    check(not any(v in json.dumps(told) for v in SECRETS.values()), "nor the value of one under another name")
    extra = set(env) - BASE - {"LOG_LEVEL", "NOTES_DIR", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    check(env and extra == set(), f"nothing else of his either ({sorted(extra)[:8]})")
    check(env.get("LOG_LEVEL") == "warn" and env.get("NOTES_DIR") == "D:/made-up/notes", "what its entry sets and names is there")
    check("PATH" in env and (not WINDOWS or "SYSTEMROOT" in env), "and what a program needs to start")


def t_nor_from_the_folder_it_starts_in():
    out = file("env.json")
    with bridge(f"--env-to={out}"):
        told = written(out)
        cwd = Path(told.get("cwd") or HERE)
        check(told.get("files") == [] and HERE not in (cwd, *cwd.parents), f"it starts in an empty folder, not in his, where .env is ({cwd.name})")
    check(not cwd.exists() if cwd != HERE else False, "which is gone afterwards")
    home = TMP / "with-env"
    (home / "sub").mkdir(parents=True)
    (home / ".env").touch()
    for folder in (home, home / "sub", "sub", TMP / "nowhere"):
        with bridge(cwd=str(folder)) as reg:
            check(not reg.ok and "cwd" in reg.failures.get("fake", ""), f"a folder with a .env over it, a relative one or none at all is refused ({Path(folder).name})")
    (TMP / "clean").mkdir()
    out = file("env.json")
    with bridge(f"--env-to={out}", cwd=str(TMP / "clean")) as reg:
        check(reg.ok and Path(written(out)["cwd"]).name == "clean", "another folder that its entry names is used")


def t_words_arrive_as_they_were():
    """The process is made without subprocess.Popen on Windows, so this is ours to get right."""
    folder, out = TMP / "my caf\u00e9 \U0001f600", file("env.json")
    folder.mkdir()
    told = {"NOTE": "caf\u00e9 \U0001f600 a=b", "EMPTY": "", "lower": "x"}
    with bridge(f"--env-to={out}", "D:/my notes/", env=told, cwd=str(folder)) as reg:
        got_ = written(out)
        env = {k.upper(): v for k, v in got_["env"].items()}
        check(reg.ok and all(env.get(k.upper()) == v for k, v in told.items()), "every letter of a variable, and an empty one")
        check(Path(got_.get("cwd", ".")).name == folder.name, "and of a folder")
    with bridge(env={"NOTE": "a\0GROQ_API_KEY=x"}) as reg:
        check(not reg.ok and "null" in reg.failures["fake"], f"one variable cannot be two ({reg.failures.get('fake')!r})")


# ── 2. what may be started ──────────────────────────────────────────────────
def refused(command):
    client = mc.StdioMcpClient(name="fake", command=command, startup_timeout=3.0)
    try:
        client.start()
    except mc.McpError as exc:
        return str(exc)
    finally:
        client.close()
    return ""


def t_only_approved_programs():
    script = FAKE[1]
    started = []
    real = mc._Tree

    def tree(argv, _env, _cwd):
        started.append(argv)
        raise OSError("not in this test")
    npx = TMP / "bin"
    npx.mkdir()
    (npx / ("npx.cmd" if WINDOWS else "npx")).write_text("@echo off\n" if WINDOWS else "#!/bin/sh\n", encoding="utf-8")
    (npx / ("npx.cmd" if WINDOWS else "npx")).chmod(0o755)
    bad = {"a shell": ["cmd", "/c", "dir"], "another shell": ["powershell", "-File", "x.ps1"], "bash": ["/bin/bash", "x"],
           "a program nobody approved": ["curl", "https://example.invalid"], "a relative path": ["./npx", "-y", "a@1.2.3"],
           "a folder on another machine": ["\\\\server\\share\\python.exe", script], "a string": "npx -y a@1.2.3", "nothing": [],
           "npx without a version": ["npx", "-y", "a"], "npx with @latest": ["npx", "-y", "a@latest"], "npx with a range": ["npx", "-y", "a@^1.2.3"],
           "npx with a major version": ["npx", "a@1"], "a second package": ["npx", "--package=evil", "a@1.2.3"], "npx --call": ["npx", "-c", "a@1.2.3"],
           "code on the command line": [sys.executable, "-c", "print(1)"], "code from its input": [sys.executable, "-"],
           "a script that is not there": [sys.executable, str(TMP / "none.py")], "a relative script": [sys.executable, "test_mcp_server_fake.py"],
           "node --require": ["node", "--require", script, script], "python alone": [sys.executable]}
    for mark in "&|<>^%!;$`\"\n":
        bad[f"a {mark!r}"] = ["npx", "-y", "a@1.2.3", f"D:/notes{mark}calc"]
    with environ(PATH=str(npx) + os.pathsep + os.environ["PATH"]):
        with swapped(mc, _Tree=tree):
            for what, command in bad.items():
                before = len(started)
                why = refused(command)
                check(why and "WinError" not in why and "Errno" not in why and len(started) == before, f"{what}: refused before anything starts ({why[:90]!r})")
            for what, command in {"npx": ["npx", "-y", "@scope/server-files@0.6.2", "D:/my notes"], "python with a script": [sys.executable, "-u", script],
                                  "python with a module": [sys.executable, "-m", "json.tool"]}.items():
                started.clear()
                refused(command)
                check(len(started) == 1 and os.path.isabs(started[0][0]) and list(started[0][1:]) == command[1:], f"{what}: started by its full path, the rest as it was")
            with swapped(os.path, isfile=lambda _p: True):
                check("on this machine" in refused(bad["a folder on another machine"]), "a program on another machine is refused also when it is there")
        check(mc._Tree is real, "(put back)")


def t_the_path_and_nothing_else_is_searched():
    here = TMP / "planted"
    here.mkdir()
    for name in ("npx.cmd", "npx.exe", "npx"):
        (here / name).write_text("planted", encoding="utf-8")
    back = os.getcwd()
    os.chdir(here)
    try:
        with environ(PATH=os.pathsep.join(["", ".", str(TMP / "empty")])):
            why = refused(["npx", "-y", "a@1.2.3"])
    finally:
        os.chdir(back)
    check("not installed" in why and "WinError" not in why, f"an npx in the current folder is not his npx, and 'not installed' is said in words ({why!r})")
    if WINDOWS:
        real = TMP / "with space"
        real.mkdir()
        (real / "npx.cmd").write_text(f'@"{sys.executable}" "{FAKE[1]}" %*\n', encoding="utf-8")
        out = file("env.json")
        with environ(PATH=str(real) + os.pathsep + os.environ["PATH"]):
            with bridge() as reg:
                reg.close()
                e = entry()
                e["command"] = ["npx", "-y", "@scope/fake@1.2.3", "D:/my notes", f"--env-to={out}", "--child", FAKE[2]]
                check(reg.connect(e), f"npx is a batch file on Windows, and it works ({reg.failures})")
                told = written(out)
                check(ask(reg, text="hello") == "hello", "end to end")
        check(gone(told["pid"], told["child"]), "and all three ends of it end together")


# ── 3. what may be used of it ───────────────────────────────────────────────
def t_only_what_is_on_the_list():
    log = file("log")
    with bridge("--extra", f"--log-to={log}", tools={"echo": "CONFIRM", "add": "BLOCK", "not_offered": "AUTO"}) as reg:
        check(reg.names() == ["mcp__fake__echo"], f"what is not on the list, or BLOCK on it, is not there ({reg.names()})")
        for tool in ("add", "delete_everything", "not_offered"):
            check("ERROR" in ask(reg, tool, text="x"), f"{tool}: not callable")
        check([m for m in got(log) if m["method"] == "tools/call"] == [], "and the server never hears of it")
        c = CompositeRegistry(at.build_default_registry(tier_lookup()), reg)
        check(not c.authorizer(True)(ToolCall(id="1", name="mcp__fake__delete_everything", arguments={})).allowed, "nor does he get asked about it")
        check(ask(reg, text="still here") == "still here", "what is on it works")
        reg.get_tier = lambda a: "BLOCK"
        check("blocked" in ask(reg, text="x"), "governance says BLOCK in the middle of a day: from then on nothing works")
    for tools in (None, [], {}, "echo", {"bad name": "AUTO"}, {"echo": "BLOCK"}, {"echo": "SURE"}):
        out = file("env.json")
        with bridge(f"--env-to={out}", tools=tools) as reg:
            check(not reg.ok and reg.names() == [] and not out.exists(), f"tools={tools!r}: it is not even started")


def t_tiers_only_get_stricter():
    order = ["AUTO", "CONFIRM", "BLOCK"]
    wrong = []
    for gov in order:
        for server in (None, *order, "auto", "nonsense"):
            for tool in (None, *order, "confirm", "nonsense"):
                reg = mb.McpRegistry(get_tier=lambda a: gov)
                with swapped(mb, StdioMcpClient=Offline), contextlib.redirect_stdout(io.StringIO()):
                    reg.connect({"name": "fake", "command": ["x"], "tools": {"echo": tool}, "tier": server})
                tier = reg.tier_of("mcp__fake__echo") or "BLOCK"
                least = [gov, *(w.upper() if w.upper() in order else "BLOCK" for w in (server, tool) if w)]
                least += [] if tool else ["CONFIRM"]
                if tier != max(least, key=order.index):
                    wrong.append((gov, server, tool, tier))
    check(wrong == [], f"the strictest of governance, server and tool, CONFIRM where a tool has none ({len(wrong)} of 108: {wrong[:4]})")


class Offline:
    """A server that is not a process."""

    def __init__(self, name, command, **_kw):
        self.alive = True

    def start(self):
        pass

    def list_tools(self):
        return [{"name": "echo"}]

    def close(self):
        self.alive = False


def t_nothing_is_on_by_itself():
    def load(**e):
        path = file("servers.json")
        path.write_text(json.dumps({"servers": [{"name": "fs", "command": ["npx", "a@1.2.3"], "tools": ["echo"], **e}]}), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            return mb.load_config(path)
    check(mb.load_config(TMP / "none.json") == [] and not (HERE / "mcp_servers.json").exists(), "no file, no servers; and none is shipped")
    check(load() == [] and load(enabled="yes") == [] and load(enabled=1) == [], "an entry is on when it says true, not when it says nothing")
    check(len(load(enabled=True)) == 1, "then it is")
    check(load(enabled=True, tools=[]) == [] and load(enabled=True, env="A=1") == [] and load(enabled=True, env_allow="PATH") == [], "one that is not clear about its tools or variables is left out")
    check(ar.mcp_enabled({}) is False, "and all of it is off without the switch")


# ── 4. reading ──────────────────────────────────────────────────────────────
def t_a_message_without_an_end():
    out = file("env.json")
    with bridge("--huge", "--child", f"--env-to={out}") as reg:
        told = written(out)
        tracemalloc.start()
        t = time.monotonic()
        text = ask(reg, text="x")
        took, peak = time.monotonic() - t, tracemalloc.get_traced_memory()[1] / 1e6
        tracemalloc.stop()
        check("ERROR" in text and "4000000-byte limit" in text, f"100 MB in one line is given up at the cap ({text[:110]!r})")
        check(peak < 20, f"before it is collected: {peak:.1f} MB at most")
        check(took < 8, f"at once, not when it ends ({took:.1f} s)")
        check(gone(told["pid"], told["child"]), "and the server is ended")
    with swapped(mc, MAX_LINE_BYTES=60_000), bridge() as reg:
        check(ask(reg, text="y" * 50_000) == "y" * 50_000, "a message under the cap arrives whole, from many pieces")
        check("the call is over" in ask(reg, text="y" * 70_000) and reg.servers["fake"].alive, "one over it is not sent either, and costs nothing")
    path = TMP / "long.py"
    path.write_text("import sys, json\nfor line in sys.stdin:\n    m = json.loads(line)\n    if 'id' in m:\n"
                    "        print(json.dumps({'id': m['id'], 'result': {'tools': 'z' * (0 if m['method'] == 'initialize' else 1000)}}), flush=True)\n", encoding="utf-8")
    with swapped(mc, MAX_LINE_BYTES=1000):
        client = mc.StdioMcpClient(name="fake", command=[sys.executable, str(path)], startup_timeout=5.0)
        client.start()
        text, bad = client.call_tool("echo", {})
        check(bad and "1000-byte limit" in text, f"one that is just over it, and has an end, is not read either ({text[:90]!r})")
        client.close()


def t_a_server_that_does_not_read():
    """A pipe takes a few KB. Whoever writes the rest waits, so that is not the caller."""
    client = mc.StdioMcpClient(name="fake", command=FAKE + ["--slow=30"], startup_timeout=1.0)
    t = time.monotonic()
    try:
        client.start()
        why = ""
    except mc.McpError as exc:
        why = str(exc)
    check("did not answer 'initialize'" in why and time.monotonic() - t < 4, f"no hello in time: given up on the clock ({time.monotonic() - t:.1f} s, {why[:70]!r})")
    check(not client.alive, "and ended")
    client.close()
    client = mc.StdioMcpClient(name="fake", command=[sys.executable, str(deaf())], startup_timeout=5.0, default_timeout=1.0)
    client.start()
    done = []
    th = threading.Thread(target=lambda: done.append(client.call_tool("echo", {"text": "z" * 1_000_000})), daemon=True)
    t = time.monotonic()
    th.start()
    th.join(6)
    check(bool(done) and done[0][1] and time.monotonic() - t < 5, f"a call it never reads ends on the clock too ({time.monotonic() - t:.1f} s)")
    client.close()
    check(getattr(mc, "STARTUP_S", 0) == 20 and getattr(mc, "LIST_S", 0) == 30, "20 s for a hello, 30 s for the list")


def deaf():
    path = TMP / "deaf.py"
    path.write_text("import sys, time\nsys.stdin.readline()\n"
                    "print('{\"jsonrpc\": \"2.0\", \"id\": 1, \"result\": {}}', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    return path


# ── 5. his voice meanwhile ──────────────────────────────────────────────────
def t_the_loop_goes_on_while_it_connects():
    path = file("servers.json")
    path.write_text(json.dumps({"servers": [entry("--slow=2.5"), entry("--slow=2.5", name="two")]}), encoding="utf-8")
    real, seen = ar.mcp_registry, []

    def registry():
        seen.append(real(config_path=path))
        return seen[-1]

    async def model(*_a, **_k):
        return ToolTurn(text="Done, Sir.", tool_calls=[], provider="fake", model="fake")

    async def hud(_frame):
        pass

    async def main():
        gap, last, busy = 0.0, time.monotonic(), True

        async def beat():
            nonlocal gap, last
            while busy:
                await asyncio.sleep(0.02)
                gap, last = max(gap, time.monotonic() - last), time.monotonic()
        pulse = asyncio.ensure_future(beat())
        await asyncio.sleep(0.1)                # it beats before anything can hold it up
        t = time.monotonic()
        try:
            result = await ar.run_agent_command("say hello", None, registry=at.build_default_registry(tier_lookup()),
                                                send=hud, presence="at_desk", call_model=model)
        finally:
            busy = False
        await pulse
        return gap, time.monotonic() - t, result
    with environ(JARVIS_AGENT_MCP="1", JARVIS_AGENT_SKILLS="0"), swapped(ar, mcp_registry=registry), contextlib.redirect_stdout(io.StringIO()):
        gap, took, result = asyncio.run(main())
    check(bool(seen and seen[0]) and len(seen[0].servers) == 2, "two slow servers are connected")
    check(gap < 1.2, f"and nothing else waits for them: {gap:.2f} s at most")
    check(2.5 < took < 4.8, f"nor they for each other ({took:.1f} s for 2.5 s each)")
    if seen and seen[0]:
        seen[0].close()


def t_started_once_and_not_waited_for_twice():
    if not hasattr(ar, "close_mcp"):
        return check(False, "a server that does not come up costs every run its 20 s, and none is ended at shutdown")
    path = file("servers.json")
    path.write_text(json.dumps({"servers": [entry()]}), encoding="utf-8")
    loaded, real = [], mb.load_config
    with swapped(mb, load_config=lambda _p: loaded.append(1) or real(path)), swapped(ar, _mcp=None, _mcp_not_before=float("-inf")), \
            contextlib.redirect_stdout(io.StringIO()):
        both = []
        ths = [threading.Thread(target=lambda: both.append(ar.mcp_registry())) for _ in range(2)]
        [th.start() for th in ths]
        [th.join() for th in ths]
        reg = both[0]
        check(len(loaded) == 1 and both[0] is both[1] is not None, f"two runs at once start it once ({len(loaded)})")
        pid = reg.servers["fake"]._tree.proc.pid
        reg.servers["fake"].close()
        check(ar.mcp_registry() is reg and not reg.servers["fake"].alive, "it has ended: not started again within the minute")
        reg._tried_t["fake"] -= 61
        ar.mcp_registry()
        check(reg.servers["fake"].alive and reg.servers["fake"]._tree.proc.pid != pid and ask(reg, text="back") == "back", "but after it")
        pid = reg.servers["fake"]._tree.proc.pid
        ar.close_mcp()
        check(gone(pid) and ar._mcp is None, "J.A.R.V.I.S. stops: it ends")
        path.write_text(json.dumps({"servers": [entry(name="bad", command=["npx", "-y", "a"])]}), encoding="utf-8")
        ar._mcp_not_before = float("-inf")
        check(ar.mcp_registry() is None and ar.mcp_registry() is None and len(loaded) == 2, "none comes up: the next run does not wait for that again")
        path.unlink()
        ar._mcp_not_before = float("-inf")
        ar.mcp_registry()
        check(ar._mcp_not_before == float("-inf"), "no file: nothing was tried, so nothing is held back")
    text = (HERE / "main.py").read_text(encoding="utf-8")
    check("_agent_runner.close_mcp)" in text.split("Gracefully shutting down")[1][:4000], "main.py ends them at shutdown")


# ── 6. progress ─────────────────────────────────────────────────────────────
class Bus:
    def __init__(self):
        self.events = []

    def publish_threadsafe(self, ev):
        self.events.append(ev)

    def of(self, kind):
        return [e.payload if isinstance(e.payload, dict) else e.payload.model_dump() for e in self.events if str(getattr(e.type, "value", e.type)) == kind]


def t_progress_is_a_number_and_not_a_word():
    private = "dear bank, my balance"
    with bridge("--progress") as reg:
        bus = Bus()

        async def step():
            with tool_events.carrying(tool_events.ToolFeed("run_agent", task_id="t1", step=2, steps=3, bus=bus).start()):
                return await reg.executor()(ToolCall(id="1", name="mcp__fake__echo", arguments={"text": private}))
        t = time.monotonic()
        text = asyncio.run(step())
        took = time.monotonic() - t
        client = reg.servers["fake"]
        sent = bus.of("tool.progress")
        check(text == private, "the answer comes after 600 other messages")
        check(1 <= len(sent) <= took / 0.5 + 1, f"300 reports are at most two a second ({len(sent)} in {took:.1f} s)")
        check([p["percent"] for p in sent] == sorted(p["percent"] or 0 for p in sent) and 0 < (sent or [{"percent": 0}])[-1]["percent"] <= 75, f"with how far it is ({[p['percent'] for p in sent]})")
        check(all(p["task_id"] == "t1" and p["step_index"] == 2 and p["tool"] == "run_agent" for p in sent), "on the card of the step it belongs to")
        check(private not in repr(bus.events) and "balance" not in repr(bus.events) and "working on" not in repr(bus.events), "without a word of the server's, or of his")
        check(bus.of("tool.start")[1:] == [] and bus.of("tool.result") == [], "that card is not ended by it")
        check(getattr(client, "_waiting", None) == {} and getattr(client, "_progress", None) == {}, "and nothing is kept")
        bus = Bus()
        with swapped(event_bus, get_bus=lambda: bus):
            ask(reg, text=private)
        kinds = [str(getattr(e.type, "value", e.type)) for e in bus.events]
        check(kinds[:1] == ["tool.start"] and kinds[-1:] == ["tool.result"] and "tool.progress" in kinds and private not in repr(bus.events),
              f"a call outside the queue has a card of its own ({kinds[:2]}..{kinds[-1:]})")
        check(bus.events and bus.of("tool.start")[0]["tool"] == "mcp__fake__echo" and bus.of("tool.result")[0]["ok"], "with the tool's name")


def t_what_the_server_asks():
    log = file("log")
    with bridge("--ask", f"--log-to={log}") as reg:
        check(ask(reg, text="x") == "x", "a server that asks something gets its answer and gives its own")
        ask(reg, text="x")
        back = {m.get("id"): m for m in got(log) if "method" not in m}
        check(back.get("s1", {}).get("result") == {} and back.get("s2", {}).get("error", {}).get("code") == -32601, f"ping: yes. A model for its use: no ({back})")


# ── 7. ending ───────────────────────────────────────────────────────────────
def t_a_cancelled_run():
    for how in ("the run is cancelled", "the queue tells the step to stop"):
        out, log = file("env.json"), file("log")
        with bridge("--hang", "--child", f"--env-to={out}", f"--log-to={log}") as reg:
            told = written(out)

            async def main():
                feed = tool_events.ToolFeed("run_agent", bus=Bus()).start()
                with tool_events.carrying(feed):
                    run = asyncio.ensure_future(reg.executor()(ToolCall(id="1", name="mcp__fake__echo", arguments={"text": "x"})))
                await asyncio.sleep(0.4)
                t = time.monotonic()
                run.cancel() if how.startswith("the run") else feed.stop.set()
                done, _ = await asyncio.wait({run}, timeout=5)
                return time.monotonic() - t, bool(done) and (run.cancelled() or "ERROR" in str(run.result()))
            t = time.monotonic()
            took, over = asyncio.run(main())
            check(over and took < 2.0 and time.monotonic() - t < 4, f"{how}: over in {took:.1f} s")
            told_it = [m["params"] for m in got(log) if m.get("method") == "notifications/cancelled"]
            call = [m["id"] for m in got(log) if m.get("method") == "tools/call"]
            check(len(told_it) == 1 and told_it[0]["requestId"] == call[0], f"{how}: the server is told which call ({told_it})")
            check(gone(told["pid"], told["child"]), f"{how}: it is ended, and what it started")
            check("not running" in ask(reg, text="x"), f"{how}: and that is said to whoever asks next")


def t_every_other_end():
    out, log = file("env.json"), file("log")
    with bridge("--hang", "--child", f"--env-to={out}", f"--log-to={log}", timeout=1) as reg:
        told, t = written(out), time.monotonic()
        text = ask(reg, text="x")
        check("did not answer" in text and time.monotonic() - t < 4, f"no answer in time ({text[:90]!r})")
        check([m for m in got(log) if m.get("method") == "notifications/cancelled"] != [], "the server is told")
        check(gone(told["pid"], told["child"]), "and ended, with what it started")
    out = file("env.json")
    with bridge("--die", "--child", f"--env-to={out}") as reg:
        told, t = written(out), time.monotonic()
        text = ask(reg, text="x")
        check("gone" in text and time.monotonic() - t < 4, f"it ends by itself in the middle of a call ({text[:80]!r})")
        check(gone(told["pid"], told["child"]), "what it started does not stay behind")
    out = file("env.json")
    with bridge("--child", f"--env-to={out}") as reg:
        told, t = written(out), time.monotonic()
        check({told["pid"], told["child"]} <= {p.pid for p in ours()}, "(ours() finds a server and what it started)")
        reg.close()
        check(time.monotonic() - t < 3 and gone(told["pid"], told["child"]), "a shutdown ends both")
    if not WINDOWS:
        return
    out = file("env.json")
    with bridge("--child", f"--env-to={out}") as reg:
        told = written(out)
        reg.servers["fake"]._tree._job.Close()
        check(gone(told["pid"], told["child"]), "its job has no owner any more: Windows ends both")
    out = file("env.json")
    host = subprocess.Popen([sys.executable, "-c", "import sys, os, time\nfrom modules.mcp_client import StdioMcpClient\n"
                             "c = StdioMcpClient(name='fake', command=sys.argv[1:]); c.start(); print('up', flush=True); time.sleep(60)",
                             *FAKE, "--child", f"--env-to={out}"], stdout=subprocess.PIPE, cwd=str(HERE))
    host.stdout.readline()
    told = written(out)
    for p in [*psutil.Process(host.pid).children(), psutil.Process(host.pid)]:
        if p.pid not in (told["pid"], told["child"]) and "-c" in " ".join(p.cmdline()):
            p.kill()                            # the interpreter only: a venv's python.exe is two processes
    check(gone(told["pid"], told["child"]), "J.A.R.V.I.S. is killed and cleans up nothing: Windows does")
    host.wait(5)
    host.stdout.close()


KILLED = """
import sys, psutil
from modules import mcp_client as mc
at, me, seen = int(sys.argv[1]), psutil.Process(), []
def end():
    print(me.children()[0].pid, len(seen), flush=True)
    me.kill()
def line(frame, event, arg):
    if event == "line" and (seen or me.children()):
        seen.append(frame.f_lineno)
        if len(seen) > at:
            end()
    return line
def call(frame, event, arg):
    return line if frame.f_code.co_qualname in ("_Tree.__init__", "JobProcess.__init__") else None
sys.settrace(call)
mc.StdioMcpClient(name="fake", command=sys.argv[2:]).start()
end()
"""


def t_killed_at_any_moment_of_a_start():
    """PID 23228, 2026-12-29: a mutation run ended this harness between the start of a server
    and its place in a job object. It had been started asleep, so it slept until it was found.
    Here J.A.R.V.I.S. is killed on the first line that runs once there is a server, on the
    second, and so on, and once it is up."""
    if not WINDOWS:
        return
    hosts = {at: subprocess.Popen([sys.executable, "-c", KILLED, str(at), *FAKE, "--child"], stdout=subprocess.PIPE, cwd=str(HERE))
             for at in (0, 1, 2, 5, 7, 999)}
    for at, host in hosts.items():
        try:
            pid, lines = map(int, host.communicate(timeout=40)[0].split())
        except (ValueError, subprocess.TimeoutExpired):
            host.kill()
            check(False, f"(line {at}: the host did not get that far)")
            continue
        check(gone(pid), f"killed {'on line ' + str(lines) + ' after' if at < 999 else 'when all is up, long after'} its birth: the server ends too")
    check(ours() == [], f"with all it started ({[p.pid for p in ours()]})")


# ── 8. what it says ─────────────────────────────────────────────────────────
def t_errors_without_secrets():
    text = "Dear bank, please move 4000 to the other account"
    key = "made-up-login-55dd"
    with bridge("--refuse", "--noise", env={"NOTES_LOGIN": key}) as reg:
        said = ask(reg, text=text)
        everything = said + reg.log.getvalue()
        check("upstream said no" in said and "refused" in said, f"why it failed is still there ({said[:120]!r})")
        check(text not in everything and "please move 4000" not in everything, "without what he wrote")
        check(key not in everything and "q1q1q1" not in everything, "without its login, and without the key it printed")
        check("starting up" not in reg.log.getvalue(), "a banner on stdout is not copied to the desk log")
    with bridge("--die", "--leak=GROQ_API_KEY=gsk_0123456789abcdefghij at D:/x") as reg:
        said = ask(reg, text=text)
        check("gsk_0123" not in said + reg.log.getvalue() and "D:/x" in said, f"what it says on stderr: masked, and still of use ({said[-110:]!r})")
    with bridge("--error", env={"NOTES_LOGIN": "upstream API"}) as reg:
        said = ask(reg, text="x")
        check("refused" in said and "upstream API" not in said, f"an answer that is an error is masked like one ({said[:100]!r})")
    with bridge("--leak=Bearer abcdef0123456789", command=[sys.executable, str(TMP / "broken.py")]) as reg:
        check(not reg.ok, "(a script that is not there)")
    (TMP / "broken.py").write_text("import sys\nprint('cannot log in with password=hunter2hunter2', file=sys.stderr)\nsys.exit(3)\n", encoding="utf-8")
    with bridge(command=[sys.executable, str(TMP / "broken.py")]) as reg:
        check(not reg.ok and "cannot log in" in reg.failures["fake"] and "hunter2" not in reg.failures["fake"] + reg.log.getvalue(),
              f"one that does not come up says why, without the password ({reg.failures['fake'][:120]!r})")


def t_the_mask():
    f = getattr(log_redact, "redact_foreign", lambda s, *_a, **_k: str(s))
    for raw, hidden in {'{"api_key": "abc123def"}': "abc123def", "Authorization: Basic dXNlcjpwYXNz": "dXNlcjpwYXNz", "https://bob:hunter2@host/x": "hunter2",
                        "BRIDGE_SECRET=s3cr3tvalue": "s3cr3tvalue", "ghp_abcdefghij0123456789": "ghp_abc", "bot 123456789:" + "AAabc" + "x1" * 15: "AAabc",
                        "id 0f1e2d3c4b5a69788796a5b4c3d2e1f0aa": "0f1e2d3c", "password: hunter2": "hunter2"}.items():
        check(hidden not in f(raw), f"a key by its shape: {f(raw)!r}")
    check(f("the file D:/notes/today.md does not exist (ENOENT)") == "the file D:/notes/today.md does not exist (ENOENT)", "and a plain error is left as it is")
    long = "I will be late tonight, the train is stuck at the bridge"
    said = f("cannot parse 'I will be late tonight, the train is stu", long)
    check(said == "cannot parse '<redacted>", f"a piece of what he wrote goes like all of it, to its last letter ({said!r})")
    check(f("a\nb\x1b[31m\tc") == "a b [31m c" and len(f("word " * 500)) <= 303, "one line, and not a long one")


# ── 9. asking him ───────────────────────────────────────────────────────────
def t_he_can_be_asked():
    """The desk authorizer needs two things of a catalogue that the joint one did not have."""
    with bridge() as reg:
        c, frames = CompositeRegistry(at.build_default_registry(tier_lookup()), reg), []
        call = ToolCall(id="1", name="mcp__fake__echo", arguments={"text": "hello"})

        async def at_desk(yes):
            confirms = agent_confirm.ConfirmRegistry()

            async def hud(frame):
                frames.append(frame)
                if frame.get("status") == "awaiting_confirmation":
                    confirms.resolve(frame["confirmation_id"], yes)
            return await ar.make_desk_authorizer(c, hud, confirms, 2.0)(call)
        try:
            yes, no = asyncio.run(at_desk(True)), asyncio.run(at_desk(False))
        except AttributeError as exc:
            return check(False, f"every question about an external tool ends in an AttributeError ({exc})")
        check(yes.allowed and not no.allowed, "his yes is a yes and his no a no")
        check("echo" in frames[0]["question"] and "'fake'" in frames[0]["question"] and "hello" in str(frames[0]["details"]), f"and he reads which tool of whom, with what ({frames[0]['question']!r})")
        parked = []
        away = asyncio.run(ar.make_away_authorizer(c, lambda f: None, "goal", parked=parked, notes=[])(call))
        check(not away.allowed and parked == [], "while he is away it is refused, not put in a queue that cannot run it")
        check(c.missing_required(ToolCall(id="1", name="mcp__fake__echo", arguments={})) == ["text"] and c.to_payload(ToolCall(id="1", name="system_status", arguments={}))["action_type"] == "system_status", "his own tools as before")


if __name__ == "__main__":
    only = sys.argv[1:]
    try:
        for _name, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_") and (not only or n in only)]:
            try:
                _f()
            except Exception:  # noqa: BLE001
                check(False, f"{_name} raised")
                traceback.print_exc(file=sys.__stdout__)
    finally:                                    # also when somebody presses Ctrl+C
        _end = time.monotonic() + 3
        while (_left := ours()) and time.monotonic() < _end:
            time.sleep(0.05)
        check(_left == [], f"0 orphans: no server and nothing a server started is left ({len(_left)})")
        for _p in _left:
            print("LEFT", _p.pid, " ".join(_p.cmdline())[-200:], file=sys.__stdout__)
            _p.kill()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.stdout.flush()
    import shutil
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if _fails else 0)
