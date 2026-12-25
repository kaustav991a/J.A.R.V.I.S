"""Aggregate voice latency from the desk logs and judge it against Blueprint §2.5.

    venv\\Scripts\\python.exe tools\\measure_latency.py [--logs DIR_OR_FILE] [--since WHEN]

Sources (read-only, files opened for reading only, no network):
  * logs/jarvis-*.jsonl  - records for `voice.latency` / `speech.interrupted`
    (a "type"/"event"/"tag" field naming the event, payload nested under
    "payload" or flat).
  * logs/desk-*.log (and any --logs file) - plain `[VOICE_LATENCY] {...}` lines.
    TODAY the bus events do NOT reach the JSONL (main._stream_voice_turn only
    prints this line), so the plain-log path is the one carrying real numbers.

Targets (§2.5; every LatencyPayload field is ms from the endpoint decision, so
the per-stage budgets are cumulated): wake_ms 300, stt_ms 400, first_token_ms
900 (stt 400 + 500), first_sentence_ms 900, first_audio_ms 1250 (+350).

Exit codes: 0 all targets with data met, 1 a target missed, 2 no data at all.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))      # so `modules` imports when run from tools/

import modules.utf8_stdout  # noqa: E402,F401
import argparse  # noqa: E402
import ast  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402
from datetime import datetime  # noqa: E402

from modules.config import BACKEND_DIR  # noqa: E402

STAGES = ("wake_ms", "stt_ms", "first_token_ms", "first_sentence_ms", "first_audio_ms")
# Reported with no target: they say where a stage's time went, they are not
# judged. action_ms is endpoint -> an action decision; the rest are per-step
# DURATIONS inside the turn (modules.turn_timing.STEPS). Records from before
# 2026-12-23 carry no `path` ("untagged"); they were all streamed turns.
STEPS = ("action_ms", "classify_intent_ms", "ollama_probe_ms", "context_ms",
         "main_llm_ttft_ms", "process_command_ms", "tts_synth_ms", "tts_net_ms",
         "tts_connect_ms", "tts_first_byte_ms", "tts_decode_ms")
TARGETS_MS = {"wake_ms": 300.0, "stt_ms": 400.0, "first_token_ms": 900.0,
              "first_sentence_ms": 900.0, "first_audio_ms": 1250.0}
_LAT_RE = re.compile(r"\[VOICE_LATENCY\]\s*(\{.*\})")
_LAT_NAMES = {"voice.latency", "VOICE_LATENCY", "VOICE.LATENCY"}
_INT_NAMES = {"speech.interrupted", "SPEECH_INTERRUPTED", "SPEECH.INTERRUPTED"}


def percentile(values, q: float):
    """Linear-interpolated percentile (q in 0..100); None for no data."""
    xs = sorted(float(v) for v in values)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * (q / 100.0)
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def parse_plain_line(line: str):
    """`[VOICE_LATENCY] {...}` -> dict, or None. Payload is a python-dict repr."""
    m = _LAT_RE.search(line)
    if not m:
        return None
    raw = m.group(1)
    try:
        val = ast.literal_eval(raw)
    except (ValueError, SyntaxError, MemoryError):
        try:
            val = json.loads(raw)
        except ValueError:
            return None
    return val if isinstance(val, dict) else None


def parse_jsonl_record(rec: dict):
    """-> ("latency"|"interrupted", payload) or None."""
    if not isinstance(rec, dict):
        return None
    name = rec.get("type") or rec.get("event") or rec.get("tag")
    if name in _LAT_NAMES:
        kind = "latency"
    elif name in _INT_NAMES:
        kind = "interrupted"
    else:
        return None
    payload = rec.get("payload")
    return kind, (payload if isinstance(payload, dict) else rec)


def parse_since(text):
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    return datetime.fromisoformat(text).timestamp()


def collect(files, since=None):
    """Read the files; -> {"latency": [dict], "interrupted": [dict], "malformed": n, "files": n}."""
    out = {"latency": [], "interrupted": [], "malformed": 0, "files": 0}
    plain: list = []          # turns seen only as `[VOICE_LATENCY] {...}` stdout lines
    for f in files:
        f = Path(f)
        try:
            if since is not None and f.stat().st_mtime < since:
                continue
            fh = open(f, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        out["files"] += 1
        is_json = f.suffix.lower() == ".jsonl"
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                if is_json:
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        out["malformed"] += 1
                        continue
                    if not isinstance(rec, dict):
                        out["malformed"] += 1
                        continue
                    t = rec.get("t")
                    if since is not None and isinstance(t, (int, float)) and t < since:
                        continue
                    hit = parse_jsonl_record(rec)
                    if hit:
                        out[hit[0]].append(hit[1])
                        continue
                    msg = rec.get("msg")           # a jlog line that echoes the stdout form
                    if isinstance(msg, str) and "[VOICE_LATENCY]" in msg:
                        p = parse_plain_line(msg)
                        if p is not None:
                            plain.append(p)
                elif "[VOICE_LATENCY]" in line:
                    p = parse_plain_line(line)
                    if p is None:
                        out["malformed"] += 1
                    else:
                        plain.append(p)
    # The same turn is printed to the desk log AND (since the lifespan subscriber)
    # recorded in the JSONL. Structured records win; the stdout form is only the
    # fallback for sessions logged before that, so a turn is never counted twice.
    if not out["latency"]:
        out["latency"] = plain
    return out


def _numbers(payloads, key):
    return [float(p[key]) for p in payloads
            if isinstance(p.get(key), (int, float)) and not isinstance(p.get(key), bool)]


def aggregate(latency_payloads, interrupted_payloads=()):
    interrupted_payloads = list(interrupted_payloads)
    rows = []
    for st in STAGES:
        vals = _numbers(latency_payloads, st)
        rows.append({"stage": st, "count": len(vals), "p50": percentile(vals, 50),
                     "p95": percentile(vals, 95), "target": TARGETS_MS[st]})
    steps = []
    for st in STEPS:
        vals = _numbers(latency_payloads, st)
        steps.append({"step": st, "count": len(vals), "p50": percentile(vals, 50),
                      "p95": percentile(vals, 95)})
    paths: dict = {}
    for p in latency_payloads:
        k = str(p.get("path") or "untagged")
        paths[k] = paths.get(k, 0) + 1
    reasons: dict = {}
    for p in interrupted_payloads:
        r = str(p.get("reason") or "unknown")
        reasons[r] = reasons.get(r, 0) + 1
    hits = sum(1 for p in latency_payloads if p.get("speculative_hit") is True)
    return {"stages": rows, "turns": len(latency_payloads), "speculative_hits": hits,
            "interrupted": len(interrupted_payloads), "interrupt_reasons": reasons,
            "steps": steps, "paths": paths}


def verdict(agg) -> int:
    """2 no data at all, 1 any stage's p95 over target, else 0."""
    if agg["turns"] == 0 and agg["interrupted"] == 0:
        return 2
    if agg["turns"] == 0:
        return 2          # interrupts alone say nothing about latency
    for r in agg["stages"]:
        if r["count"] and r["p95"] > r["target"]:
            return 1
    return 0


