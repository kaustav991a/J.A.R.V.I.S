import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_runner_log_isolation.py - the suite never writes a row into the desk's live log.

modules/jlog.py appends to logs/jarvis-<day>.jsonl from any process that logs a line.
On 2026-12-25 harness runs put 48 test rows into the log of run 004205, which the tracker
and tools/measure_latency.py cite. run_harnesses.py now gives every harness a throwaway
JARVIS_LOG_DIR.

The real runner starts a real child that logs through the real jlog. Only the child's
DEFAULT log dir is a stand-in, so a failing run cannot touch logs/ either.
"""
import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ.pop("JARVIS_LOG_DIR", None)          # the suite sets it for us; start without it
os.environ.pop("JARVIS_LOG_JSONL", None)

import run_harnesses as runner  # noqa: E402

PROBE = '''
import sys, types
dot = types.ModuleType("dotenv")
dot.load_dotenv = lambda *a, **k: False
dot.find_dotenv = lambda *a, **k: ""
dot.dotenv_values = lambda *a, **k: {{}}
sys.modules["dotenv"] = dot
sys.path.insert(0, {back!r})
from modules import config
S = config.Settings
S.model_config["env_file"] = None
S.model_fields["jarvis_log_dir"].default = {live!r}
S.model_rebuild(force=True)
config.get_settings.cache_clear()
from modules.jlog import get_logger
get_logger("PROBE").info("a harness logged this")
from pathlib import Path
where = Path(config.get_settings().jarvis_log_dir)
Path({note!r}).write_text(str(where) + "|" + str(len(list(where.glob("jarvis-*.jsonl")))))
print("1/1 passed.")
'''

_checks, _fails = 0, []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def sizes(folder):
    return {p.name: p.stat().st_size for p in Path(folder).glob("jarvis-*.jsonl")}


def main():
    real_before = sizes(HERE / "logs")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        live, note = tmp / "logs", tmp / "note.txt"
        live.mkdir()
        (tmp / "test_probe.py").write_text(
            PROBE.format(back=str(HERE), live=str(live), note=str(note)), encoding="utf-8")
        runner.HERE, runner.HARNESSES = tmp, ["test_probe.py"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = runner.main()
        out = out.getvalue()
        check(code == 0 and "1/1 harnesses green" in out, f"the child ran and passed ({out[-300:]!r})")
        where, _, rows = (note.read_text() if note.exists() else "").partition("|")
        check(rows == "1", f"it did log a row somewhere ({where!r}, {rows!r} files)")
        check(where and Path(where) != live, f"...but not in the live log dir ({where!r})")
        check(sizes(live) == {}, f"no file appears in the live log dir ({sizes(live)})")
        check("LIVE LOG CHANGED" not in out, "and the runner has nothing to report")

        # A harness that drops the variable is named by the runner, not missed.
        (tmp / "test_probe.py").write_text(
            f"open({str(live / 'jarvis-20000101.jsonl')!r}, 'a').write('row')\nprint('1/1 passed.')",
            encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            runner.main()
        check("LIVE LOG CHANGED during the run: jarvis-20000101.jsonl" in out.getvalue(),
              "a row that still gets there is reported by file name")
    check(sizes(HERE / "logs") == real_before, "logs/ itself is byte-identical")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(main())
