import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_health_probe.py - /health answers while the workers are busy, and a miss says why.

WHY THIS EXISTS
---------------
WP-4.8 run 170819 (desk-20261225-170819.log), 2026-12-25: the server answered 42
health probes, missed three, and was killed at 17:13:14. The log could not say why.
`probe_health` threw the reason away, and no stacks were dumped: the event loop was
alive, so its 8 s dump timer never ran out. `/health` was a sync route, which waits
for one of AnyIO's 40 worker threads, so a loop that is alive with no thread to
spare misses every probe.

The real route, the real watchdog probe and the real monitor run here. Sockets are
on 127.0.0.1 and an ephemeral port. No .env, no log rows, no J.A.R.V.I.S. started.
"""
import ast
import asyncio
import contextlib
import http.server
import io
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import time as _clock
import traceback
import types
from pathlib import Path

os.environ["JARVIS_LOG_DIR"] = tempfile.mkdtemp(prefix="jarvis-health-")
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot

import anyio  # noqa: E402
import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402

import watchdog  # noqa: E402
from modules import stall_monitor as sm  # noqa: E402

HERE = Path(__file__).resolve().parent
_n, _bad = 0, 0


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print(f"FAIL  {label}")


def health_route():
    """main.py's own handler, lifted out, so the server is never imported."""
    src = (HERE / "main.py").read_text(encoding="utf-8")
    node = next(n for n in ast.parse(src).body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "health")
    node.decorator_list = []
    ns = {"_HUD_DIST": HERE, "_GOVERNOR": None, "_DAEMON_SUPERVISOR": None, "_ORCHESTRATOR": None,
          "_BUS": None, "_COMMIT_CACHE": {"hash": "abc1234"}, "stall_monitor": sm}
    exec(compile(ast.Module([node], []), "main.py", "exec"), ns)  # noqa: S102
    return ns["health"], ast.get_source_segment(src, node)


# ── the route ────────────────────────────────────────────────────────────────

def t_health_answers_while_every_worker_thread_is_busy():
    handler, _src = health_route()
    app = FastAPI()
    app.get("/health")(handler)
    let_go = threading.Event()

    @app.get("/slow")
    def slow():
        let_go.wait(10)
        return {}

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://desk") as c:
            total = int(anyio.to_thread.current_default_thread_limiter().total_tokens)
            busy = [asyncio.create_task(c.get("/slow")) for _ in range(total)]
            while anyio.to_thread.current_default_thread_limiter().borrowed_tokens < total:
                await asyncio.sleep(0.01)
            t0 = time.perf_counter()
            try:
                r = await asyncio.wait_for(c.get("/health"), 1.5)
            except asyncio.TimeoutError:
                r = None
            took = time.perf_counter() - t0
            let_go.set()
            await asyncio.gather(*busy)
            return r, took, total

    r, took, total = asyncio.run(go())
    check(r is not None and r.status_code == 200, f"/health answers with {total}/{total} threads busy")
    check(took < 0.5, f"...at once ({took * 1000:.0f} ms)")
    body = r.json() if r is not None else {}
    check(body.get("status") == "ok" and body.get("commit") == "abc1234" and "rss_mb" in body,
          f"...with the same fields as before ({sorted(body)})")


def t_nothing_in_the_route_can_hold_the_loop():
    """An async route that waits on a lock would freeze the whole server."""
    handler, src = health_route()
    check(asyncio.iscoroutinefunction(handler), "the route runs on the event loop")
    for word in ("to_thread", "threadpool", "subprocess", "_lock", "acquire", "sleep", "requests"):
        check(word not in src, f"/health never uses {word}")


# ── the probe says why ───────────────────────────────────────────────────────

class _H(http.server.BaseHTTPRequestHandler):
    code, body, wait = 200, b'{"loop_lag_ms": 12.5}', 0.0

    def do_GET(self):  # noqa: N802
        time.sleep(self.wait)
        with contextlib.suppress(OSError):
            self.send_response(self.code)
            self.end_headers()
            self.wfile.write(self.body)

    def log_message(self, *a):
        pass


@contextlib.contextmanager
def server(**kw):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("H", (_H,), kw))
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{s.server_address[1]}/health"
    finally:
        s.shutdown()
        s.server_close()


