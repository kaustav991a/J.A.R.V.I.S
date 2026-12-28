"""Harness for WP-3.6: modules/controllers.py + the device-configuration changes in
action_engine.py / modules/tv_agent.py. Fakes only: no network, ADB, mDNS, or real
app launch."""
import modules.utf8_stdout  # noqa: F401

import ast
import asyncio
import os
import re
import sys
import tempfile
import traceback
from types import SimpleNamespace

from modules import tv_agent
from modules.contracts import ActionResult, Ev
from modules.controllers import EngineController

BACKEND = os.path.dirname(os.path.abspath(__file__))
passed = 0
total = 0


def check(cond, label):
    global passed, total
    total += 1
    if cond:
        passed += 1
    else:
        print(f"FAILED: {label}")


def group(fn):
    try:
        fn()
    except Exception:
        global total
        total += 1
        print(f"FAILED: {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)


class FakeBus:
    def __init__(self):
        self.events = []

    def publish(self, evt):
        self.events.append(evt)
        return evt

    publish_threadsafe = publish


class FakeEngine:
    def __init__(self, out="done, sir.", exc=None, failing=False):
        self.out, self.exc, self.failing = out, exc, failing
        self.calls = []

    async def execute_with_retry(self, payload, return_meta=False, trace_id=None, **kw):
        self.calls.append((payload, trace_id, kw))
        if self.exc:
            raise self.exc
        return self.out

    def _is_failure(self, result, action_type=None):
        return self.failing


def run_ctl(ctl, tool="launch_app", args=None, trace="t1"):
    return asyncio.run(ctl.execute(tool, args or {"target": "notepad"},
                                   trace_id=trace, user="KAUSTAV"))


def test_sentinels():
    cases = {
        "GOVERNANCE_BLOCKED:delete_file": ("GOVERNANCE_BLOCKED", True),
        "GOVERNANCE_CONFIRM:x:abc": ("GOVERNANCE_CONFIRM", True),
        "TIER_BLOCKED:launch_app": ("TIER_BLOCKED", True),
        "Validation Error: bad shape": ("VALIDATION_ERROR", False),
        "Access denied to that path": ("ACCESS_DENIED", True),
    }
    for text, (sentinel, denied) in cases.items():
        r = run_ctl(EngineController(FakeEngine(out=text), bus=FakeBus()))
        check(not r.ok and r.sentinel == sentinel and r.denied == denied and not r.verified,
              f"sentinel {sentinel} maps")
    r = run_ctl(EngineController(FakeEngine(out="Opening Notepad."), bus=FakeBus()),
                tool="web_search", args={"target": "x"})
    check(r.ok and r.sentinel is None and not r.verified and r.evidence == [],
          "plain success with no observer is unverified")
    r = run_ctl(EngineController(FakeEngine(out="I couldn't open it", failing=True),
                                 bus=FakeBus()), tool="web_search")
    check(not r.ok and r.error, "engine failure phrase -> ok False")
    check(ActionResult.from_engine_output("x", tool="t", action_type="a").ok,
          "from_engine_output still ok for plain text")


def test_verification():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "note.txt")
        open(path, "w").write("hi")
        ctl = EngineController(FakeEngine(), bus=FakeBus())
        r = run_ctl(ctl, "workspace_write", {"target": f"{path}|hi"})
        check(r.ok and r.verified and any("True" in e for e in r.evidence),
              "file exists -> verified with evidence")
        r = run_ctl(ctl, "workspace_write", {"target": f"{os.path.join(d, 'nope.txt')}|hi"})
        check(r.ok and not r.verified and r.evidence, "file missing -> unverified")
        r = run_ctl(ctl, "workspace_write", {"target": "no-pipe"})
        check(r.ok and not r.verified, "unparseable write target -> unverified")

    ctl = EngineController(FakeEngine(), bus=FakeBus(),
                           window_resolver=lambda n: {"hwnd": 7, "pid": 9})
    r = run_ctl(ctl, "launch_app", {"target": "notepad"})
    check(r.verified and "hwnd=7" in r.evidence[0], "window resolved -> verified")
    ctl = EngineController(FakeEngine(), bus=FakeBus(), window_resolver=lambda n: None)
    r = run_ctl(ctl, "launch_app", {"target": "notepad"})
    check(r.ok and not r.verified, "no window -> unverified")

    def boom(n):
        raise RuntimeError("win32 down")
    r = run_ctl(EngineController(FakeEngine(), bus=FakeBus(), window_resolver=boom),
                "launch_app", {"target": "notepad"})
    check(r.ok and not r.verified and "observation failed" in r.evidence[0],
          "observer exception -> unverified, not a crash")

    on = {"status": "online", "power": "on", "app": "Netflix"}
    r = run_ctl(EngineController(FakeEngine(), bus=FakeBus(), tv_readback=lambda: on),
                "tv_control", {"target": "mute"})
    check(r.verified and "power=on" in r.evidence[0], "TV readback on -> verified")
    off = {"status": "offline", "power": "off", "app": "none"}
    r = run_ctl(EngineController(FakeEngine(), bus=FakeBus(), tv_readback=lambda: off),
                "tv_control", {"target": "mute"})
    check(r.ok and not r.verified, "TV readback offline -> unverified")
    r = run_ctl(EngineController(FakeEngine(), bus=FakeBus(), tv_readback=lambda: None),
                "tv_control", {"target": "mute"})
    check(r.ok and not r.verified, "TV readback empty -> unverified")
    # The power key is a toggle: "on" after a power command could be a power-off
    # that never landed, so a readback is not evidence the command took effect.
    r = run_ctl(EngineController(FakeEngine(), bus=FakeBus(), tv_readback=lambda: on),
                "tv_control", {"target": "power off"})
    check(r.ok and not r.verified and "not observable" in r.evidence[0],
          "TV power command -> unverified even when the readback says on")

    custom = EngineController(FakeEngine(), bus=FakeBus(),
                              observers={"web_search": lambda a, o: (True, ["seen"])})
    r = run_ctl(custom, "web_search", {"target": "q"})
    check(r.verified and r.evidence == ["seen"], "injected observer honoured")


