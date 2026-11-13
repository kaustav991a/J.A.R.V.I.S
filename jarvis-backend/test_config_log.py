import modules.utf8_stdout  # noqa: F401  -- must be first
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

import pydantic

import modules.config as config_mod
import modules.jlog as jlog
from modules.config import BACKEND_DIR, Settings, get_settings

passed = 0
total = 0
_ENV_BACKUP = dict(os.environ)


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        print(f"  FAIL {name} {detail}".rstrip())


def section(title: str, fn) -> None:
    print(f"[{title}]")
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        check(f"{title}: raised {type(exc).__name__}", False, str(exc))
        traceback.print_exc(file=sys.stdout)


def _strip_jarvis_env() -> None:
    for key in list(os.environ):
        if key.upper().startswith("JARVIS_"):
            del os.environ[key]


def raises_validation(fn) -> bool:
    try:
        fn()
    except pydantic.ValidationError:
        return True
    return False


def _reset_sink() -> None:
    if jlog._file is not None:
        try:
            jlog._file.close()
        except Exception:  # noqa: BLE001
            pass
    jlog._file = None
    jlog._day = ""


# ── config groups ───────────────────────────────────────────────────────────
def test_k1() -> None:
    check("K1 BACKEND_DIR", BACKEND_DIR == Path(__file__).resolve().parent)
    check("K1 env_file anchored", Settings.model_config["env_file"] == str(BACKEND_DIR / ".env"))
    _strip_jarvis_env()
    s = Settings(_env_file=None)
    check("K1 default log dir", Path(s.jarvis_log_dir) == BACKEND_DIR / "logs", s.jarvis_log_dir)


def test_k2() -> None:
    _strip_jarvis_env()
    f = Settings.model_fields
    check("K2 field defaults",
          f["jarvis_stt_pause_s"].default == 2.5 and f["jarvis_stt_phrase_limit_s"].default == 30.0
          and f["jarvis_stt_start_timeout_s"].default == 12.0)
    s = Settings(_env_file=None)
    check("K2 instance defaults",
          s.jarvis_stt_pause_s == 2.5 and s.jarvis_stt_phrase_limit_s == 30.0
          and s.jarvis_stt_start_timeout_s == 12.0)


def test_k3() -> None:
    _strip_jarvis_env()
    check("K3 pause kwarg 0.5 rejected",
          raises_validation(lambda: Settings(_env_file=None, jarvis_stt_pause_s=0.5)))
    os.environ["JARVIS_STT_PAUSE_S"] = "0.5"
    check("K3 pause env 0.5 rejected", raises_validation(lambda: Settings(_env_file=None)))
    del os.environ["JARVIS_STT_PAUSE_S"]
    check("K3 phrase limit 5.0 rejected",
          raises_validation(lambda: Settings(_env_file=None, jarvis_stt_phrase_limit_s=5.0)))
    check("K3 start timeout 2.0 rejected",
          raises_validation(lambda: Settings(_env_file=None, jarvis_stt_start_timeout_s=2.0)))


def test_k4() -> None:
    _strip_jarvis_env()
    os.environ["JARVIS_PORT"] = "9001"
    os.environ["JARVIS_KWS"] = "false"
    s = Settings(_env_file=None)
    check("K4 port int", s.jarvis_port == 9001 and isinstance(s.jarvis_port, int))
    check("K4 kws bool", s.jarvis_kws is False)


def test_k5() -> None:
    _strip_jarvis_env()
    with tempfile.TemporaryDirectory() as tmp:
        env_path = Path(tmp) / ".env"
        env_path.write_text("JARVIS_PORT=8123\nSOME_UNKNOWN_KEY=1\n", encoding="utf-8")
        s = Settings(_env_file=str(env_path))
        check("K5 .env value read, unknown key ignored", s.jarvis_port == 8123)


def test_k6() -> None:
    _strip_jarvis_env()
    s = Settings(_env_file=None)
    check("K6 wake list", s.csv("jarvis_kws_wake") == ["wake up", "hey jarvis", "hello jarvis", "jarvis"],
          str(s.csv("jarvis_kws_wake")))
    s2 = Settings(_env_file=None, jarvis_kws_stop=" a , ,b ")
    check("K6 stop list trimmed", s2.csv("jarvis_kws_stop") == ["a", "b"], str(s2.csv("jarvis_kws_stop")))
    check("K6 empty list", s.csv("jarvis_cam_sources") == [])


def test_k7() -> None:
    _strip_jarvis_env()
    get_settings.cache_clear()
    a = get_settings()
    b = get_settings()
    get_settings.cache_clear()
    c = get_settings()
    check("K7 cached identity", a is b)
    check("K7 cache_clear gives new object", c is not a)


def test_k8() -> None:
    # AST scan: a docstring may MENTION os.getenv; only real attribute access counts.
    import ast
    for mod in (config_mod, jlog):
        name = Path(mod.__file__).name
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        hits = {f"os.{n.attr}" for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                and n.value.id == "os" and n.attr in ("getenv", "environ")}
        check(f"K8 {name} no os.getenv", "os.getenv" not in hits)
        check(f"K8 {name} no os.environ", "os.environ" not in hits)


# ── logger groups ───────────────────────────────────────────────────────────
def _point_logger(tmp: str, jsonl: str = "true") -> None:
    _strip_jarvis_env()
    os.environ["JARVIS_LOG_DIR"] = tmp
    os.environ["JARVIS_LOG_JSONL"] = jsonl
    get_settings.cache_clear()
    _reset_sink()


def capture(fn) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn()
    return buf.getvalue()