def t_a_probe_gives_its_reason():
    with server() as url:
        got = watchdog.probe_health(url)
        check(tuple(got) == (True, 12.5, ""), f"a good answer has no reason ({got})")
    with server(code=503) as url:
        ok, lag, why = watchdog.probe_health(url)
        check(ok is False and lag is None and "503" in why, f"an HTTP error is named ({why!r})")
    with server(wait=1.0) as url:
        ok, _lag, why = watchdog.probe_health(url, timeout=0.2)
        check(ok is False and "no answer within 0.2 s" in why, f"a timeout is named, with its limit ({why!r})")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ok, _lag, why = watchdog.probe_health(f"http://127.0.0.1:{port}/health", timeout=3.0)
    check(ok is False and "no answer within" not in why and ("refused" in why.lower() or "10061" in why),
          f"a closed port is not called a timeout ({why!r})")


def _run_watchdog(results):
    """watchdog.main() with a fake child and fake probes. -> its log lines."""
    said, clock = [], [1000.0]
    done = threading.Event()

    class Child:
        returncode = None

        def poll(self):
            return self.returncode

    child, feed = Child(), iter(results)

    def probe(_url, *a, **k):
        try:
            return next(feed)
        except StopIteration:
            done.set()
            return True, 0.0, ""

    def kill(proc):
        proc.returncode = 1
        done.set()

    class Clock:
        time = staticmethod(lambda: clock[0])
        strftime = staticmethod(_clock.strftime)
        monotonic = staticmethod(lambda: clock[0])

        @staticmethod
        def sleep(s):
            clock[0] += max(s, 1.0)

    keep = {k: watchdog.__dict__[k] for k in
            ("log", "probe_health", "_terminate_child", "_notify_owner_restart", "_notify_owner_down",
             "_start_control_server", "time", "_shutdown_event", "subprocess", "signal")}
    watchdog.log = said.append
    watchdog.probe_health = probe
    watchdog._terminate_child = kill
    watchdog._notify_owner_restart = lambda *_a: None
    watchdog._notify_owner_down = lambda *_a: None
    watchdog._start_control_server = lambda: None
    watchdog.time = Clock
    watchdog._shutdown_event = done
    watchdog.signal = types.SimpleNamespace(signal=lambda *a: None, SIGINT=2, SIGTERM=15)
    watchdog.subprocess = types.SimpleNamespace(
        Popen=lambda *a, **k: child, CREATE_NEW_PROCESS_GROUP=0)
    try:
        watchdog.main([])
    finally:
        watchdog.__dict__.update(keep)
    return said


def t_every_miss_is_logged_with_its_reason():
    miss = (False, None, "no answer within 3.0 s")
    said = _run_watchdog([(True, 1.0, ""), miss, (True, 1.0, ""), miss, miss, (False, None, "HTTP 500")])
    lines = [ln for ln in said if "/health probe failed" in ln]
    check(len(lines) == 4, f"four misses, four lines ({lines})")
    check(len(lines) == 4 and "1/3" in lines[0] and "1/3" in lines[1] and "2/3" in lines[2] and "3/3" in lines[3],
          "...each with its place in the count")
    check(len(lines) == 4 and "no answer within 3.0 s" in lines[0] and "HTTP 500" in lines[3],
          "...and its own reason")
    kill = [ln for ln in said if "terminating for respawn" in ln]
    check(len(kill) == 1 and "3 consecutive /health probe failures" in kill[0] and "HTTP 500" in kill[0],
          f"the restart line names the last reason ({kill})")

    said = _run_watchdog([miss, miss, (True, 1.0, "")])
    lines = [ln for ln in said if "/health probe failed" in ln]
    check(len(lines) == 2 and all("booting" in ln for ln in lines) and not any("/3" in ln for ln in lines),
          f"a miss before the first answer is logged as booting, not counted ({lines})")


# ── the stacks ───────────────────────────────────────────────────────────────

def child(body, timeout=30.0):
    """`body` in a fresh interpreter: faulthandler writes to a real descriptor."""
    fd, path = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    code = textwrap.dedent(f"""
        import asyncio, sys, threading, time
        sys.path.insert(0, {str(HERE)!r})
        import anyio
        from concurrent.futures import ThreadPoolExecutor
        from modules import stall_monitor as sm
        out = open({path!r}, "w", encoding="utf-8")
        gate = threading.Event()
        def stuck_in_a_worker():
            gate.wait(8)
        def dumps():
            out.flush()
            return open({path!r}, encoding="utf-8").read().count("worker threads exhausted")
    """) + textwrap.dedent(body)
    try:
        p = subprocess.run([sys.executable, "-c", code], cwd=str(HERE), capture_output=True,
                           text=True, timeout=timeout, env={**os.environ, "PYTHONUTF8": "1"})
        return p.returncode, Path(path).read_text(encoding="utf-8", errors="replace"), p.stderr[-400:]
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)


