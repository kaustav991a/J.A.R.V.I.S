import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_groq_no_sdk_sleep.py - a Groq 429 must reach the key rotation, not a silent sleep.

WHY THIS EXISTS
---------------
Desk run 2026-12-22 (desk-20261222-221437.log): voice turns took 17-40 s to
their first sentence, every call went to Groq, and the log held not one
rate-limit line. The groq SDK (1.2.0) retries a 429 twice ON ITS OWN, sleeping
the server's retry-after (honoured up to 60 s each, groq/_base_client.py:761),
and logs that only at INFO on a logger nobody shows. run_with_key_rotation
never saw the error, so it never rotated to the next key.

The fix builds every client with max_retries=0, so the 429 surfaces at once,
is logged with its retry-after, and the next key is tried with no wait.

No network: the REAL SDK runs over an httpx.MockTransport, and time.sleep is
replaced with a recorder so the HEAD behaviour cannot stall this harness.
"""
import contextlib
import io
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import httpx  # noqa: E402
import groq  # noqa: E402

from modules import groq_key_manager as gkm  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


_OK_BODY = {
    "id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": "m",
    "choices": [{"index": 0, "finish_reason": "stop",
                 "message": {"role": "assistant", "content": "ok"}}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}
_429_BODY = {"error": {"message": "Rate limit reached for model on tokens per minute (TPM)",
                       "type": "tokens", "code": "rate_limit_exceeded"}}


@contextlib.contextmanager
def _rig(keys, statuses, headers=None):
    """Real SDK over a mock transport. statuses: key -> HTTP status it answers."""
    requests: list[str] = []
    built: list[dict] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers.get("authorization", "").split()[-1]
        requests.append(key)
        code = statuses.get(key, 200)
        if code == 200:
            return httpx.Response(200, json=_OK_BODY)
        if code == 429:
            return httpx.Response(429, headers=headers or {}, json=_429_BODY)
        return httpx.Response(code, json={"error": {"message": "boom"}})

    real_groq = gkm.Groq

    def fake_groq(*args, **kw):
        built.append(dict(kw))
        return real_groq(*args, http_client=httpx.Client(
            transport=httpx.MockTransport(handler)), **kw)

    saved = (gkm.Groq, gkm._KEYS, gkm._active_idx, time.sleep)
    gkm.Groq, gkm._KEYS, gkm._active_idx = fake_groq, list(keys), 0
    time.sleep = sleeps.append            # the SDK's retry sleep is time.sleep
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            yield requests, built, sleeps, out
    finally:
        gkm.Groq, gkm._KEYS, gkm._active_idx, time.sleep = saved


def _chat(c):
    return c.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])


def _lines(out, needle):
    return [ln for ln in out.getvalue().splitlines() if needle in ln]


def test_a_429_rotates_at_once_with_no_sdk_sleep():
    with _rig(["gsk_k0", "gsk_k1"], {"gsk_k0": 429},
              headers={"retry-after": "7"}) as (reqs, built, sleeps, out):
        t0 = time.monotonic()
        res = gkm.run_with_key_rotation(_chat)
        took = time.monotonic() - t0
        active = gkm._active_idx          # read before _rig restores it
    check(res.choices[0].message.content == "ok", "the second key answers the call")
    check(reqs.count("gsk_k0") == 1,
          f"key 0 is asked ONCE, the SDK does not retry it (asked {reqs.count('gsk_k0')}x)")
    check(sleeps == [], f"no SDK retry sleep at all (slept {sleeps})")
    check(took < 2.0, f"the rotation is immediate ({took:.2f}s)")
    check(active == 1, f"the working key becomes the active key ({active})")
    rot = _lines(out, "Rate limit hit")
    check(len(rot) == 1, f"exactly one rotation line ({rot})")
    check(bool(rot) and "retry-after 7s" in rot[0],
          f"the line carries the server's retry-after ({rot})")
    check(bool(rot) and "Key 0" in rot[0] and "Key 1" in rot[0],
          f"the line names the key that hit and the key rotated to ({rot})")


def test_every_client_is_built_with_no_sdk_retries():
    with _rig(["gsk_k0", "gsk_k1"], {"gsk_k0": 429}) as (_r, built, _s, _o):
        gkm.run_with_key_rotation(_chat)
    check(len(built) == 2 and all(b.get("max_retries") == 0 for b in built),
          f"both rotation clients have max_retries=0 ({built})")
    with _rig([], {}) as (_r, built, _s, _o):
        gkm.run_with_key_rotation(lambda c: "no-call")
    check(len(built) == 1 and built[0].get("max_retries") == 0,
          f"the no-pool fallback client has max_retries=0 ({built})")
    with _rig(["gsk_k0"], {}) as (_r, built, _s, _o):
        client = gkm.get_initial_client()
    check(getattr(client, "max_retries", None) == 0,
          f"brain.client (get_initial_client) has max_retries=0 "
          f"({getattr(client, 'max_retries', None)})")
    with _rig([], {}) as (_r, built, _s, _o):
        client = gkm.get_initial_client()
    check(getattr(client, "max_retries", None) == 0,
          "the no-pool get_initial_client has max_retries=0")


def test_all_keys_limited_raises_fast_and_says_no_key_is_left():
    with _rig(["gsk_k0", "gsk_k1"], {"gsk_k0": 429, "gsk_k1": 429},
              headers={"retry-after-ms": "350"}) as (reqs, _b, sleeps, out):
        raised = None
        try:
            gkm.run_with_key_rotation(_chat)
        except BaseException as exc:  # noqa: BLE001
            raised = exc
    check(isinstance(raised, groq.RateLimitError),
          f"the last 429 reaches the router, which falls through ({type(raised).__name__})")
    check(len(reqs) == 2, f"one request per key, no SDK retries ({len(reqs)})")
    check(sleeps == [], f"no sleep when the whole pool is limited ({sleeps})")
    rot = _lines(out, "Rate limit hit")
    check(len(rot) == 2, f"one line per limited key ({rot})")
    check(bool(rot) and "retry-after 350ms" in rot[0],
          f"retry-after-ms is reported in milliseconds ({rot})")
    check(bool(rot) and "no key left" in rot[-1],
          f"the last line says no key is left, not 'rotating' ({rot})")


def test_a_429_with_no_retry_after_still_logs_and_rotates():
    with _rig(["gsk_k0", "gsk_k1"], {"gsk_k0": 429}) as (reqs, _b, sleeps, out):
        gkm.run_with_key_rotation(_chat)
    rot = _lines(out, "Rate limit hit")
    check(len(rot) == 1 and "retry-after n/a" in rot[0],
          f"an absent header is stated as absent ({rot})")
    check(sleeps == [], "no sleep without the header either")


def test_a_server_error_is_not_rotated_or_retried():
    with _rig(["gsk_k0", "gsk_k1"], {"gsk_k0": 500}) as (reqs, _b, sleeps, out):
        raised = None
        try:
            gkm.run_with_key_rotation(_chat)
        except BaseException as exc:  # noqa: BLE001
            raised = exc
    check(isinstance(raised, groq.InternalServerError),
          f"a 500 propagates to the router's fall-through ({type(raised).__name__})")
    check(reqs == ["gsk_k0"], f"a 500 is not rotated to another key ({reqs})")
    check(sleeps == [], "and not slept on")


def test_retry_after_helper_reads_both_headers():
    class _E(Exception):
        def __init__(self, headers):
            super().__init__("429")
            self.response = httpx.Response(429, headers=headers)
    check(gkm._retry_after(_E({"retry-after": "12"})) == "12s", "seconds header")
    check(gkm._retry_after(_E({"retry-after-ms": "1500"})) == "1500ms", "ms header")
    check(gkm._retry_after(_E({})) is None, "absent header is None")
    check(gkm._retry_after(Exception("429 rate")) is None, "no response is None")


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