def test_l1() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _point_logger(tmp)
        out = capture(lambda: jlog.get_logger("VOICE").info("wake", ms=212))
        _reset_sink()
        check("L1 stdout format", out == "[VOICE] wake ms=212\n", repr(out))
        files = list(Path(tmp).glob("jarvis-*.jsonl"))
        check("L1 one jsonl file", len(files) == 1, str(files))
        lines = files[0].read_text(encoding="utf-8").splitlines() if files else []
        check("L1 one line", len(lines) == 1, str(lines))
        rec = json.loads(lines[0]) if lines else {}
        check("L1 record fields",
              rec.get("lvl") == "info" and rec.get("tag") == "VOICE" and rec.get("msg") == "wake"
              and rec.get("ms") == 212 and isinstance(rec.get("t"), float), str(rec))


def test_l2() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _point_logger(tmp)
        log = jlog.get_logger("voice")
        check("L2 tag upper", log.tag == "VOICE")
        check("L2 warn", capture(lambda: log.warn("slow", ms=900)) == "[VOICE] WARN: slow ms=900\n")
        check("L2 error", capture(lambda: log.error("boom")) == "[VOICE] ERROR: boom\n")
        check("L2 info no kv", capture(lambda: log.info("hello")) == "[VOICE] hello\n")
        _reset_sink()


def test_l3() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _point_logger(tmp)
        try:
            capture(lambda: jlog.get_logger("T").info("p", path=Path("x"), obj=object()))
            ok = True
        except Exception:  # noqa: BLE001
            ok = False
        _reset_sink()
        check("L3 odd kv does not raise", ok)
        files = list(Path(tmp).glob("jarvis-*.jsonl"))
        lines = files[0].read_text(encoding="utf-8").splitlines() if files else []
        try:
            parsed = json.loads(lines[0])
            good = parsed.get("path") == "x"
        except Exception:  # noqa: BLE001
            good = False
        check("L3 line parseable", good, str(lines))


def test_l4() -> None:
    day = ["20300101"]
    real_time = jlog.time
    with tempfile.TemporaryDirectory() as tmp:
        _point_logger(tmp)
        jlog.time = SimpleNamespace(strftime=lambda f: day[0], time=time.time)
        try:
            capture(lambda: jlog.get_logger("T").info("one"))
            first = jlog._file
            day[0] = "20300102"
            capture(lambda: jlog.get_logger("T").info("two"))
        finally:
            jlog.time = real_time
        check("L4 first handle closed", first is not None and first.closed)
        _reset_sink()
        f1 = Path(tmp) / "jarvis-20300101.jsonl"
        f2 = Path(tmp) / "jarvis-20300102.jsonl"
        check("L4 two files", f1.exists() and f2.exists())
        check("L4 one line each",
              len(f1.read_text(encoding="utf-8").splitlines()) == 1
              and len(f2.read_text(encoding="utf-8").splitlines()) == 1)


def test_l5() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _point_logger(tmp)
        real_sink = jlog._sink

        def boom():
            raise OSError("disk gone")

        jlog._sink = boom
        try:
            out = capture(lambda: jlog.get_logger("T").info("still prints"))
            check("L5a sink failure swallowed, stdout intact", out == "[T] still prints\n", repr(out))
        except Exception as exc:  # noqa: BLE001
            check("L5a sink failure swallowed, stdout intact", False, str(exc))
        finally:
            jlog._sink = real_sink
        _reset_sink()
        blocker = Path(tmp) / "afile"
        blocker.write_text("x", encoding="utf-8")
        os.environ["JARVIS_LOG_DIR"] = str(blocker / "sub")
        get_settings.cache_clear()
        try:
            capture(lambda: jlog.get_logger("T").info("under a file"))
            check("L5b unusable log dir swallowed", True)
        except Exception as exc:  # noqa: BLE001
            check("L5b unusable log dir swallowed", False, str(exc))
        _reset_sink()


def test_l6() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _point_logger(tmp, jsonl="false")
        capture(lambda: jlog.get_logger("T").info("no file"))
        _reset_sink()
        check("L6 jsonl off writes nothing", list(Path(tmp).iterdir()) == [])


def test_l7() -> None:
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "JARVIS_LOG_JSONL": "false"}
    env.pop("PYTHONUTF8", None)
    control = subprocess.run([sys.executable, "-c", "print('\\u2705')"], env=env,
                             cwd=str(BACKEND_DIR), capture_output=True, timeout=60)
    check("L7a control reproduces cp1252 failure", control.returncode != 0,
          f"rc={control.returncode}")
    code = ("from modules.jlog import get_logger; "
            "get_logger('T').info('done \\u2705 \\u2192 ok')")
    proc = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(BACKEND_DIR),
                          capture_output=True, timeout=60)
    text = proc.stdout.decode("utf-8", errors="replace")
    check("L7b logger survives cp1252", proc.returncode == 0 and "[T] done ✅ → ok" in text,
          f"rc={proc.returncode} out={text!r} err={proc.stderr[-200:]!r}")


if __name__ == "__main__":
    try:
        for title, fn in (("K1", test_k1), ("K2", test_k2), ("K3", test_k3), ("K4", test_k4),
                          ("K5", test_k5), ("K6", test_k6), ("K7", test_k7), ("K8", test_k8),
                          ("L1", test_l1), ("L2", test_l2), ("L3", test_l3), ("L4", test_l4),
                          ("L5", test_l5), ("L6", test_l6), ("L7", test_l7)):
            section(title, fn)
    finally:
        _reset_sink()
        os.environ.clear()
        os.environ.update(_ENV_BACKUP)
        get_settings.cache_clear()
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
