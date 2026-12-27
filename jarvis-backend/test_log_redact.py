import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_log_redact.py - no API key in a printed URL or request error.

WP-4.8 run 122215: the weather service timed out, and the text of the error went to the
desk log as it was. `requests` puts the whole path in it, "&appid=<the key>" included.

The error texts are real: a real `requests.get` against a closed port of this machine, a
real `urlopen` with a key it refuses before it connects. Every key here is made up. No
network, no .env.

Run: venv\\Scripts\\python.exe test_log_redact.py
"""
import asyncio
import contextlib
import io
import os
import sys
import tempfile
import traceback
import types

os.environ["JARVIS_LOG_DIR"] = tempfile.mkdtemp(prefix="jarvis-redact-")
os.environ["NO_PROXY"] = "*"

import dotenv  # noqa: E402

dotenv.load_dotenv = lambda *a, **k: False             # sensors.py loads the desk's .env

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()

KEY = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"               # made up
os.environ["OPENWEATHER_API_KEY"] = KEY

import requests  # noqa: E402

import sensors  # noqa: E402
from modules import boot_preflight  # noqa: E402

try:
    from modules.log_redact import redact
except ImportError:                                    # the code before this fix
    def redact(text, *secrets):
        return str(text)

_n, _bad = 0, 0


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print("FAIL  " + label.replace(KEY, "<the key>"))


def weather():
    """(what the desk log gets, the answer)"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        got = asyncio.run(sensors.get_weather_data())
    return out.getvalue().strip(), got


def with_get(fake):
    real = requests.get
    requests.get = fake
    try:
        return weather()
    finally:
        requests.get = real


# ── the weather client ───────────────────────────────────────────────────────

def t_the_key_travels_over_tls():
    check(sensors.BASE_URL == "https://api.openweathermap.org/data/2.5/weather",
          f"the weather is asked over https ({sensors.BASE_URL})")
    asked = []

    def answer(url, params=None, timeout=None):
        asked.append(url)
        raise requests.exceptions.ConnectTimeout("the harness has no network")
    with_get(answer)
    check(asked and all(u.startswith("https://") for u in asked), f"...and that is the address used ({asked})")
    here = os.path.dirname(os.path.abspath(__file__))
    plain = []
    for folder in (here, os.path.join(here, "modules")):
        for name in sorted(os.listdir(folder)):
            if name.endswith(".py") and not name.startswith("test_"):
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                    if "http://api.openweathermap" in f.read():
                        plain.append(name)
    check(plain == [], f"no other file asks for it in plain http ({plain})")


def t_a_connection_error():
    check(sensors.API_KEY == KEY, "the harness runs with its own key")
    real, sensors.BASE_URL = sensors.BASE_URL, "http://127.0.0.1:9/data/2.5/weather"
    try:
        log, got = weather()
    finally:
        sensors.BASE_URL = real
    check(KEY not in log, f"a refused connection does not print the key ({log[:200]})")
    check(got is None and log.startswith("[SENSORS] Connection Error: "), "it is still logged, and there is no weather")
    check("127.0.0.1" in log and "/data/2.5/weather" in log and "units=metric" in log and "appid=" in log,
          f"host, path and the other parameters are still there ({log[:200]})")
    check("Max retries exceeded" in log, "...and so is the reason")


def t_the_line_of_the_run():
    def timed_out(url, params=None, timeout=None):
        raise requests.exceptions.ConnectTimeout(
            "HTTPConnectionPool(host='api.openweathermap.org', port=80): Max retries exceeded with url: "
            f"/data/2.5/weather?q=Ichhapur&appid={params['appid']}&units=metric (Caused by ConnectTimeoutError("
            "'Connection to api.openweathermap.org timed out. (connect timeout=5)'))")
    log, _ = with_get(timed_out)
    check(KEY not in log, "run 122215's own line has no key in it any more")
    check("host='api.openweathermap.org'" in log and "q=Ichhapur&appid=" in log
          and "&units=metric (Caused by" in log and "connect timeout=5" in log, f"everything else in it stands ({log})")


