import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_tv_connect_error.py - a TV that cannot be reached says WHERE and WHY.

WHY THIS EXISTS
---------------
Desk run 2026-12-22 (desk-20261222-221437.log:700-724), WP-4.8 step 9, "mute
the TV":

  [TVAgent] Resolved TV endpoint 192.168.0.108:35923        (twice)
  "I couldn't reach the TV, Sir. ... Detail: TV command failed after reconnect, Sir: "

The detail was EMPTY. _shell built it from last_err, which only a failed shell
command set; the connect error from _establish_session_locked was dropped. And
nothing said whether 192.168.0.108:35923 came from mDNS or from the configured
jarvis_tv_ip, so "the TV is off" and "a stale wireless-debug port in the
config" read exactly the same.

Fakes only: discovery, the configured address and the ADB connect are replaced;
no socket is opened and no key file is touched.
"""
import contextlib
import io
import sys
import threading
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import tv_agent  # noqa: E402

_checks = 0
_fails: list[str] = []

TV = ("192.168.0.108", 35923)
SVC = "adb-2KTV-3MH-abc._adb-tls-connect._tcp.local."


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _agent(connect):
    a = object.__new__(tv_agent.TVAgent)     # no RSA key file in a harness
    a._signer = None
    a._lock = threading.Lock()
    a._device = None
    a._cached_host = None
    a._cached_port = None
    a._endpoint_source = ""
    a._connect_to = connect
    return a


@contextlib.contextmanager
def _net(discovered, configured):
    saved = (tv_agent._discover_tv_candidates, tv_agent._configured_tv_addr)
    tv_agent._discover_tv_candidates = lambda timeout_s=5.0: list(discovered)
    tv_agent._configured_tv_addr = lambda: configured
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            yield out
    finally:
        tv_agent._discover_tv_candidates, tv_agent._configured_tv_addr = saved


def _timeout(host, port):
    raise OSError(f"Connecting to {host}:{port} timed out after 9.0 seconds")


def test_a_discovered_tv_that_will_not_connect_says_where_and_why():
    with _net([(TV[0], TV[1], SVC)], None) as log:
        reply = _agent(_timeout).execute_action("tv_mute")
    check("192.168.0.108:35923" in reply, f"the reply names the endpoint ({reply!r})")
    check("mDNS discovery" in reply, f"and says it came from mDNS ({reply!r})")
    check("timed out after 9.0 seconds" in reply, f"and carries the connect error ({reply!r})")
    check(not reply.rstrip().endswith("Sir:"), "the Detail is never empty again")
    lines = [ln for ln in log.getvalue().splitlines() if "connect to 192.168.0.108:35923" in ln]
    check(len(lines) == 2 and "mDNS discovery" in lines[0] and "timed out" in lines[0],
          f"each failed connect is logged with source and error ({lines})")


def test_a_configured_endpoint_says_it_came_from_the_config():
    with _net([], TV) as log:
        reply = _agent(_timeout).execute_action("tv_mute")
    check("192.168.0.108:35923" in reply and "configured jarvis_tv_ip" in reply,
          f"the reply says the address is the configured one ({reply!r})")
    check("nothing answered mDNS" in reply,
          f"and that discovery found nothing - a stale port, not just 'off' ({reply!r})")
    check("from the configured jarvis_tv_ip" in log.getvalue(),
          "the resolve line names its source")


def test_an_error_with_no_text_still_names_its_type():
    def silent(host, port):
        raise TimeoutError()
    with _net([(TV[0], TV[1], SVC)], None):
        reply = _agent(silent).execute_action("tv_mute")
    check("TimeoutError" in reply, f"an empty exception reports its type ({reply!r})")


def test_no_tv_at_all_is_said_plainly():
    with _net([], None):
        reply = _agent(_timeout).execute_action("tv_mute")
    check("No TV is configured or discovered" in reply,
          f"no endpoint anywhere reaches the reply, not an empty detail ({reply!r})")


def test_a_failed_shell_command_still_reports_its_own_error():
    class _Dev:
        def shell(self, cmd):
            raise RuntimeError("adb transport closed mid-command")

    with _net([(TV[0], TV[1], SVC)], None):
        reply = _agent(lambda h, p: _Dev()).execute_action("tv_mute")
    check("adb transport closed mid-command" in reply,
          f"a command failure keeps its own detail ({reply!r})")


def test_a_cached_endpoint_that_stops_answering_is_logged():
    agent = _agent(_timeout)
    agent._cached_host, agent._cached_port = TV
    with _net([], None) as log:
        ok, msg = agent._establish_session_locked(allow_discovery=False)
    check(not ok, "the session fails")
    check("reconnect to cached 192.168.0.108:35923 failed" in log.getvalue(),
          f"the dropped cached endpoint is logged, not swallowed ({log.getvalue()!r})")


def test_a_working_tv_is_unchanged():
    class _Dev:
        def shell(self, cmd):
            return ""

    with _net([(TV[0], TV[1], SVC)], None):
        reply = _agent(lambda h, p: _Dev()).execute_action("tv_mute")
    check(reply == "TV muted, Sir.", f"success reads as before ({reply!r})")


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
