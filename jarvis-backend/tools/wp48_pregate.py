"""wp48_pregate.py -- the non-physical half of the WP-4.8 live gate.

Run against a LIVE backend (start it first; this script boots nothing):

    venv\\Scripts\\python.exe tools\\wp48_pregate.py

  a) /health is 200, every daemon is `running`, loop_lag_ms < 50
  b) /ws: the first frame is sys.hello; hud.command ping round-trips in < 20 ms (p95)
  c) screen.context follows a real foreground change within 2 s (tools/sc_latency.py;
     steals focus briefly -- skip with --no-focus)
  d) hud.command stop is handled cleanly: the socket survives and still answers.
     If he happens to be speaking, stop -> speech.interrupted is timed as well.

It needs no microphone and no camera. It does NOT prove barge-in mid-speech
unless he was speaking; `d.speech_active` says which case was measured.
Prints one JSON document; exit code 0 only when every check passed. No window
title is printed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import urllib.request

import websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sc_latency  # noqa: E402

LAG_LIMIT_MS = 50.0
PING_LIMIT_MS = 20.0
PINGS = 60
_OK = ("running", "ok", "alive")


def _state(v) -> str:
    return str(v.get("state") if isinstance(v, dict) else v)


def get_health(base: str):
    t0 = time.perf_counter()
    with urllib.request.urlopen(base + "/health", timeout=5) as r:
        body = json.loads(r.read().decode())
        return r.status, body, (time.perf_counter() - t0) * 1000


def check_health(base: str, settle_s: float = 90.0, samples: int = 15) -> dict:
    deadline = time.time() + settle_s
    status, body, _ = get_health(base)
    while time.time() < deadline:
        status, body, _ = get_health(base)
        d = body.get("daemons") or {}
        if d and all(_state(v).lower() in _OK for v in d.values()):
            break
        time.sleep(2)
    lags, http_ms = [], []
    for _ in range(samples):
        _s, b, ms = get_health(base)
        lags.append(b.get("loop_lag_ms"))
        http_ms.append(ms)
        time.sleep(1)
    nums = [x for x in lags if isinstance(x, (int, float)) and not isinstance(x, bool)]
    daemons = body.get("daemons") or {}
    not_running = {k: _state(v) for k, v in daemons.items() if _state(v).lower() not in _OK}
    return {
        "status": status, "daemon_count": len(daemons), "not_running": not_running,
        "restarts": sum(int(v.get("restarts") or 0) for v in daemons.values()
                        if isinstance(v, dict)),
        "loop_lag_ms_max": round(max(nums), 3) if nums else None,
        "loop_lag_ms_median": round(statistics.median(nums), 3) if nums else None,
        "health_http_ms_median": round(statistics.median(http_ms), 1),
        "voice_state": body.get("voice_state"), "commit": body.get("commit"),
        "rss_mb": body.get("rss_mb"), "bus": body.get("bus"),
        "PASS": status == 200 and bool(daemons) and not not_running
        and bool(nums) and max(nums) < LAG_LIMIT_MS,
    }


async def check_ws(ws_url: str) -> dict:
    out: dict = {}
    frames: list = []
    t_connect = time.perf_counter()
    async with websockets.connect(ws_url, origin=sc_latency.ORIGIN, max_size=None) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), 5))
        t_first = time.perf_counter()
        pending: dict = {}
        pongs: list = []
        closed = asyncio.Event()

        async def reader() -> None:
            try:
                async for raw in ws:
                    now = time.perf_counter()
                    try:
                        f = json.loads(raw)
                    except Exception:  # noqa: BLE001
                        continue
                    frames.append((now, f))
                    if f.get("ev") == "sys.pong":
                        t = (f.get("p") or {}).get("t")
                        if t in pending:
                            pongs.append((now - pending.pop(t)) * 1000)
            except Exception:  # noqa: BLE001
                pass
            finally:
                closed.set()

        task = asyncio.create_task(reader())

        async def ping(key: str) -> None:
            pending[key] = time.perf_counter()
            await ws.send(json.dumps({"ev": "hud.command",
                                      "p": {"cmd": "ping", "args": {"t": key}}}))

        # b) 10 pings a second -- the intake limit is 20/s
        for i in range(PINGS):
            await ping(f"p{i}")
            await asyncio.sleep(0.1)
        await asyncio.sleep(0.5)
        srt = sorted(pongs)
        p95 = srt[max(0, int(len(srt) * 0.95) - 1)] if srt else None
        out["b"] = {
            "first_frame_ev": first.get("ev"),
            "connect_to_first_frame_ms": round((t_first - t_connect) * 1000, 1),
            "pings_sent": PINGS, "pongs": len(pongs),
            "rtt_ms_min": round(min(pongs), 2) if pongs else None,
            "rtt_ms_median": round(statistics.median(pongs), 2) if pongs else None,
            "rtt_ms_p95": round(p95, 2) if p95 is not None else None,
            "rtt_ms_max": round(max(pongs), 2) if pongs else None,
            "PASS": first.get("ev") == "sys.hello" and len(pongs) == PINGS
            and p95 is not None and p95 < PING_LIMIT_MS,
        }

        # d) stop
        mark = len(frames)
        speaking = False
        for _t, f in frames:
            if f.get("ev") == "speech.start":
                speaking = True
            elif f.get("ev") in ("speech.end", "speech.interrupted"):
                speaking = False
        t_stop = time.perf_counter()
        await ws.send(json.dumps({"ev": "hud.command", "p": {"cmd": "stop"}}))
        await asyncio.sleep(1.5)
        await ping("post-stop")
        await asyncio.sleep(0.5)
        after = frames[mark:]
        interrupted = [(t, f) for t, f in after if f.get("ev") == "speech.interrupted"]
        echoed = any(f.get("ev") == "hud.command" for _t, f in after)
        alive = "post-stop" not in pending and not closed.is_set()
        out["d"] = {
            "speech_active": speaking,
            "stop_reached_bus": echoed,
            "stop_to_interrupted_ms": round((interrupted[0][0] - t_stop) * 1000, 1)
            if interrupted else None,
            "socket_alive_after_stop": alive,
            "PASS": alive and echoed and (bool(interrupted) or not speaking),
        }
        task.cancel()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--no-focus", action="store_true",
                    help="skip check (c); it takes keyboard focus for a few seconds")
    a = ap.parse_args()
    ws_url = "ws" + a.base[4:] + "/ws"
    results: dict = {"a": check_health(a.base)}
    results.update(asyncio.run(check_ws(ws_url)))
    if a.no_focus:
        results["c"] = {"skipped": True, "PASS": None}
    else:
        results["c"] = asyncio.run(sc_latency.measure(ws_url))
    _s, b, _ = get_health(a.base)
    results["health_after"] = {"loop_lag_ms": b.get("loop_lag_ms"),
                               "voice_state": b.get("voice_state"), "rss_mb": b.get("rss_mb")}
    results["PASS"] = all(results[k]["PASS"] is not False for k in "abcd") and \
        all(results[k]["PASS"] for k in "abd")
    print(json.dumps(dict(sorted(results.items())), indent=2, default=str))
    return 0 if results["PASS"] else 1


if __name__ == "__main__":
    sys.exit(main())