def test_events():
    bus = FakeBus()
    r = run_ctl(EngineController(FakeEngine(), bus=bus), trace="trace-xyz")
    types = [e.type for e in bus.events]
    check(types == [Ev.TOOL_START, Ev.TOOL_RESULT], f"start then result, got {types}")
    ids = {e.corr for e in bus.events} | {e.payload["trace_id"] for e in bus.events}
    check(ids == {"trace-xyz"} and r.trace_id == "trace-xyz", "one trace_id everywhere")
    check(bus.events[1].payload["verified"] is False, "result event carries verified")

    bus = FakeBus()
    r = run_ctl(EngineController(FakeEngine(exc=RuntimeError("kaput")), bus=bus), trace="t9")
    check(not r.ok and "kaput" in (r.error or ""), "engine exception -> ok False")
    check([e.type for e in bus.events] == [Ev.TOOL_START, Ev.TOOL_RESULT]
          and bus.events[1].payload["ok"] is False, "TOOL_RESULT still published on exception")

    class DeadBus:
        def publish(self, evt):
            raise RuntimeError("no bus")
    r = run_ctl(EngineController(FakeEngine(), bus=DeadBus()))
    check(r.ok, "a broken bus does not fail the tool")


def _with_settings(value):
    tv_agent.get_settings = lambda: SimpleNamespace(jarvis_tv_ip=value)


def test_resolver():
    orig = tv_agent.get_settings
    try:
        calls = []
        _with_settings("10.1.2.3:4444")
        ep = tv_agent.resolve_tv_endpoint(discover=lambda t: calls.append(t) or [])
        check(ep == ("10.1.2.3", 4444) and not calls, "settings IP (with port) used, no discovery")
        _with_settings("10.1.2.3")
        check(tv_agent.resolve_tv_endpoint(discover=lambda t: []) == ("10.1.2.3", 5555),
              "settings IP without port gets 5555")
        _with_settings("")
        calls.clear()
        ep = tv_agent.resolve_tv_endpoint(
            discover=lambda t: calls.append(t) or [("10.9.9.9", 3333, "2KTV-x")])
        check(ep == ("10.9.9.9", 3333) and len(calls) == 1 and 0 < calls[0] <= 5.0,
              "empty setting -> bounded discovery used")
        check(tv_agent.resolve_tv_endpoint(discover=lambda t: []) is None,
              "nothing discovered -> None, no invented address")

        def boom(t):
            raise OSError("mdns down")
        check(tv_agent.resolve_tv_endpoint(discover=boom) is None, "discovery error -> None")

        # TVAgent shares the resolver's config reader and fails honestly.
        agent = object.__new__(tv_agent.TVAgent)
        import threading
        agent._lock = threading.Lock()
        agent._device = None
        agent._cached_host = None
        agent._cached_port = None
        orig_disc = tv_agent._discover_tv_candidates
        tv_agent._discover_tv_candidates = lambda timeout_s=5.0: []
        try:
            ok, msg = agent._establish_session_locked(allow_discovery=True)
            check(not ok and "No TV" in msg, "TVAgent: unset+undiscovered -> honest failure")
            ok, msg = agent._establish_session_locked(allow_discovery=False)
            check(not ok and "No TV" in msg, "TVAgent: unset, no discovery -> honest failure")
        finally:
            tv_agent._discover_tv_candidates = orig_disc
    finally:
        tv_agent.get_settings = orig