def render(agg, malformed=0) -> str:
    lines = [f"{'stage':<18}{'count':>6}{'p50 ms':>10}{'p95 ms':>10}{'target':>9}  verdict"]
    for r in agg["stages"]:
        if r["count"]:
            v = "OK" if r["p95"] <= r["target"] else "MISS"
            lines.append(f"{r['stage']:<18}{r['count']:>6}{r['p50']:>10.0f}{r['p95']:>10.0f}"
                         f"{r['target']:>9.0f}  {v}")
        else:
            lines.append(f"{r['stage']:<18}{0:>6}{'-':>10}{'-':>10}{r['target']:>9.0f}  no data")
    lines.append(f"turns={agg['turns']} speculative_hits={agg['speculative_hits']} "
                 f"interrupted={agg['interrupted']} reasons={agg['interrupt_reasons']} "
                 f"malformed_skipped={malformed}")
    timed = [r for r in agg.get("steps", ()) if r["count"]]
    if timed:
        lines.append(f"{'untargeted':<20}{'count':>6}{'p50 ms':>10}{'p95 ms':>10}")
        for r in timed:
            lines.append(f"{r['step']:<20}{r['count']:>6}{r['p50']:>10.0f}{r['p95']:>10.0f}")
    if agg.get("paths"):
        lines.append("paths=" + " ".join(f"{k}:{v}" for k, v in sorted(agg["paths"].items())))
    return "\n".join(lines)


def find_files(logs: Path):
    logs = Path(logs)
    if logs.is_file():
        return [logs]
    if not logs.is_dir():
        return []
    return sorted(logs.glob("jarvis-*.jsonl")) + sorted(logs.glob("desk-*.log"))


def run(logs: Path, since=None, out=print) -> int:
    got = collect(find_files(logs), since)
    agg = aggregate(got["latency"], got["interrupted"])
    code = verdict(agg)
    if code == 2:
        out(f"No voice.latency data found under {logs} ({got['files']} file(s) read, "
            f"{got['malformed']} malformed line(s)). No data is not a pass.")
        return 2
    out(render(agg, got["malformed"]))
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs", default=str(BACKEND_DIR / "logs"),
                    help="log directory (jarvis-*.jsonl + desk-*.log) or a single file")
    ap.add_argument("--since", default=None, help="ISO date/time or epoch seconds")
    a = ap.parse_args(argv)
    try:
        since = parse_since(a.since)
    except ValueError:
        print(f"bad --since: {a.since!r}")
        return 2
    return run(Path(a.logs), since)


if __name__ == "__main__":
    sys.exit(main())
