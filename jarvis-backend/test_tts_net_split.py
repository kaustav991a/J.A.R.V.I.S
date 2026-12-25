import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_tts_net_split.py - the wait for his voice, in two numbers: connect, then first byte.

WP-4.8 run 170819: tts_net_ms was about 1 s on a turn's first clip. A slow connection and a
slow voice need different cures, and the log could not tell them apart.

The installed edge_tts is real and talks to a WebSocket server on this machine, which waits
a set time before it accepts and a set time before the first audio. So this also fails when
an update of the library stops showing when its socket is up. Playback is the real engine of
test_tts_streaming.py: the numbers must cost it nothing, and every block must still be in
the AEC reference before SDL gets it. Nothing leaves this machine. No sound, no .env.
"""
import asyncio
import contextlib
import io
import os
import re
import sys
import threading
import traceback

import test_tts_streaming as ts        # first: it isolates .env, logs/ and the sound card

import edge_tts.communicate as ec  # noqa: E402
from aiohttp import web  # noqa: E402

import speaker  # noqa: E402
from modules import turn_timing as tt  # noqa: E402
from modules.contracts import LatencyPayload  # noqa: E402
from tools import measure_latency as ml  # noqa: E402

_n, _bad = 0, 0
REAL = speaker.edge_tts.Communicate
LINE_RE = re.compile(r"\[SPEAKER\] tts net connect_ms=([\d.]+) first_byte_ms=([\d.]+)")


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print(f"FAIL  {label}")


class Voice:
    """The cloud voice, on 127.0.0.1. `connect` and `first` are what it waits, in seconds."""

    def __init__(self, connect=0.0, first=0.0, refuse=0, pieces=4, gap=0.1):
        self.connect, self.first, self.refuse, self.pieces, self.gap = connect, first, refuse, pieces, gap
        self.asked = []

    async def handle(self, request):
        await asyncio.sleep(self.connect)
        if self.refuse:
            self.refuse -= 1
            return web.Response(status=403)          # the library corrects its clock and asks again
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.asked.append((await ws.receive_str(), await ws.receive_str()))
        await ws.send_str("X-RequestId:1\r\nPath:turn.start\r\n\r\n{}")
        await asyncio.sleep(self.first)
        head = b"X-RequestId:1\r\nContent-Type:audio/mpeg\r\nPath:audio\r\n"
        size = len(ts.MP3) // self.pieces + 1
        for i in range(self.pieces):
            if i:
                await asyncio.sleep(self.gap)
            await ws.send_bytes(len(head).to_bytes(2, "big") + head + ts.MP3[i * size:(i + 1) * size])
        await ws.send_str("X-RequestId:1\r\nPath:turn.end\r\n\r\n{}")
        await ws.close()
        return ws

    def __enter__(self):
        up, self.loop = threading.Event(), asyncio.new_event_loop()

        async def serve():
            app = web.Application()
            app.router.add_get("/tts", self.handle)
            self.runner = web.AppRunner(app)
            await self.runner.setup()
            site = web.TCPSite(self.runner, "127.0.0.1", 0)
            await site.start()
            self.url, ec.WSS_URL = ec.WSS_URL, f"ws://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/tts?x=1"
            up.set()

        def run():
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(serve())
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        up.wait(10)
        return self

    def __exit__(self, *exc):
        ec.WSS_URL = self.url
        asyncio.run_coroutine_threadsafe(self.runner.cleanup(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)


def split_of(log):
    return [(float(a), float(b)) for a, b in LINE_RE.findall(log)] or [(None, None)]


def near(ms, want):
    """Never early, and not late by more than a busy machine makes it."""
    return ms is not None and want - 5 <= ms < want + 200


def t_a_turn_records_both_parts():
    for connect, first in ((0.3, 0.05), (0.05, 0.3)):
        with Voice(connect, first) as v:
            r = ts.Run(REAL)
        name = f"connect {connect * 1000:.0f} ms, voice {first * 1000:.0f} ms"
        lines = split_of(r.log.getvalue())
        c, b, net = (r.steps.get(k) for k in ("tts_connect_ms", "tts_first_byte_ms", "tts_net_ms"))
        check(near(c, connect * 1000) and near(b, first * 1000), f"{name}: recorded apart ({c}, {b})")
        check(c is not None and lines == [(c, b)], f"{name}: and logged, once ({lines})")
        check(None not in (c, b, net) and c + b <= net + 1, f"{name}: both are part of tts_net_ms ({net})")
        check(ts.LINE not in "".join(x for x in r.log.getvalue().splitlines() if "tts net" in x),
              f"{name}: the log line holds no words of his")
        # What it must not touch:
        check(r.spoken == ts.LINE and not r.left_over, f"{name}: the whole line is spoken")
        check(len(v.asked) == 1 and "<prosody" in v.asked[0][1] and ts.LINE[:20] in v.asked[0][1],
              f"{name}: one connection, one request, as before ({len(v.asked)})")
        check(ts.late_blocks(r) == 0, f"{name}: every block is in the AEC reference before SDL gets it")
        check(abs(ts.heard(r.ref) - ts.heard(ts.WHOLE)) < 800, f"{name}: and the reference is the whole clip")


def fetch(voice=None, comm=None):
    """One clip through _synth_mp3. -> (bytes, log)"""
    out = io.StringIO()
    speaker.edge_tts.Communicate = comm or REAL
    try:
        with contextlib.redirect_stdout(out), voice or contextlib.nullcontext():
            return asyncio.run(speaker._synth_mp3(ts.LINE, "+0Hz", "+0%")), out.getvalue()
    finally:
        speaker.edge_tts.Communicate = REAL


def t_the_audio_is_byte_for_byte_the_same():
    mp3, log = fetch(Voice(gap=0.0))
    check(mp3 == ts.MP3, "the clip is what the voice sent")
    check(log.count("tts net") == 1, f"with one line for it, whatever it is for ({log!r})")


def t_a_refused_first_try_counts_as_connecting():
    v = Voice(connect=0.1, refuse=1, gap=0.0)
    mp3, log = fetch(v)
    (c, b), = split_of(log)
    check(mp3 == ts.MP3 and len(v.asked) == 1, "the library's own second try still works")
    check(c is not None and 195 <= c < 500 and b < 150, f"both tries are connect time ({c}, {b})")


def t_a_library_that_hides_it_is_not_guessed_at():
    class Comm:                                       # no `state` at all
        def __init__(self, *a, **k):
            pass

        async def stream(self):
            yield {"type": "audio", "data": ts.MP3}

    class Frozen(Comm):                               # one that never reads it
        def __init__(self, *a, **k):
            self.state = {"partial_text": b""}

    for comm in (Comm, Frozen):
        mp3, log = fetch(comm=comm)
        check(mp3 == ts.MP3 and "tts net" not in log, f"{comm.__name__}: the clip plays, and no number is made up ({log!r})")


def t_the_report_knows_them():
    parts = {"tts_connect_ms", "tts_first_byte_ms"}
    check(parts <= set(tt.STEPS) and parts <= set(ml.STEPS), "turn_timing and measure_latency list both")
    got = LatencyPayload(path="stream", tts_connect_ms=700.0, tts_first_byte_ms=250.0).model_dump(exclude_none=True)
    check(got.get("tts_connect_ms") == 700.0 and got.get("tts_first_byte_ms") == 250.0, f"the latency record carries both ({got})")


if __name__ == "__main__":
    for _name, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_name} raised")
            traceback.print_exc(file=sys.stdout)
    speaker.pygame.mixer.quit()
    with contextlib.suppress(OSError):
        os.remove(ts.RAW)
    print(f"\n{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
