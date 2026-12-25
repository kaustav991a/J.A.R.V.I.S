import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_tts_streaming.py - he starts to speak while the rest of the line still downloads.

WP-4.8 run 004205: first audio waited for the whole MP3 of the first clause. Here
edge_tts is a script (real MP3 bytes, timed pieces) and everything after it is real:
the engine, the decoder, pygame, and SDL writing to a file instead of a loudspeaker.
Two rules must survive: a block is in the AEC reference, whole, before SDL gets it (and
the echo canceller still sees only what is sounding, or it cannot line it up), and a
barge-in ends the download too. No network, no sound, no .env.
"""
import asyncio
import contextlib
import ctypes
import functools
import io
import os
import sys
import tempfile
import threading
import time
import traceback
import types

TMP = tempfile.mkdtemp(prefix="jarvis-stream-")
RAW = os.path.join(TMP, "out.raw")
os.environ.update(JARVIS_LOG_DIR=TMP, JARVIS_LOG_JSONL="false",
                  SDL_AUDIODRIVER="disk", SDL_DISKAUDIOFILE=RAW)
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

import speaker  # noqa: E402
from modules import barge_in  # noqa: E402
from modules import turn_timing as tt  # noqa: E402


def _fine_timers():
    """Windows 11 gives a program without a visible window coarse timers, and then SDL's
    paced writes run late: the same code passed 32/32 or 30/32 depending on whether the
    terminal was in front. Asks for the timers SDL requests, for this process only."""
    if sys.platform != "win32":
        return
    try:
        state = (ctypes.c_ulong * 3)(1, 4, 0)      # version 1, IGNORE_TIMER_RESOLUTION, off
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetProcessInformation(ctypes.c_void_p(k32.GetCurrentProcess()), 4, state, 12)
    except Exception:  # noqa: BLE001 -- an older Windows has no such switch
        pass


_fine_timers()
_n, _bad = 0, 0
LINE = "The quick brown fox jumps over the lazy dog today."


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print(f"FAIL  {label}")


def speech_mp3(seconds, seed=0):
    """A rising tone as edge_tts sends it: 24 kHz mono, constant bit rate, no header frame."""
    t = np.arange(int(24000 * seconds)) / 24000
    b = io.BytesIO()
    sf.write(b, (0.4 * np.sin(2 * np.pi * (200 + seed + 60 * t) * t)).astype(np.float32), 24000,
             format="MP3", subtype="MPEG_LAYER_III", bitrate_mode="CONSTANT",
             compression_level=(160 - 48) / (160 - 8))          # 48 kbit/s, as edge_tts
    data = b.getvalue()
    second = data.find(data[:2], 4)
    return data[second:] if b"Info" in data[:second] or b"Xing" in data[:second] else data


class Cloud:
    """edge_tts.Communicate: each attempt is a list of (delay, share of the mp3) steps,
    or an exception to raise there."""

    def __init__(self, mp3, *attempts):
        self.mp3, self.attempts = mp3, list(attempts)
        self.kwargs, self.sent_t, self.cancelled = [], [], 0

    def __call__(self, text, voice, **kw):
        self.kwargs.append(kw)
        steps = self.attempts.pop(0) if len(self.attempts) > 1 else self.attempts[0]
        cloud = self

        class _Comm:
            async def stream(self):
                at = 0
                try:
                    for delay, what in steps:
                        await asyncio.sleep(delay)
                        if isinstance(what, Exception):
                            raise what
                        to = at + int(len(cloud.mp3) * what) + 1
                        cloud.sent_t.append(time.monotonic())
                        yield {"type": "audio", "data": cloud.mp3[at:to]}
                        at = min(to, len(cloud.mp3))
                except (asyncio.CancelledError, GeneratorExit):
                    cloud.cancelled += 1
                    raise
        return _Comm()


class Run:
    """One spoken line, with everything it did written down."""

    def __init__(self, cloud, text=LINE, stop_after=None, own=None, poll=None):
        self.ref, self.blocks, self.pulls, self.log = [], [], [], io.StringIO()
        real_push, real_comm = speaker.push_reference_pcm, speaker.edge_tts.Communicate
        real_idle, live = speaker._PygameOutput._prepad_ms, getattr(speaker, "_LiveAudio", None)
        real_take, real_poll = live.take if live else None, speaker._POLL_S
        run, over = self, threading.Event()

        def push(samples, *sounds_t):
            run.ref.extend(int(x) for x in samples)
            real_push(samples, *sounds_t)

        def take(self_, frames):
            before = len(run.ref)
            out = real_take(self_, frames)
            if out:                         # (SDL gets it now, its length, how much of it is in)
                n = int(len(out) // (2 * self_.channels) * 16000 / self_.freq)
                run.blocks.append((time.monotonic(), n, len(run.ref) - before))
            return out

        def canceller():
            while not over.wait(0.02):
                window = speaker.pull_reference_pcm(320)
                run.pulls.append((time.monotonic(), window))

        async def go():
            tt_rec = tt.begin_turn()
            t0 = time.monotonic()
            stopper = None
            if stop_after is not None:
                async def _stop():
                    while self.first is None:
                        await asyncio.sleep(0.005)
                    await asyncio.sleep(stop_after)
                    self.stop_t = time.monotonic()
                    speaker.stop_audio("voice")
                stopper = asyncio.ensure_future(_stop())

            async def lines():
                yield text
            self.spoken = await speaker.speak_stream(lines(), on_first_audio=self._first)
            self.end_t = time.monotonic()
            self.steps = dict(tt_rec["steps"])
            tt.end_turn()
            self.t0 = t0
            if stopper is not None:
                await stopper
            await asyncio.sleep(0.02)
            self.quiet = speaker.quiet_for()
            self.left_over = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

        self.first = None
        speaker._ref_buffer.clear()
        speaker._POLL_S = poll or real_poll
        speaker.push_reference_pcm, speaker.edge_tts.Communicate = push, cloud
        speaker._PygameOutput._prepad_ms = lambda self_: 0
        if live:
            live.take = take
        speaker.set_own_voice(own)
        speaker.USE_LOCAL_TTS = speaker.USE_LEGACY_PIPELINE = False
        aec = threading.Thread(target=canceller, daemon=True)
        aec.start()
        try:
            with contextlib.redirect_stdout(self.log):
                asyncio.run(go())
        finally:
            over.set()
            aec.join()
            speaker._POLL_S = real_poll
            speaker.push_reference_pcm, speaker.edge_tts.Communicate = real_push, real_comm
            speaker._PygameOutput._prepad_ms = real_idle
            if live:
                live.take = real_take
            speaker.set_own_voice(None)

    def _first(self):
        self.first = time.monotonic()


def late_blocks(r):
    """Blocks SDL got before all of their reference was in; -1 if there were no blocks."""
    return sum(there < n - 1 for _t, n, there in r.blocks) if len(r.blocks) > 20 else -1


def canceller_error(r):
    """(early, behind) in ms: how far the newest sample the echo canceller got was ahead of
    the sound, and behind it, on 95 % of its pulls. A block sounds once SDL has it and the
    one before is over; on a busy machine that leaves a hole, so the clock alone is no judge."""
    if not r.blocks:
        return 999, 999
    windows = np.lib.stride_tricks.sliding_window_view(np.asarray(r.ref, dtype=np.int16), 64)
    starts, first, end, total = [], [], 0.0, 0
    for t, _n, there in r.blocks:
        starts.append(max(t, end))
        first.append(total)
        end, total = starts[-1] + there / 16000.0, total + there
    err = []
    for t, w in r.pulls:
        w, i = np.asarray(w[-64:], dtype=np.int16), int(np.searchsorted(starts, t)) - 1
        if i >= 0 and np.abs(w).max() > 1000:            # the tone, not the silence around it
            sounding = first[i] + min(r.blocks[i][2], (t - starts[i]) * 16000)
            e = (np.flatnonzero((windows == w).all(axis=1)) + 64 - sounding) / 16.0
            err.append(e[np.argmin(np.abs(e))] if len(e) else 999.0)
    return (np.percentile(err, 95), -np.percentile(err, 5)) if len(err) > 50 else (999, 999)


def heard(ref):
    """The speech in a reference, without the silence around and inside it."""
    a = np.abs(np.asarray(ref, dtype=np.int32))
    return int((a > 200).sum())


MP3 = speech_mp3(2.4)
WHOLE = speaker._decode_pcm16k(MP3)
FAST = [(0.1, 0.25)] + [(0.2, 0.25)] * 3              # last piece 0.6 s after the first


@functools.lru_cache(maxsize=None)
def fast():
    """The run most checks share, with what SDL wrote for it."""
    pg = speaker.pygame
    pg.mixer.quit()
    pg.mixer.init()                                     # a new, empty output file
    cloud = Cloud(MP3, FAST)
    r = Run(cloud)
    pg.mixer.quit()
    r.cloud, r.raw = cloud, np.fromfile(RAW, dtype=np.int16).reshape(-1, 2).astype(np.int32)
    pg.mixer.init()
    return r


def t_he_starts_on_the_first_piece():
    r = fast()
    cloud = r.cloud
    wait, last = r.first - cloud.sent_t[0], cloud.sent_t[-1] - r.first
    check(wait < 0.25, f"first audio {wait * 1000:.0f} ms after the first piece")
    check(last > 0.3, f"and {last * 1000:.0f} ms before the last piece arrived")
    check(r.end_t - r.first > 2.3, f"then he says the whole line ({r.end_t - r.first:.2f} s of 2.4)")
    net, dec = r.steps.get("tts_net_ms"), r.steps.get("tts_decode_ms")
    check(net is not None and 80 <= net < 300, f"tts_net_ms is the wait for the first piece ({net})")
    check(dec is not None and 0 <= dec < 100, f"tts_decode_ms is its decode ({dec})")
    check(r.spoken == LINE and not r.left_over, f"the line counts as spoken, nothing left running ({r.spoken!r})")


def t_every_block_is_in_the_reference_first():
    r = fast()
    check(late_blocks(r) == 0, f"{len(r.blocks)} blocks, {late_blocks(r)} given to SDL before their whole reference")
    early, behind = canceller_error(r)
    check(early < 20, f"the canceller gets nothing that is not sounding yet ({early:.0f} ms early)")
    check(behind < 20, f"and what it gets is sounding now ({behind:.0f} ms behind)")
    pg = speaker.pygame
    mono = pg.sndarray.array(pg.mixer.Sound(file=io.BytesIO(MP3))).astype(float).mean(axis=1)
    n = min(len(r.ref), len(WHOLE)) - 200
    want = np.interp(np.arange(n) * 44100 / 16000.0, np.arange(len(mono)), mono)
    diff = np.abs(np.asarray(r.ref[:n]) - want)
    check(abs(len(r.ref) - len(WHOLE)) < 160, f"the reference is as long as the line ({len(r.ref)}, {len(WHOLE)})")
    check(np.percentile(diff, 99) < 400, f"and is that line, sample by sample (p99 off by {np.percentile(diff, 99):.0f})")
    check(0 <= r.quiet < 0.4, f"the recorder's own-tail guard knows when he was last heard ({r.quiet:.2f} s ago)")


def t_a_slow_network_pauses_him_and_loses_nothing():
    own = barge_in.OwnVoice(None)
    r = Run(Cloud(MP3, [(0.05, 0.3), (1.5, 0.7)]), own=own)
    gap = (r.end_t - r.first) - 2.4
    check(0.4 < gap < 1.5, f"he waits for the rest ({gap:.2f} s) instead of ending")
    check(heard(r.ref) > 0.98 * heard(WHOLE), f"every word still comes ({heard(r.ref)} of {heard(WHOLE)})")
    check(len(r.ref) > len(WHOLE) + 5000, "the reference holds the pause as well")
    starts = [t for t, _w in own._played]
    pause = (len(r.ref) - len(WHOLE)) / 16000.0
    check(len(starts) == 2 and abs(starts[-1] - starts[0] - pause) < 0.06,
          f"his own-voice map moves with the pause, once ({[round(x - starts[0], 2) for x in starts][-1:]})")
    check("speech paused" in r.log.getvalue(), "and the desk log says that he waited")


def t_a_barge_in_ends_the_sound_and_the_download():
    cloud = Cloud(MP3, [(0.05, 0.3)] + [(0.4, 0.1)] * 7)
    r = Run(cloud, stop_after=0.3)
    n = len(cloud.sent_t)
    check(r.blocks and r.end_t - r.stop_t < 0.15, f"silent {(r.end_t - r.stop_t) * 1000:.0f} ms after the stop")
    check(cloud.cancelled == 1 and n <= 3, f"the download was cancelled ({cloud.cancelled}, {n} pieces)")
    check(not r.left_over, f"no task is left ({r.left_over})")
    check(len(r.spoken) < len(LINE) / 2 and len(r.ref) < len(WHOLE) / 2,
          f"only what was heard counts ({r.spoken!r}, {len(r.ref)} samples)")
    kept = len(speaker._ref_buffer) / 16000.0
    sounded = r.stop_t - r.blocks[0][0] if r.blocks else 9
    check(-0.02 < kept - sounded < 0.06, f"the reference ends where the sound did ({kept:.2f} of {sounded:.2f} s)")
    check(0 <= r.quiet < 0.2, f"he was audible until the stop ({r.quiet:.2f} s ago)")
    r = Run(Cloud(MP3, FAST), poll=0.2)
    check(r.spoken == LINE and late_blocks(r) == 0,
          f"the next line is whole, and a play thread that stalls for 200 ms makes no reference late ({late_blocks(r)})")


def t_a_broken_download_goes_on_where_it_stopped():
    cloud = Cloud(MP3, [(0.05, 0.5), (0.1, RuntimeError("socket closed"))], [(0.1, 1.0)])
    r = Run(cloud)
    check(heard(r.ref) > 0.98 * heard(WHOLE) and len(r.ref) < len(WHOLE) + 12000,
          f"said once, whole ({len(r.ref)} samples of {len(WHOLE)})")
    check(len(cloud.kwargs) == 2 and cloud.kwargs[0] == cloud.kwargs[1],
          f"the second request has the same voice settings ({cloud.kwargs})")
    real, warned = speaker._offline_wav, speaker._offline_warned
    b = io.BytesIO()
    sf.write(b, 0.3 * np.sin(np.arange(22050) / 9.0), 22050, format="WAV", subtype="PCM_16")
    speaker._offline_wav, speaker._offline_warned = (lambda text: b.getvalue()), False
    try:
        dead = [(0.05, 0.4), (0.1, RuntimeError("socket closed"))]
        r = Run(Cloud(MP3, dead, dead))
    finally:
        speaker._offline_wav, speaker._offline_warned = real, warned
    check(0.9 < (len(r.ref) - 0.4 * len(WHOLE)) / 16000 < 1.6 and "offline Windows voice" in r.log.getvalue(),
          f"broken twice: the offline voice says the line ({len(r.ref) / 16000:.2f} s)")


def t_his_own_voice_map_ends_up_as_for_a_whole_clip():
    scans = []

    def scan(pcm):
        scans.append(len(pcm))
        return [(len(pcm) / 16000.0, "stop")]
    text = "Everything is ready for you now Sir."
    own = barge_in.OwnVoice(scan, submit=lambda f, *a: f(*a))
    Run(Cloud(MP3, FAST), text=text, own=own)
    whole = types.SimpleNamespace(pcm=WHOLE, duration=len(WHOLE) / 16000.0)
    ref = barge_in.OwnVoice(scan, submit=lambda f, *a: f(*a))
    ref.clip_ready(whole, text)
    got = sorted((w, round(t, 1)) for t, w in own._played[0][1]) if own._played else []
    want = sorted((w, round(t, 1)) for t, w in whole.own_words)
    check([w for w, _t in got] == [w for w, _t in want]
          and all(abs(a[1] - b[1]) <= 0.11 for a, b in zip(got, want)), f"same words, same times ({got}, {want})")
    check(scans and min(scans) < len(WHOLE) / 2, "and it was already mapped while he spoke")


def t_what_is_not_streamed():
    speaker._PHRASE_CACHE.clear()
    short = speech_mp3(1.2)
    r = Run(Cloud(short, FAST), text="Yes, sir?")
    check(not r.blocks and speaker.phrase_cached("Yes, sir?"), "the wake answer is fetched whole and cached")
    speaker._PHRASE_CACHE.clear()
    starts, real = [], speaker._PygameOutput.start
    speaker._PygameOutput.start = lambda self_, clip: (starts.append(len(clip.mp3)), real(self_, clip))[1]
    try:
        r = Run(Cloud(short, FAST), text="This is the first of two. This is the second one.")
    finally:
        speaker._PygameOutput.start = real
    check(starts == [len(short)], f"a prefetched sentence that is complete plays whole ({starts})")


def t_what_leaves_the_mixer_is_the_whole_line():
    raw, pg = fast().raw, speaker.pygame
    full = pg.sndarray.array(pg.mixer.Sound(file=io.BytesIO(MP3))).astype(np.int32)
    a, b = (int(np.flatnonzero(np.abs(x[:, 0]) > 500)[0]) for x in (raw, full))
    n = len(full) - b - 2000
    got, want = raw[a:a + n, 0], full[b:b + n, 0]
    off = np.abs(got - want).max() if len(got) == n else 99999
    check(off < 400, f"no gap, click or repeat between the pieces (largest difference {off})")


if __name__ == "__main__":
    for _name, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_name} raised")
            traceback.print_exc(file=sys.stdout)
    speaker.pygame.mixer.quit()
    with contextlib.suppress(OSError):
        os.remove(RAW)                                  # some 5 MB of samples
    print(f"\n{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