ANYIO = """
    async def main():
        mon = sm.StallMonitor(timeout=20, interval=0.1, file=out)
        mon.start()
        lim = anyio.to_thread.current_default_thread_limiter()
        lim.total_tokens = 3
        jobs = [asyncio.create_task(anyio.to_thread.run_sync(stuck_in_a_worker)) for _ in range(%d)]
        await asyncio.sleep(1.0)
        gate.set()
        await asyncio.gather(*jobs)
        await mon.stop()
    asyncio.run(main())
"""


def t_a_full_worker_pool_dumps_every_stack():
    rc, text, err = child(ANYIO % 5)
    check(rc == 0, f"AnyIO's pool, full: the child ends cleanly ({err})")
    check("worker threads exhausted" in text and "AnyIO 3/3 busy, 2 waiting" in text,
          f"...the log names the pool and its numbers ({text[:160]!r})")
    check("stuck_in_a_worker" in text and "most recent call first" in text,
          "...and the stacks show what the threads are stuck in")
    check(text.count("worker threads exhausted") == 1, "...once, not on every beat")

    rc, text, err = child("""
        async def main():
            loop = asyncio.get_running_loop()
            loop.set_default_executor(ThreadPoolExecutor(2))
            mon = sm.StallMonitor(timeout=20, interval=0.1, file=out)
            mon.start()
            jobs = [asyncio.create_task(asyncio.to_thread(stuck_in_a_worker)) for _ in range(6)]
            await asyncio.sleep(1.0)
            gate.set()
            await asyncio.gather(*jobs)
            await mon.stop()
        asyncio.run(main())
    """)
    check(rc == 0 and "asyncio 2/2 busy, 4 waiting" in text and "stuck_in_a_worker" in text,
          f"so does asyncio's own pool, where the voice loop and the brain run ({text[:160]!r} {err})")


def t_a_busy_but_working_pool_is_quiet():
    rc, text, err = child(ANYIO % 3)
    check(rc == 0 and text == "", f"every thread busy with nobody waiting: no dump ({text[:160]!r} {err})")
    rc, text, err = child("""
        async def main():
            mon = sm.StallMonitor(timeout=20, interval=0.3, file=out)
            mon.start()
            anyio.to_thread.current_default_thread_limiter().total_tokens = 2
            for _ in range(3):                     # bursts shorter than two beats
                await asyncio.gather(*[anyio.to_thread.run_sync(time.sleep, 0.05) for _ in range(6)])
                await asyncio.sleep(0.35)
            await mon.stop()
        asyncio.run(main())
    """)
    check(rc == 0 and text == "", f"a short burst is not exhaustion ({text[:160]!r} {err})")


def t_a_health_route_that_goes_silent_dumps_before_the_kill():
    """Run 170819's own case: the loop was alive and nothing was ever dumped."""
    rc, text, err = child("""
        async def main():
            mon = sm.StallMonitor(timeout=20, interval=0.05, file=out, silence=0.5)
            mon.start()
            for _ in range(6):
                sm.note_health()
                await asyncio.sleep(0.1)
            await asyncio.sleep(1.2)
            await mon.stop()
        asyncio.run(main())
    """)
    check(rc == 0 and text.count("/health has not answered") == 1 and "most recent call first" in text,
          f"probes that stop arriving: one dump, with the loop alive ({text[:160]!r} {err})")
    rc, text, err = child("""
        async def main():
            mon = sm.StallMonitor(timeout=20, interval=0.05, file=out, silence=0.5)
            mon.start()
            sm.note_health()
            await asyncio.sleep(1.2)
            await mon.stop()
        asyncio.run(main())
    """)
    check(rc == 0 and text == "", f"one lone call is not a watchdog: no dump ({text[:160]!r} {err})")
    check(watchdog.PROBE_INTERVAL_S * 2 < getattr(sm, "HEALTH_SILENCE_S", 0) < watchdog.PROBE_INTERVAL_S * 3,
          "the limit falls after two missed probes and before the third, which kills")


if __name__ == "__main__":
    for _name, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_name} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
