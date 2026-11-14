"""WP-4.7 harness: tools/measure_latency.py and tools/soak_probe.py. Fakes only."""
import modules.utf8_stdout  # noqa: F401
import io
import json
import re
import sys
import tempfile
import traceback
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tools"))

import measure_latency as ml  # noqa: E402
import soak_probe as sp  # noqa: E402

passed = 0
total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
    else:
        print(f"FAILED: {name} {detail}")


def group(fn):
    try:
        fn()
    except Exception:                                   # noqa: BLE001
        global total
        total += 1
        print(f"FAILED: group {fn.__name__} raised")
        traceback.print_exc(file=sys.stdout)


def _write(p: Path, lines):
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _lat(fs=300, fa=900, spec=False, **kw):
    d = {"first_sentence_ms": fs, "first_audio_ms": fa, "speculative_hit": spec}
    d.update(kw)
    return d


def t_percentile():
    check("p50 of 1..5", ml.percentile([5, 1, 3, 2, 4], 50) == 3.0)
    check("p95 interpolates", abs(ml.percentile([1, 2, 3, 4, 5], 95) - 4.8) < 1e-9)
    check("p of one value", ml.percentile([7], 95) == 7.0)
    check("p of none", ml.percentile([], 50) is None)


def t_measure():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        recs = [json.dumps({"t": 1.0, "type": "voice.latency", "payload": _lat(300 + i, 800 + i)})
                for i in range(10)]
        recs.append(json.dumps({"t": 2.0, "tag": "SPEECH.INTERRUPTED", "reason": "voice"}))
        recs.append(json.dumps({"t": 2.0, "type": "speech.interrupted", "payload": {"reason": "hud"}}))
        recs.append(json.dumps({"t": 3.0, "tag": "OTHER", "msg": "noise"}))
        recs.append("{not json")
        recs.append("")
        _write(d / "jarvis-20261114.jsonl", recs)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ml.run(d)
        out = buf.getvalue()
        check("under target -> exit 0", code == 0, out)
        check("table has first_audio_ms row with count 10", re.search(r"first_audio_ms\s+10\s", out) is not None, out)
        check("malformed counted and reported", "malformed_skipped=1" in out, out)
        check("interrupts counted", "interrupted=2" in out, out)
        check("stage with no data says so", re.search(r"wake_ms\s+0.*no data", out) is not None, out)
        got = ml.collect(ml.find_files(d))
        check("collect separates kinds", len(got["latency"]) == 10 and len(got["interrupted"]) == 2)

        _write(d / "jarvis-20261115.jsonl",
               [json.dumps({"type": "voice.latency", "payload": _lat(300, 5000)}) for _ in range(5)])
        with redirect_stdout(io.StringIO()) as b2:
            code2 = ml.run(d)
        check("one stage misses -> exit 1", code2 == 1 and "MISS" in b2.getvalue(), b2.getvalue())


def t_nodata():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        buf = io.StringIO()
        with redirect_stdout(buf):
            c = ml.run(d)
        check("empty dir -> exit 2", c == 2 and "No voice.latency data" in buf.getvalue())
        _write(d / "jarvis-1.jsonl", [json.dumps({"tag": "X", "msg": "y"}),
                                      json.dumps({"type": "speech.interrupted", "payload": {}})])
        with redirect_stdout(io.StringIO()):
            c2 = ml.run(d)
        check("no latency records (interrupts only) -> exit 2", c2 == 2)
        with redirect_stdout(io.StringIO()):
            c3 = ml.run(d / "missing")
        check("missing dir -> exit 2, no exception", c3 == 2)
        check("main() with --logs on empty dir -> 2", _quiet(lambda: ml.main(["--logs", str(d / "nope")])) == 2)


def _quiet(fn):
    with redirect_stdout(io.StringIO()):
        return fn()


def t_plain():
    line = "[VOICE_LATENCY] {'first_sentence_ms': 412.5, 'first_audio_ms': 700.0, 'speculative_hit': True}"
    p = ml.parse_plain_line("2026 noise " + line)
    check("plain line parsed (python repr)", p == {"first_sentence_ms": 412.5, "first_audio_ms": 700.0,
                                                   "speculative_hit": True}, str(p))
    check("plain garbage -> None", ml.parse_plain_line("[VOICE_LATENCY] {oops") is None)
    check("non-latency line -> None", ml.parse_plain_line("[SPEAKER] hi") is None)
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        _write(d / "desk-20261114-010101.log",
               ["[BOOT] up", line, "[VOICE_LATENCY] not published: boom", "[VOICE_LATENCY] {broken",
                line.replace("412.5", "500.0")])
        got = ml.collect(ml.find_files(d))
        check("desk log yields 2 records", len(got["latency"]) == 2, str(got))
        check("broken payload lines counted malformed", got["malformed"] == 2, str(got["malformed"]))
        with redirect_stdout(io.StringIO()) as b:
            c = ml.run(d)
        check("desk log run exits 0 with speculative_hits=2", c == 0 and "speculative_hits=2" in b.getvalue(),
              b.getvalue())
    # --since skips old files / records
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        _write(d / "jarvis-1.jsonl", [json.dumps({"t": 100.0, "type": "voice.latency", "payload": _lat()})])
        got = ml.collect(ml.find_files(d), since=200.0)
        check("--since filters old records", got["latency"] == [])
        check("parse_since epoch/iso", ml.parse_since("5") == 5.0 and ml.parse_since("2026-11-14") > 1e9)


