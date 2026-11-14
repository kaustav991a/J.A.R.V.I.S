"""Soak probe for tracker item 3.3: sample the running backend's /health, append
one JSON line per sample, and summarise drift.

    venv\\Scripts\\python.exe tools\\soak_probe.py [--url URL] [--interval 60] [--out FILE] [--once]
    venv\\Scripts\\python.exe tools\\soak_probe.py --summarise logs\\soak-20261114.jsonl

GET only, bounded timeouts, never raises on a down backend (records {"up": false}).
A field /health does not carry is recorded as null - never invented. Process RSS
is read from /health (rss_mb / rss / process.rss_mb / memory.rss_mb); if absent
it is looked up in /api/telemetry under the same names. (Telemetry's own `ram`
figures are machine-wide, not this process, so they are NOT used as RSS.)
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))      # so `modules` imports when run from tools/

import modules.utf8_stdout  # noqa: E402,F401
import argparse  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402

from modules.config import BACKEND_DIR  # noqa: E402

DEFAULT_URL = "http://127.0.0.1:8000/health"
TIMEOUT_S = 5.0


def http_get_json(url: str, timeout: float = TIMEOUT_S):
    """GET `url` -> parsed dict, or None on any failure."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except Exception:                                   # noqa: BLE001 - a down backend is data
        return None


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _find_rss(d):
    if not isinstance(d, dict):
        return None
    for k in ("rss_mb", "process_rss_mb"):
        if _num(d.get(k)) is not None:
            return _num(d[k])
    if _num(d.get("rss")) is not None:                  # bytes
        return round(_num(d["rss"]) / (1024 * 1024), 2)
    for sub in ("process", "memory"):
        got = _find_rss(d.get(sub)) if isinstance(d.get(sub), dict) else None
        if got is not None:
            return got
    return None


def _bus_drops(bus):
    if not isinstance(bus, dict):
        return None
    vals = [_num(v) for k, v in bus.items() if "drop" in str(k).lower()]
    vals = [v for v in vals if v is not None]
    return sum(vals) if vals else None


def build_sample(health, telemetry=None, now=None) -> dict:
    now = time.time() if now is None else now
    s = {"t": round(now, 3), "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))}
    if not isinstance(health, dict):
        s["up"] = False
        return s
    s["up"] = True
    rss = _find_rss(health)
    if rss is None:
        rss = _find_rss(telemetry)
    s["rss_mb"] = rss
    s["loop_lag_ms"] = _num(health.get("loop_lag_ms"))
    daemons = health.get("daemons")
    if isinstance(daemons, dict):
        s["daemons"] = {n: (d.get("state") if isinstance(d, dict) else d) for n, d in daemons.items()}
        rs = [_num(d.get("restarts")) for d in daemons.values() if isinstance(d, dict)]
        rs = [r for r in rs if r is not None]
        s["restarts"] = sum(rs) if rs else None
    else:
        s["daemons"] = None
        s["restarts"] = None
    s["bus_drops"] = _bus_drops(health.get("bus"))
    s["voice_state"] = health.get("voice_state")
    s["commit"] = health.get("commit")
    return s


def probe(url: str, fetch=http_get_json, now=None) -> dict:
    health = fetch(url, TIMEOUT_S)
    telemetry = None
    if isinstance(health, dict) and _find_rss(health) is None:
        base = url.rsplit("/", 1)[0] if url.rstrip("/").endswith("/health") else url
        telemetry = fetch(base + "/api/telemetry", TIMEOUT_S)
    return build_sample(health, telemetry, now)


def append_sample(out: Path, sample: dict) -> None:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "a", encoding="utf-8") as f:
        f.write(json.dumps(sample) + "\n")


def slope_per_hour(points):
    """Least-squares slope of value per hour over [(t_seconds, value)]; None if < 2 points."""
    if len(points) < 2:
        return None
    n = len(points)
    xs = [p[0] / 3600.0 for p in points]
    ys = [p[1] for p in points]
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def _series(samples, key):
    pts = [(s["t"], s[key]) for s in samples
           if s.get("up") and isinstance(s.get(key), (int, float)) and isinstance(s.get("t"), (int, float))]
    vals = [v for _, v in pts]
    if not pts:
        return {"n": 0, "first": None, "last": None, "min": None, "max": None, "slope_per_h": None}
    return {"n": len(pts), "first": vals[0], "last": vals[-1], "min": min(vals), "max": max(vals),
            "slope_per_h": slope_per_hour(pts)}


def summarise_samples(samples) -> dict:
    ups = [s for s in samples if s.get("up")]
    # restarts / drops are cumulative counters: the largest value seen is the total
    def top(key):
        v = [s[key] for s in ups if isinstance(s.get(key), (int, float))]
        return max(v) if v else None
    bad: dict = {}
    for s in ups:
        for name, st in (s.get("daemons") or {}).items():
            if st != "running":
                bad.setdefault(name, set()).add(str(st))
    return {"samples": len(samples), "up": len(ups), "down": len(samples) - len(ups),
            "rss_mb": _series(samples, "rss_mb"), "loop_lag_ms": _series(samples, "loop_lag_ms"),
            "total_restarts": top("restarts"), "total_bus_drops": top("bus_drops"),
            "daemons_not_running": {k: sorted(v) for k, v in bad.items()}}


def load_samples(path: Path):
    samples, bad = [], 0
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(rec, dict):
                samples.append(rec)
            else:
                bad += 1
    return samples, bad


def _fmt(v, d=2):
    return "-" if v is None else f"{v:.{d}f}"


def render_summary(sm: dict) -> str:
    lines = [f"samples={sm['samples']} up={sm['up']} down={sm['down']}"]
    for key in ("rss_mb", "loop_lag_ms"):
        r = sm[key]
        lines.append(f"{key:<12} n={r['n']} first={_fmt(r['first'])} last={_fmt(r['last'])} "
                     f"min={_fmt(r['min'])} max={_fmt(r['max'])} slope/h={_fmt(r['slope_per_h'])}")
    lines.append(f"total_restarts={_fmt(sm['total_restarts'], 0)} total_bus_drops={_fmt(sm['total_bus_drops'], 0)}")
    lines.append(f"daemons_not_running={sm['daemons_not_running'] or 'none'}")
    return "\n".join(lines)


def run_loop(url, interval, out, once, fetch=http_get_json, sleep=time.sleep, say=print) -> int:
    while True:
        s = probe(url, fetch)
        append_sample(out, s)
        say(json.dumps(s))
        if once:
            return 0
        sleep(interval)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--out", default=None, help="default logs/soak-<yyyyMMdd>.jsonl under the backend")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--summarise", metavar="FILE", default=None)
    a = ap.parse_args(argv)
    if a.summarise:
        try:
            samples, bad = load_samples(Path(a.summarise))
        except OSError as e:
            print(f"cannot read {a.summarise}: {e}")
            return 2
        if not samples:
            print("no samples")
            return 2
        print(render_summary(summarise_samples(samples)))
        if bad:
            print(f"malformed_skipped={bad}")
        return 0
    out = Path(a.out) if a.out else BACKEND_DIR / "logs" / f"soak-{time.strftime('%Y%m%d')}.jsonl"
    try:
        return run_loop(a.url, a.interval, out, a.once)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
