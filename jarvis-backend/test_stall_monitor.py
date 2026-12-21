"""Harness: the stall monitor and boot-phase markers (modules/stall_monitor.py).

WHY THIS EXISTS
---------------
Desk run 2026-12-21 22:45-22:55 (desk-20261221-224514.log): the watchdog
killed the server three times in ten minutes, each time because /health
stopped answering at all (watchdog.log:750, :754, :758). The log showed
where each wedge began - a face scan, an index rebuild, a boot after the
pygame import - but never which call it was stuck in.

faulthandler's timer runs on its own C thread and dumps every Python thread's
stack without needing the GIL, so it still fires when native code holds the
interpreter. A heartbeat on the event loop keeps re-arming it; when the loop
stops beating, the stacks land in the desk log.

No network, no camera, no audio. The real faulthandler timer is exercised in
child processes, so a dump can never land in this harness's own output.
"""
import modules.utf8_stdout  # noqa: F401  -- must be first

import ast
import io
import os
import subprocess
import sys
import tempfile
import textwrap
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _child(body: str, timeout: float = 30.0) -> tuple[int, str]:
    """Run `body` in a fresh interpreter whose faulthandler file is a temp
    file. -> (returncode, what faulthandler wrote)."""
    fd, path = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    code = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(HERE)!r})
        from modules import stall_monitor as sm
        out = open({path!r}, "w")
    """) + textwrap.dedent(body)
    try:
        p = subprocess.run([sys.executable, "-c", code], cwd=str(HERE),
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, Path(path).read_text(encoding="utf-8", errors="replace")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ── 1 · boot-phase markers ───────────────────────────────────────────────────

def test_a_phase_line_has_elapsed_time_wall_clock_and_name():
    from modules import stall_monitor as sm
    line = sm.format_phase("speaker / pygame mixer", 1.5, wall="22:51:14")
    check(line == "[PHASE +   1.50s 22:51:14] speaker / pygame mixer",
          f"the phase line is exact and greppable: {line!r}")


def test_mark_writes_one_line_and_never_raises():
    from modules import stall_monitor as sm
    out = io.StringIO()
    line = sm.mark("memory / Chroma open", out=out)
    said = out.getvalue()
    check(said == line + "\n" and line.startswith("[PHASE +") and line.endswith("memory / Chroma open"),
          f"mark() prints exactly its line: {said!r}")

    class Broken:
        def write(self, _):
            raise OSError("closed")

        def flush(self):
            raise OSError("closed")

    try:
        sm.mark("server ready", out=Broken())
        ok = True
    except Exception:
        ok = False
    check(ok, "a broken log stream never takes the boot down with it")


# ── 2 · the faulthandler timer ───────────────────────────────────────────────

def test_arm_refuses_a_stream_with_no_file_descriptor():
    from modules import stall_monitor as sm
    check(sm.arm(5.0, file=io.StringIO()) is False,
          "faulthandler needs a real descriptor; a StringIO is refused, not crashed on")
    sm.cancel()


def test_a_wedged_loop_dumps_every_thread_stack():
    rc, dumped = _child("""
        import asyncio, time

        def _wedge_in_native_code():
            time.sleep(2.0)          # holds the loop exactly like a blocking call

        async def main():
            mon = sm.StallMonitor(timeout=0.6, interval=0.2, file=out)
            mon.start()
            await asyncio.sleep(0.5)  # a few healthy beats first
            _wedge_in_native_code()
            await mon.stop()

        asyncio.run(main())
    """)
    check(rc == 0, f"the child exits cleanly after the wedge (rc={rc})")
    check("most recent call first" in dumped, f"the stall dumped a traceback: {dumped[:200]!r}")
    check("_wedge_in_native_code" in dumped,
          "...and it names the function the loop was stuck in")


def test_a_healthy_loop_never_dumps_and_stop_cancels_the_timer():
    rc, dumped = _child("""
        import asyncio, time

        async def main():
            mon = sm.StallMonitor(timeout=0.8, interval=0.2, file=out)
            mon.start()
            for _ in range(15):
                await asyncio.sleep(0.1)  # 1.5 s of normal, beating work
            await mon.stop()
            print("beats", mon.beats)

        asyncio.run(main())
        time.sleep(1.5)                  # well past the timeout: must stay silent
    """)
    check(rc == 0, f"the child exits cleanly (rc={rc})")
    check(dumped == "", f"no dump during normal operation or after stop(): {dumped[:200]!r}")


def test_the_boot_guard_fires_on_a_hung_import_and_is_replaced_by_the_heartbeat():
    rc, dumped = _child("""
        import time
        sm.arm_boot_guard(0.5, file=out)
        def _hung_import():
            time.sleep(1.2)
        _hung_import()
        sm.cancel()
    """)
    check(rc == 0 and "_hung_import" in dumped,
          f"a boot that hangs before the loop runs is dumped too: {dumped[:160]!r}")
    rc2, dumped2 = _child("""
        import asyncio, time
        sm.arm_boot_guard(0.6, file=out)
        async def main():
            mon = sm.StallMonitor(timeout=5.0, interval=0.2, file=out)
            mon.start()              # replaces the boot guard's short timer
            await asyncio.sleep(1.2)
            await mon.stop()
        asyncio.run(main())
    """)
    check(rc2 == 0 and dumped2 == "",
          f"a boot that reaches the loop in time never dumps: {dumped2[:160]!r}")


# ── 3 · wiring ───────────────────────────────────────────────────────────────

def _src(name):
    return (HERE / name).read_text(encoding="utf-8")


def test_main_arms_the_guard_before_the_heavy_imports_and_runs_the_heartbeat():
    src = _src("main.py")
    guard = src.find("stall_monitor.arm_boot_guard(")
    speaker = src.find("\nimport speaker")
    check(guard != -1 and speaker != -1 and guard < speaker,
          "the boot guard is armed before `import speaker` (where Start 3 hung)")
    for phase in ("speaker / pygame mixer", "memory / Chroma open", "brain", "server ready"):
        check(f'stall_monitor.mark("{phase}' in src, f"main.py marks the phase {phase!r}")
    tree = ast.parse(src)
    life = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    body = ast.unparse(life)
    y = body.find("yield")
    start = body.find("StallMonitor(")
    stop = body.find("_STALL_MONITOR.stop()")
    check(-1 < start < y, "the heartbeat starts in lifespan, before the server reports ready")
    check(y < stop, "...and is stopped on shutdown, cancelling the timer")


def test_the_router_and_the_face_scan_mark_their_slow_steps():
    router = _src("modules/action_router.py")
    check("stall_monitor.mark(" in router and "embedder" in router,
          "action_router marks the embedder load and the index rebuild")
    vision = _src("vision.py")
    check(vision.count("stall_monitor.mark(") >= 2,
          "the face scan marks the camera open and the verdict")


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
