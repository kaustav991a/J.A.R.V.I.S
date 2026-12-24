import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_calendar_target_threads.py - "tomorrow" reads tomorrow, and no two
threads share one Calendar connection.

WHY THIS EXISTS
---------------
WP-4.8 run 000541, two calendar faults:

  * He asked about tomorrow. The engine dispatched `self._check_calendar()`
    without its target, `_check_calendar` called `get_summary_string()`
    (today), and he was told his calendar was clear today.
  * The Calendar service was a process-wide singleton. httplib2, under
    googleapiclient, is not thread-safe. The HUD widget, the proactive agent
    and voice turns used it at once, and the TLS stream came apart:
    [SSL: WRONG_VERSION_NUMBER].

Now:
  * The engine passes the target. `CalendarAgent.get_schedule_for` reads
    "today", "tomorrow", "week", a weekday or an ISO date, queries that
    window, and names that day in the reply.
  * `_get_service` keeps one service per thread. Each build() makes its own
    AuthorizedHttp.

No network: a socket guard refuses every connection. Credentials are
fake, the service is a recording fake, and the one real `build()` uses the
static discovery document. Settings are kept off .env.
"""
import ast
import datetime
import socket
import sys
import threading
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()
_real_dotenv = sys.modules.get("dotenv")
sys.modules["dotenv"] = types.SimpleNamespace(load_dotenv=lambda *a, **k: False)
try:
    from modules import calendar_agent as ca  # noqa: E402
finally:
    if _real_dotenv is not None:
        sys.modules["dotenv"] = _real_dotenv
    else:
        sys.modules.pop("dotenv", None)


# ── no network, whatever happens ────────────────────────────────────────────
class _NoNetwork(RuntimeError):
    pass


def _refuse(*a, **k):
    raise _NoNetwork("network refused by test_calendar_target_threads")


socket.socket.connect = _refuse
socket.socket.connect_ex = _refuse
socket.create_connection = _refuse

_checks = 0
_fails: list[str] = []
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


# ── a recording Calendar service ────────────────────────────────────────────
class _Req:
    def __init__(self, items):
        self.items = items

    def execute(self):
        return {"items": list(self.items)}


class _Events:
    def __init__(self, svc):
        self.svc = svc

    def list(self, **kw):
        self.svc.calls.append(kw)
        return _Req(self.svc.items)


class _Service:
    def __init__(self, items=()):
        self.items = list(items)
        self.calls = []

    def events(self):
        return _Events(self)


class _with_service:
    """Make this thread's _get_service return `svc`."""

    def __init__(self, svc):
        self.svc = svc

    def __enter__(self):
        self.saved = ca._get_service
        ca._get_service = lambda: self.svc
        return self.svc

    def __exit__(self, *exc):
        ca._get_service = self.saved
        return False