def test_engine_tv_and_chrome():
    import action_engine as ae
    eng = object.__new__(ae.ActionEngine)
    eng.adb_device = None
    eng.signer = None
    eng.tv_ip = ""
    eng.tv_port = 5555
    eng._tv_ip_discovered = False
    eng._tv_failure = ""
    eng.tv_config_file = os.path.join(tempfile.gettempdir(), "never-written-tv.json")

    orig_resolve = ae.resolve_tv_endpoint
    orig_dev = ae.AdbDeviceTcp
    try:
        ae.resolve_tv_endpoint = lambda **kw: None
        check(eng._connect_tv() is False, "unset+undiscovered -> connect False")
        msg = eng._control_tv("mute")
        check("unable to reach" in msg.lower() and "no tv is configured" in msg.lower(),
              f"honest 'no TV configured' text, got {msg!r}")
        check(eng._is_failure(msg, "tv_control"), "that text trips the engine failure detector")
        check("done" not in msg.lower(), "never claims done")

        class DeadDevice:
            available = False

            def __init__(self, *a, **k):
                self.addr = a

            def connect(self, **k):
                raise OSError("no route")
        ae.AdbDeviceTcp = DeadDevice
        ae.resolve_tv_endpoint = lambda **kw: ("10.5.5.5", 6000)
        eng._sweep_for_tv = lambda: None
        check(eng._connect_tv() is False and eng.tv_ip == "" and not eng._tv_ip_discovered,
              "unreachable discovered TV -> False and the stale address is dropped")
        msg = eng._control_tv("mute")
        check("did not respond" in msg and eng._is_failure(msg, "tv_control"),
              f"unreachable TV is stated plainly, got {msg!r}")

        # configured address goes straight to connect (no discovery call)
        seen = []
        ae.resolve_tv_endpoint = lambda **kw: seen.append(1) or ("0.0.0.0", 1)
        eng.tv_ip = "10.7.7.7"
        eng._connect_tv()
        check(not seen, "configured engine.tv_ip skips discovery")
    finally:
        ae.resolve_tv_endpoint = orig_resolve
        ae.AdbDeviceTcp = orig_dev

    eng.tv_ip = ""
    check(eng.get_tv_status() == {"status": "offline", "power": "off", "app": "none"},
          "unset TV status is offline without a discovery browse")

    # Chrome resolves through AppIndexer
    from modules import os_agent
    real_get = os_agent.AppIndexer.get
    try:
        class FakeIdx:
            def __init__(self, ret):
                self.ret = ret
                self.asked = []

            def resolve(self, q):
                self.asked.append(q)
                if isinstance(self.ret, Exception):
                    raise self.ret
                return self.ret
        idx = FakeIdx(("chrome", "D:\\fake\\chrome.exe"))
        os_agent.AppIndexer.get = classmethod(lambda cls: idx)
        check(eng._resolve_chrome_path() == "D:\\fake\\chrome.exe" and idx.asked == ["chrome"],
              "Chrome path resolved through AppIndexer.resolve")
        idx.ret = (None, None)
        check(eng._resolve_chrome_path() == ae.ActionEngine._CHROME_FALLBACK_PATH,
              "unresolved -> existing path as fallback")
        idx.ret = RuntimeError("index broken")
        check(eng._resolve_chrome_path() == ae.ActionEngine._CHROME_FALLBACK_PATH,
              "resolver error -> existing path as fallback")
    finally:
        os_agent.AppIndexer.get = real_get


def test_source_pins():
    for rel in ("action_engine.py", os.path.join("modules", "tv_agent.py")):
        text = open(os.path.join(BACKEND, rel), encoding="utf-8").read()
        check(not re.search(r"192\.168\.\d+\.\d+", text), f"no hard-coded TV IP literal in {rel}")
        check("os.getenv(\"JARVIS_TV_IP\"" not in text, f"{rel} reads the TV IP via settings")
    for rel in (os.path.join("modules", "android_tv_agent.py"),
                os.path.join("modules", "gui_agent.py")):
        src = open(os.path.join(BACKEND, rel), encoding="utf-8").read()
        doc = ast.get_docstring(ast.parse(src)) or ""
        check(doc.startswith("DEPRECATED"), f"{rel} module docstring is marked DEPRECATED")
    check(os.path.exists(os.path.join(BACKEND, "test_android_tv_agent.py")),
          "deprecated agent's harness kept")


if __name__ == "__main__":
    for g in (test_sentinels, test_verification, test_events, test_resolver,
              test_engine_tv_and_chrome, test_source_pins):
        group(g)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