def t_a_refused_key():
    def answer(status, message):
        return lambda url, params=None, timeout=None: types.SimpleNamespace(
            status_code=status, json=lambda: {"cod": status, "message": message})
    log, got = with_get(answer(401, f"Invalid API key {KEY}. Please see the FAQ."))
    check(KEY not in log and got is None, "an answer that repeats the key does not get it into the log")
    check("401" in log and "Invalid API key" in log and "Please see the FAQ." in log, f"the status and the message do ({log})")
    log, _ = with_get(answer(404, "city not found"))
    check("404" in log and "city not found" in log, f"a wrong city: 404 and the message ({log})")
    good = {"main": {"temp": 21.6, "humidity": 60}, "weather": [{"main": "Haze"}]}
    log, got = with_get(lambda url, params=None, timeout=None: types.SimpleNamespace(status_code=200, json=lambda: good))
    check(got and got["temp"] == 22 and got["condition"] == "Haze", "good weather is as before")
    check(log == "[SENSORS] weather ok: Ichhapur 22 C, Haze, humidity 60%", f"and it is one line in the log, without the key ({log})")


# ── the check of the Gemini keys at start ────────────────────────────────────

def t_a_mistyped_gemini_key():
    bad = "AIza-made-up 1234567890"                    # a space inside: refused before any connection
    got = boot_preflight.check_gemini_keys({"GEMINI_API_KEYS": bad})
    said = got[0][2] if got else ""
    check(len(got) == 1 and "InvalidURL" in said and "GEMINI_API_KEYS" in said, f"it is reported ({said[:60]})")
    check("made-up" not in said and "1234567890" not in said, "...without the key")


# ── redact ───────────────────────────────────────────────────────────────────

def t_redact():
    for name in ("appid", "key", "api_key", "api-key", "apikey", "token", "access_token", "APPID", "secret", "password"):
        got = redact(f"GET https://h.example/v1/x?a=1&{name}=abc.DEF-123_9&b=2 HTTP/1.1 403")
        check("abc.DEF" not in got and got.startswith("GET https://h.example/v1/x?a=1&") and got.endswith("&b=2 HTTP/1.1 403"),
              f"{name}=... is masked, the rest is not touched ({got})")
    got = redact("https://h/x?key=abc123")
    check("abc123" not in got and got.startswith("https://h/x?key="), f"at the end of the URL ({got})")
    got = redact("see /x?key%3Dabc123%26b%3D2")
    check("abc123" not in got, f"a URL inside a URL ({got})")
    check(redact(redact("/x?key=abc123&b=2")) == redact("/x?key=abc123&b=2"), "twice is the same as once")
    for text in ("status=503 host=h path=/v1 max_tokens=400 monkey=1 keyboard=us", "timed out after 5 s", ""):
        check(redact(text) == text, f"left alone: {text!r}")
    check("s3cr3t+/x" not in redact("body: s3cr3t+/x and s3cr3t%2B%2Fx", "s3cr3t+/x")
          and "%2B%2Fx" not in redact("body: s3cr3t%2B%2Fx", "s3cr3t+/x"), "a key named by the caller, as it is and as a URL has it")
    check(redact("a b c", None, "", "a") == "a b c", "no key, or one too short to be one, masks nothing")
    check(redact(ValueError("at /x?token=abc123")).startswith("at /x?token=") and "abc123" not in redact(ValueError("/x?token=abc123")),
          "it takes the error itself")

    class Rude(Exception):
        def __str__(self):
            raise RuntimeError("no text")
    try:
        check("Rude" in redact(Rude()), "an error without a text gives its name")
    except Exception as e:  # noqa: BLE001
        check(False, f"redact never raises ({type(e).__name__})")


def _run(fn):
    global _n, _bad
    try:
        fn()
    except Exception:  # noqa: BLE001 -- a raising test is one failed check
        _n += 1
        _bad += 1
        print(f"FAIL  {fn.__name__} raised")
        print(traceback.format_exc().replace(KEY, "<the key>"))


if __name__ == "__main__":
    for _fn in (t_the_key_travels_over_tls, t_a_connection_error, t_the_line_of_the_run, t_a_refused_key, t_a_mistyped_gemini_key, t_redact):
        _run(_fn)
    print("-" * 60)
    print(f"{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