def _lift(name):
    """`ActionEngine.<name>` from source, in a bare namespace (no heavy import)."""
    src = (HERE / "action_engine.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "ActionEngine":
            for fn in node.body:
                if isinstance(fn, ast.FunctionDef) and fn.name == name:
                    ns = {}
                    exec(compile(ast.Module(body=[fn], type_ignores=[]), "action_engine.py", "exec"), ns)
                    return ns[name], fn
    raise AssertionError(f"ActionEngine.{name} not found")


EVENTS = [{"summary": "Dentist", "start": {"dateTime": "2026-12-25T10:30:00+05:30"}},
          {"summary": "Standup", "start": {"dateTime": "2026-12-25T09:00:00+05:30"}}]


def _window(call):
    lo = datetime.datetime.fromisoformat(call["timeMin"])
    hi = datetime.datetime.fromisoformat(call["timeMax"])
    return lo, hi


# ── the target ──────────────────────────────────────────────────────────────
def test_the_engine_passes_the_target():
    src = (HERE / "action_engine.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    disp = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and any(isinstance(a, ast.Attribute) and a.attr == "_check_calendar" for a in n.args)]
    args = [[ast.get_source_segment(src, a) for a in n.args] for n in disp]
    check(args == [["self._check_calendar", "target"]],
          f"check_calendar is dispatched with its target ({args})")


def test_tomorrow_queries_tomorrows_window_and_says_tomorrow():
    fn, _ = _lift("_check_calendar")
    with _with_service(_Service(EVENTS)) as svc:
        try:
            said = fn(None, "tomorrow")
        except TypeError as exc:
            said = f"TypeError: {exc}"
    tomorrow = datetime.datetime.now(IST).date() + datetime.timedelta(days=1)
    lo, hi = _window(svc.calls[0]) if svc.calls else (None, None)
    check(lo is not None and lo.date() == tomorrow and lo.hour == 0
          and (hi - lo) == datetime.timedelta(days=1),
          f"the query is tomorrow's IST day ({svc.calls[:1]})")
    check("tomorrow" in said and "today" not in said, f"the reply says tomorrow: {said!r}")
    check("2 events" in said and "Dentist" in said, "and lists tomorrow's events")


def test_an_empty_tomorrow_is_clear_tomorrow_not_today():
    fn, _ = _lift("_check_calendar")
    with _with_service(_Service()):
        try:
            said = fn(None, "tomorrow")
        except TypeError as exc:
            said = f"TypeError: {exc}"
    check(said == "Your calendar is clear tomorrow, Sir. No scheduled events.",
          f"an empty tomorrow: {said!r}")


def test_today_and_an_empty_target_are_unchanged():
    for target in ("today", "", "my schedule"):
        with _with_service(_Service()) as svc:
            said = ca.CalendarAgent().get_schedule_for(target)
        lo, hi = _window(svc.calls[0])
        check(said == "Your calendar is clear today, Sir. No scheduled events."
              and lo.date() == datetime.datetime.now(IST).date(),
              f"target {target!r}: today's window and today's sentence ({said!r})")
    with _with_service(_Service()):
        check(ca.CalendarAgent().get_today_schedule()
              == "Your calendar is clear today, Sir. No scheduled events.",
              "get_today_schedule says what it always said")


def test_week_and_named_days():
    with _with_service(_Service(EVENTS)) as svc:
        said = ca.CalendarAgent().get_schedule_for("week")
    lo, hi = _window(svc.calls[0])
    check((hi - lo) == datetime.timedelta(days=7) and said.startswith("Here's your week ahead"),
          f"'week' reads seven days ({said!r})")
    wed = datetime.date(2026, 12, 23)                       # a Wednesday
    check(ca.resolve_target("friday", today=wed) == ("day", 2, "on Friday, December 25"),
          f"a weekday is its next date ({ca.resolve_target('friday', today=wed)})")
    check(ca.resolve_target("wednesday", today=wed) == ("day", 0, "today")
          and ca.resolve_target("next wednesday", today=wed)[1] == 7,
          "today's weekday is today; 'next' is a week on")
    check(ca.resolve_target("2026-12-24", today=wed) == ("day", 1, "tomorrow")
          and ca.resolve_target("day after tomorrow", today=wed)[1] == 2,
          "an ISO date and 'day after tomorrow' resolve")


def test_no_service_still_names_the_cause():
    saved_svc, saved_reauth = ca._get_service, ca.needs_reauth
    ca._get_service = lambda: None
    try:
        ca.needs_reauth = lambda: False
        check(ca.CalendarAgent().get_schedule_for("tomorrow")
              == "Calendar integration is not configured yet, Sir.",
              "no credentials: the not-configured sentence, for tomorrow too")
        ca.needs_reauth = lambda: True
        said = ca.CalendarAgent().get_schedule_for("week")
        check("authorisation has expired" in said, f"a dead token names the cause for the week ({said!r})")
    finally:
        ca._get_service, ca.needs_reauth = saved_svc, saved_reauth


# ── one service per thread ──────────────────────────────────────────────────
def _service_per_thread(n=4):
    """Call _get_service from n threads at once, twice each; return what each
    got. The second call waits until every thread has made its first, so a
    process-wide cache cannot pass by racing: by then it holds one service,
    and every second call gets that one."""
    got, barrier = {}, threading.Barrier(n)

    def worker(i):
        barrier.wait()
        a = ca._get_service()
        barrier.wait()
        b = ca._get_service()
        got[i] = (a, b)

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    return got


def test_two_threads_never_share_a_service():
    saved_build, saved_creds = ca.build, ca.get_google_credentials
    built = []

    def fake_build(*a, **k):
        svc = types.SimpleNamespace(http=object(), thread=threading.current_thread().name)
        built.append(svc)
        return svc

    ca.build, ca.get_google_credentials = fake_build, lambda: object()
    try:
        if hasattr(ca, "reset_service"):
            ca.reset_service()
        elif hasattr(ca, "_service_singleton"):
            ca._service_singleton = None
        got = _service_per_thread(4)
        seconds = [pair[1] for pair in got.values()]
        check(len(got) == 4 and all(a is b for a, b in got.values()),
              "a thread reuses its own service")
        check(len({id(s) for s in seconds}) == 4 and len({id(s.http) for s in seconds}) == 4,
              f"four threads: four services, four http objects ({len({id(s) for s in seconds})})")
    finally:
        ca.build, ca.get_google_credentials = saved_build, saved_creds


def test_the_real_build_gives_each_thread_its_own_authorized_http():
    from google.oauth2.credentials import Credentials
    saved_creds = ca.get_google_credentials
    ca.get_google_credentials = lambda: Credentials(token="fake-token-for-a-test")
    try:
        if hasattr(ca, "reset_service"):
            ca.reset_service()
        elif hasattr(ca, "_service_singleton"):
            ca._service_singleton = None
        got = _service_per_thread(2)
        svcs = [pair[1] for pair in got.values()]
        https = [getattr(s, "_http", None) for s in svcs]
        check(len(svcs) == 2 and all(svcs) and svcs[0] is not svcs[1],
              f"two threads, two real services ({svcs})")
        check(all(h is not None for h in https) and https[0] is not https[1]
              and type(https[0]).__name__ == "AuthorizedHttp",
              f"each with its own AuthorizedHttp ({[type(h).__name__ for h in https]})")
    finally:
        ca.get_google_credentials = saved_creds


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _checks += 1                     # a raising test is one failed check
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