def t_soak_sample():
    s = sp.build_sample({"status": "ok"}, now=1000.0)
    check("missing fields -> null", s["up"] is True and s["rss_mb"] is None and s["loop_lag_ms"] is None
          and s["daemons"] is None and s["restarts"] is None and s["bus_drops"] is None, str(s))
    h = {"status": "ok", "loop_lag_ms": 12.5, "rss_mb": 300.5,
         "daemons": {"a": {"state": "running", "restarts": 1}, "b": {"state": "failed", "restarts": 2}},
         "bus": {"dropped": 3, "stimulus_dropped": 4, "subscribers": 9}, "commit": "abc"}
    s = sp.build_sample(h, now=1000.0)
    check("full health mapped", s["rss_mb"] == 300.5 and s["loop_lag_ms"] == 12.5 and s["restarts"] == 3
          and s["bus_drops"] == 7 and s["daemons"] == {"a": "running", "b": "failed"} and s["commit"] == "abc", str(s))
    s = sp.build_sample({"status": "ok", "process": {"rss": 2 * 1024 * 1024}}, now=1.0)
    check("nested rss bytes -> mb", s["rss_mb"] == 2.0, str(s))
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        if url.endswith("/health"):
            return {"status": "ok"}
        return {"rss_mb": 55.0}
    s = sp.probe("http://x:1/health", fetch, now=1.0)
    check("rss from /api/telemetry when /health lacks it",
          s["rss_mb"] == 55.0 and calls[-1] == "http://x:1/api/telemetry", str(calls))
    s = sp.probe("http://x:1/health", lambda u, t: None, now=1.0)
    check("down backend -> up false, no exception", s == {"t": 1.0, "ts": s["ts"], "up": False}, str(s))
    check("real fetch to a dead port returns None, no raise",
          sp.http_get_json("http://127.0.0.1:1/health", 0.5) is None)


def t_soak_loop_and_summary():
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "sub" / "soak.jsonl"
        n = []

        def fetch(url, timeout):
            n.append(1)
            return {"loop_lag_ms": 1.0, "rss_mb": 100.0}
        _quiet(lambda: sp.run_loop("http://x/health", 60, out, True, fetch=fetch))
        lines = out.read_text(encoding="utf-8").splitlines()
        check("--once appends exactly one line", len(lines) == 1 and json.loads(lines[0])["up"] is True)
        _quiet(lambda: sp.run_loop("http://x/health", 60, out, True, fetch=lambda u, t: None))
        check("second sample appended (down)", len(out.read_text(encoding="utf-8").splitlines()) == 2)

        f = Path(td) / "fx.jsonl"
        rows = []
        for i in range(5):                              # hourly samples; rss +10 MB/h, lag flat
            rows.append(json.dumps({"t": i * 3600.0, "up": True, "rss_mb": 100.0 + 10 * i, "loop_lag_ms": 5.0,
                                    "daemons": {"hands": "running", "voice": "running" if i < 3 else "failed"},
                                    "restarts": i, "bus_drops": 2 * i}))
        rows.append(json.dumps({"t": 99999.0, "up": False}))
        rows.append("garbage")
        _write(f, rows)
        samples, bad = sp.load_samples(f)
        sm = sp.summarise_samples(samples)
        r = sm["rss_mb"]
        check("rss first/last/min/max", (r["first"], r["last"], r["min"], r["max"]) == (100.0, 140.0, 100.0, 140.0), str(r))
        check("rss slope 10/h", abs(r["slope_per_h"] - 10.0) < 1e-9, str(r))
        check("lag slope 0", abs(sm["loop_lag_ms"]["slope_per_h"]) < 1e-9)
        check("restarts/drops totals", sm["total_restarts"] == 4 and sm["total_bus_drops"] == 8, str(sm))
        check("non-running daemon reported", sm["daemons_not_running"] == {"voice": ["failed"]}, str(sm))
        check("down counted, malformed skipped", sm["down"] == 1 and bad == 1)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = sp.main(["--summarise", str(f)])
        check("--summarise prints drift, exit 0", code == 0 and "slope/h=10.00" in buf.getvalue(), buf.getvalue())
        check("slope of one point is None", sp.slope_per_hour([(0, 1)]) is None)


def t_source_pins():
    ms = (HERE / "tools" / "measure_latency.py").read_text(encoding="utf-8")
    ss = (HERE / "tools" / "soak_probe.py").read_text(encoding="utf-8")
    modes = lambda s: re.findall(r"open\([^)]*?[\"']([rwax+b]{1,3})[\"']", s)  # noqa: E731
    check("measure_latency opens files read-only", set(modes(ms)) <= {"r"} and "write_text" not in ms
          and ".write(" not in ms, str(modes(ms)))
    check("soak_probe writes only in append_sample", set(modes(ss)) <= {"r", "a"} and modes(ss).count("a") == 1
          and "write_text" not in ss, str(modes(ss)))
    check("no non-GET method in either tool",
          not re.search(r"\b(POST|PUT|DELETE|PATCH)\b|\.post\(|requests\.", ms + ss)
          and "method=\"GET\"" in ss)
    check("no network import in measure_latency", "urllib" not in ms and "socket" not in ms)
    check("first import is utf8_stdout (after path setup)", all(
        s.index("import modules.utf8_stdout") < s.index("import argparse") for s in (ms, ss)))
    check("no os.environ / os.getenv", "os.environ" not in ms + ss and "getenv" not in ms + ss)


if __name__ == "__main__":
    for g in (t_percentile, t_measure, t_nodata, t_plain, t_soak_sample, t_soak_loop_and_summary,
              t_source_pins):
        group(g)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
