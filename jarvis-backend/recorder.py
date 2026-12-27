
# A log character must not be able to abort an operation:
# the recorder runs standalone and prints its transcription failures. See modules/utf8_stdout.py.
import modules.utf8_stdout  # noqa: F401,E402
import math
import os
import speech_recognition as sr
import speaker
import time # --- NEW: Required for the holding pattern ---
from modules import turn_timing as _tt  # WP-4.8: endpoint + transcript stamps

# ==========================================
# CAPTURE TIMING — ACCESSIBILITY DEFAULTS. DO NOT TUNE DOWN FOR LATENCY.
# (live-gate finding F-33, 2026-08-16)
# ==========================================
# THE OWNER STUTTERS. These values exist so he can speak the way he speaks, and
# every one of them is a correctness requirement, not a comfort setting. The
# previous values were chosen to cut latency — the comment here used to read
# "Cut the silence delay from 2.0s down to 0.5s" — and the cost was that a
# command had to be delivered in a single unbroken breath or its back half was
# discarded. Anyone tempted to lower these to make JARVIS feel snappier is
# trading the owner's ability to use the system at all for a few hundred
# milliseconds. Don't.
#
# `pause_threshold` — how long silence must run before the phrase is considered
# over. A stutter block routinely lasts 1–3 seconds, so anything near the
# library's 0.8s default cuts mid-word. 2.5s clears a normal block; a fluent
# short command is unaffected because the phrase still ends on silence, just
# 2.5s later.
#
# This is also the root of F-23. The identity challenge asks "please state your
# name" — "my name is … Kaustav" is the single most pause-prone utterance in the
# system, capture ended at "my name is", and a failed challenge TERMINATES the
# interaction rather than retrying. A short pause threshold there locked the
# owner out of his own house.
#
# `phrase_time_limit` — hard ceiling on one utterance. With longer internal
# pauses a normal sentence occupies more wall-clock, so the old 10s truncated
# instructions mid-word regardless of how they were spoken.
#
# `START_TIMEOUT_S` — how long to wait for speech to BEGIN. A block at the start
# of an utterance is common; at 5s the recogniser gave up before he began and
# returned TIMEOUT as though he had said nothing.
def _envf(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


PAUSE_THRESHOLD_S = _envf("JARVIS_STT_PAUSE_S", 2.5)
PHRASE_LIMIT_S = _envf("JARVIS_STT_PHRASE_LIMIT_S", 30.0)
START_TIMEOUT_S = _envf("JARVIS_STT_START_TIMEOUT_S", 12.0)
# Floor for the ambient calibration. `adjust_for_ambient_noise` OVERWRITES
# `energy_threshold`, so a value assigned before it is silently discarded — the
# hand-set 150 below the calibration call never applied to anything.
ENERGY_FLOOR = _envf("JARVIS_STT_ENERGY_FLOOR", 150.0)

# ==========================================
# PHASE 8: LOCAL STT TOGGLE
# Set to True to use faster-whisper (100% offline, ~200ms latency)
# Set to False to use Google Cloud STT (requires internet)
# ==========================================
USE_LOCAL_STT = False

# ==========================================
# JUNK / FILLER FILTER (headphone-noise guard)
# Google STT transcribes breath/background noise as short filler words ("huh",
# "uh", "um"…). In the seamless conversation loop these were being fed to the LLM
# as real commands, making J.A.R.V.I.S. talk non-stop. Any utterance that is just
# a filler word is treated as noise (returned as UNKNOWN → silently ignored).
# ==========================================
_FILLER_UTTERANCES = {
    "huh", "uh", "um", "umm", "uhh", "hmm", "hm", "mm", "mmm", "mhm",
    "ah", "ahh", "oh", "ohh", "eh", "ehh", "er", "err", "uh huh", "mm hmm",
    "huh?", "uh.", "um.", "hmm.", "ah.", "oh.",
}

def _is_filler(text: str) -> bool:
    if not text:
        return True
    t = text.strip().lower().rstrip(".!?,")
    return t in _FILLER_UTTERANCES

# --- Phase 8: Lazy-load local STT model only when needed ---
_local_stt_instance = None
def _get_local_stt():
    global _local_stt_instance
    if _local_stt_instance is None:
        from modules.local_stt import get_stt
        _local_stt_instance = get_stt()
    return _local_stt_instance

# ==========================================
# HUB CAPTURE (WP-2.3) — frames come from the AudioHub, not a private microphone.
# ==========================================
# The hub is the single owner of the mic (blueprint 2.1). Capture taps its frame
# queue, seeds a 300 ms pre-roll from the ring so the first syllable after the
# wake word is not clipped, and uses `hub.noise_floor()` for the energy threshold
# — there is no per-turn calibration and so no 0.5 s delay between turns.
#
# F-33 floor: end-of-utterance silence is `jarvis_stt_pause_s`, the limit is
# `jarvis_stt_phrase_limit_s`, the start timeout is `jarvis_stt_start_timeout_s`,
# all read from settings. `jarvis_stt_provisional_s` only fires a callback so
# speculative work can START; it never ends the capture.
HUB_RATE = 16000
HUB_FRAME_S = 0.02
PREROLL_S = 0.3
ONSET_FRAMES = 3
ONSET_DB = 9.0
# Hysteresis, WP-4.8 run 214046: speech STARTS above the onset threshold, but
# once he is talking a frame only counts as silence below a lower one. Soft
# trailing words and the quiet restart after a 2 s mid-sentence pause sat
# between the two and were counted as silence, so the 2.5 s pause clock ran
# through them and cut him off. "Still speaking" = END_HYST_DB under the onset
# threshold, but never closer than END_MIN_DB to the noise floor.
END_HYST_DB = 6.0
END_MIN_DB = 3.0
# His own tail, WP-4.8 run 004205: three captures that opened right after a barge-in
# recorded the end of his own line and ended on an empty transcript. For this long
# after his last sound the microphone may still hear him, so nothing in it starts a
# capture. Speech that goes on past it does, and is then kept from its first syllable.
# Simulated rooms rang for up to 0.28 s, and a Bluetooth speaker plays late on top;
# AudioHub freezes its floor for the same 0.5 s.
OWN_TAIL_S = 0.5
# An empty transcript means somebody spoke only when the capture holds this much
# speech. One-word answers measured 160 to 500 ms (offline voices, quiet and normal);
# a click is over before it is an onset.
SPOKE_MIN_MS = 150
_hub_override = None


def set_hub(hub) -> None:
    """Install the AudioHub capture reads from (None -> legacy sr.Microphone path)."""
    global _hub_override
    _hub_override = hub


_preroll_provider = None


def set_preroll_provider(fn) -> None:
    """WP-2.5: one-shot hand-off. `fn(hub) -> int16 samples|None`, consumed by the next capture
    so audio spoken right after a barge-in trigger ("jarvis stop - open the terminal") is kept."""
    global _preroll_provider
    _preroll_provider = fn


def _take_preroll(hub, fsz: int, thr: float, own_quiet_s: float = math.inf):
    """`(frames, lead)` of the handed-off audio, or None when nobody spoke in it. The
    first `lead` frames came before the onset.

    The audio starts where he was cut off, so its first part may be his own tail
    (OWN_TAIL_S) and holds no onset. Speech that began inside that part is kept whole.
    """
    global _preroll_provider
    fn, _preroll_provider = _preroll_provider, None
    if fn is None:
        return None
    try:
        pcm = fn(hub)
    except Exception:  # noqa: BLE001
        return None
    if pcm is None or len(pcm) < fsz * ONSET_FRAMES:
        return None
    frames = [pcm[i:i + fsz] for i in range(0, len(pcm) - fsz + 1, fsz)]
    own = max(0.0, len(pcm) / HUB_RATE + OWN_TAIL_S - own_quiet_s) / HUB_FRAME_S
    run = 0
    for i, fr in enumerate(frames):
        run = run + 1 if i >= own and _frame_rms(fr) > thr else 0
        if run >= ONSET_FRAMES:
            onset = i - ONSET_FRAMES + 1
            start = onset - int(PREROLL_S / HUB_FRAME_S)
            if start <= own:
                start = 0
            return frames[start:], onset - start
    return None


def _get_hub():
    hub = _hub_override
    if hub is None:
        try:
            from modules import audio_hub
            getter = getattr(audio_hub, "get_hub", None)
            hub = getter() if callable(getter) else None
        except Exception:  # noqa: BLE001
            hub = None
    if hub is None:
        return None
    return hub if getattr(hub, "state", "running") == "running" else None


def _frame_rms(frame) -> float:
    import numpy as np
    x = np.asarray(frame, dtype=np.float32)
    if x.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(x * x))) / 32768.0


# A digitally silent mic. WP-4.8 run 000541: Kaustav's Realtek rear-panel input
# reads a hub floor of 0.0000 between words, so the onset threshold was the
# clamp alone, ENERGY_FLOOR 150/32768 = 0.0046, and his quieter commands
# (peaks 0.0035-0.0043) timed out. With no room noise to stand above, the clamp
# drops to QUIET_MIC_ONSET. A mic with a measurable floor, or an explicit
# JARVIS_STT_ENERGY_FLOOR, keeps the old clamp.
DIGITAL_SILENCE_FLOOR = 1e-4
QUIET_MIC_ONSET = 0.0025


def quiet_onset_for_listen() -> float | None:
    """The quiet-mic clamp the hub listener uses; None when the env names a floor."""
    if (os.getenv("JARVIS_STT_ENERGY_FLOOR") or "").strip():
        return None
    return QUIET_MIC_ONSET


def onset_clamp(floor: float, energy_floor: float, quiet_onset: float | None = None) -> float:
    """The lowest onset threshold allowed: `quiet_onset` on a digitally silent mic."""
    if quiet_onset is not None and float(floor) < DIGITAL_SILENCE_FLOOR:
        return min(energy_floor, quiet_onset)
    return energy_floor


def onset_threshold(floor: float, energy_floor: float, quiet_onset: float | None = None) -> float:
    """RMS a frame must exceed for speech to START."""
    return max(float(floor) * (10.0 ** (ONSET_DB / 20.0)),
               onset_clamp(floor, energy_floor, quiet_onset))


def end_threshold(onset_thr: float, floor: float) -> float:
    """RMS under which a frame counts as silence once speech has started."""
    return max(onset_thr * (10.0 ** (-END_HYST_DB / 20.0)),
               float(floor) * (10.0 ** (END_MIN_DB / 20.0)))


def capture_utterance(hub, *, pause_s: float, phrase_limit_s: float, start_timeout_s: float,
                      provisional_s: float, energy_floor: float = 0.0, stt=None,
                      on_partial=None, on_provisional=None, tap_name: str = "capture",
                      idle_timeout_s: float = 3.0, diag: dict | None = None,
                      quiet_onset: float | None = None, own_quiet_s: float = math.inf,
                      on_speech=None, cancelled=None):
    """Read hub frames until the utterance ends. Returns `(AudioData|None, reason)`.

    reason: "ok" (ended on pause_s of silence), "limit" (phrase limit), "timeout"
    (no speech began within start_timeout_s), "dead" (hub stopped delivering frames),
    "cancelled" (`cancelled()` said so: what was recorded is dropped, speech or not).
    Time is measured in frames (20 ms each), so it is exact and testable.

    Before speech the onset threshold follows the hub's live noise floor frame by
    frame (it used to be fixed once, from whatever the floor was when "Yes, sir?"
    ended). From onset on, the floor is frozen and the lower end threshold
    applies. `diag`, when given, is filled with what the capture saw: thresholds,
    floor and the loudest pre-speech frame, so a TIMEOUT can say why.
    `quiet_onset`, when given, is the lower clamp used while the floor reads as
    digital silence (onset_clamp). `own_quiet_s` is how long he has been quiet as the
    capture opens: what is left of OWN_TAIL_S is recorded but starts nothing.
    `on_speech()` is called once, when somebody begins to speak.
    """
    def _began():
        if on_speech is not None:
            try:
                on_speech()
            except Exception:  # noqa: BLE001 -- the capture matters more
                pass

    import queue as _q
    from collections import deque
    import numpy as np

    floor = hub.noise_floor()
    thr = onset_threshold(floor, energy_floor, quiet_onset)
    end_thr = end_threshold(thr, floor)
    peak = 0.0
    own = math.ceil(max(0.0, OWN_TAIL_S - own_quiet_s) / HUB_FRAME_S)   # frames that may be him
    if diag is not None:
        diag.update(floor_start=floor, onset_thr=thr, own_tail_s=own * HUB_FRAME_S)
    # Kaustav may have started talking the moment he went quiet: hold all of it.
    lead_s = own_quiet_s + 0.05 if own else PREROLL_S
    roll = deque(maxlen=int(round(lead_s / HUB_FRAME_S)) + own + ONSET_FRAMES)
    fsz = int(HUB_RATE * HUB_FRAME_S)
    q = hub.tap(tap_name)
    try:
        seed = hub.recent(lead_s)
        for i in range(0, len(seed) - fsz + 1, fsz):
            roll.append(seed[i:i + fsz])
        if stt is not None:
            try:
                stt.reset()
            except Exception:  # noqa: BLE001
                pass
        frames: list = []
        started = False
        run = silent = n = speech_n = lead = 0
        provisional_fired = False
        last_partial = ""
        reason = "ok"
        handed = _take_preroll(hub, fsz, thr, own_quiet_s)
        if handed:                              # WP-2.5: speech already under way
            started = True
            frames, lead = list(handed[0]), handed[1]
            speech_n = len(frames)
            _began()
            if stt is not None:
                try:
                    for f in frames:
                        stt.accept(np.asarray(f, dtype=np.int16).tobytes())
                except Exception:  # noqa: BLE001
                    pass
        while True:
            if cancelled is not None and cancelled():
                reason = "cancelled"
                break
            try:
                fr = q.get(timeout=idle_timeout_s)
            except _q.Empty:
                reason = "dead"
                break
            n += 1
            rms = _frame_rms(fr)
            if not started:
                # the room as it is now, not as it was when capture opened
                floor = hub.noise_floor()
                thr = onset_threshold(floor, energy_floor, quiet_onset)
                peak = max(peak, rms)
                loud = rms > thr and n > own
                roll.append(fr)
                run = run + 1 if loud else 0
                if run >= ONSET_FRAMES:
                    started = True
                    end_thr = end_threshold(thr, floor)   # frozen for the utterance
                    frames = list(roll)
                    lead = len(frames) - ONSET_FRAMES
                    speech_n = ONSET_FRAMES
                    _began()
                    if stt is not None:
                        try:
                            for f in frames:
                                stt.accept(np.asarray(f, dtype=np.int16).tobytes())
                        except Exception:  # noqa: BLE001
                            pass
                elif n * HUB_FRAME_S >= start_timeout_s:
                    reason = "timeout"
                    break
                continue
            frames.append(fr)
            speech_n += 1
            if stt is not None:
                try:
                    r = stt.accept(np.asarray(fr, dtype=np.int16).tobytes())
                    last_partial = r.get("partial") or r.get("final") or last_partial
                    if on_partial and r.get("partial"):
                        on_partial(r["partial"])
                except Exception:  # noqa: BLE001
                    pass
            if rms > end_thr:
                silent = 0
                provisional_fired = False
            else:
                silent += 1
                if (not provisional_fired and on_provisional
                        and silent * HUB_FRAME_S >= provisional_s):
                    provisional_fired = True
                    try:
                        on_provisional(last_partial)
                    except Exception:  # noqa: BLE001
                        pass
                if silent * HUB_FRAME_S >= pause_s:
                    break
            if speech_n * HUB_FRAME_S >= phrase_limit_s:
                reason = "limit"
                break
        if diag is not None:
            diag.update(floor=floor, onset_thr=thr, end_thr=end_thr, peak=peak,
                        frames=n, waited_s=round(n * HUB_FRAME_S, 2), reason=reason,
                        started=started, lead=lead)
        if not started or reason == "cancelled":
            return None, reason
        pcm = np.concatenate([np.asarray(f, dtype=np.int16) for f in frames]).tobytes()
        return sr.AudioData(pcm, HUB_RATE, 2), reason
    finally:
        try:
            hub.untap(tap_name)
        except Exception:  # noqa: BLE001
            pass


def _publish_partial(text: str, provisional: bool) -> None:
    try:
        from modules.contracts import Ev, Source, TranscriptPayload, make_event
        from modules.event_bus import get_bus
        get_bus().publish_threadsafe(make_event(
            Ev.VOICE_PARTIAL, Source.VOICE,
            TranscriptPayload(text=text, final=False, engine="vosk", provisional=provisional)))
    except Exception:  # noqa: BLE001
        pass


def timeout_line(diag: dict, path: str = "hub") -> str:
    """One line saying why a capture heard nothing (WP-4.8 run 214046: the
    TIMEOUT branch returned without a word, so a missed command left no trace)."""
    def f(key):
        v = diag.get(key)
        return f"{v:.4f}" if isinstance(v, (int, float)) else "n/a"
    peak, thr = diag.get("peak"), diag.get("onset_thr")
    ratio = (f"{peak / thr:.2f}" if isinstance(peak, (int, float))
             and isinstance(thr, (int, float)) and thr > 0 else "n/a")
    return (f"[EARS] TIMEOUT ({path}): no speech began in {diag.get('waited_s', 'n/a')} s "
            f"- reason={diag.get('reason', 'timeout')} onset_thr={f('onset_thr')} "
            f"floor={f('floor')} floor_at_open={f('floor_start')} peak={f('peak')} "
            f"peak/thr={ratio} own_tail={diag.get('own_tail_s', 0.0):.2f}s")


def capture_stats(audio, speech_thr: float, lead: int = 0) -> dict:
    """What a capture held: length, loudest 20 ms frame, overall RMS (full scale 1.0,
    like the thresholds) and how long somebody spoke in it. Speech is ONSET_FRAMES in a
    row over `speech_thr`, so a click is not. The first `lead` frames came before the
    onset and may be his own tail, so they don't count as speech."""
    import numpy as np
    n = int(audio.sample_rate * HUB_FRAME_S)
    pcm = np.frombuffer(audio.get_raw_data(), dtype=np.int16)
    levels = [_frame_rms(pcm[i:i + n]) for i in range(0, len(pcm) - n + 1, n)]
    speech = run = 0
    for level in levels[lead:]:
        run = run + 1 if level > speech_thr else 0
        speech += ONSET_FRAMES if run == ONSET_FRAMES else int(run > ONSET_FRAMES)
    return {"ms": round(1000 * len(pcm) / audio.sample_rate),
            "speech_ms": round(1000 * speech * HUB_FRAME_S),
            "peak": max(levels, default=0.0), "rms": _frame_rms(pcm)}


_not_understood = False


def take_not_understood() -> bool:
    """True once after a capture in which somebody spoke and nothing was transcribed.
    "UNKNOWN" alone does not say that: noise and a filler word return it too."""
    global _not_understood
    was, _not_understood = _not_understood, False
    return was


def _no_transcript(audio, speech_thr: float, lead: int = 0, own_tail_s: float = 0.0) -> str:
    """The transcript came back empty: log what it was made from, note whether somebody
    spoke. Never raises: a fault here would send a finished turn to the legacy mic."""
    global _not_understood
    try:
        st = capture_stats(audio, speech_thr, lead)
        _not_understood = st["speech_ms"] >= SPOKE_MIN_MS
        what = (f"capture={st['ms']}ms speech={st['speech_ms']}ms peak={st['peak']:.4f} "
                f"rms={st['rms']:.4f} speech_thr={speech_thr:.4f} own_tail={own_tail_s:.2f}s")
    except Exception as e:  # noqa: BLE001
        what = f"no stats ({type(e).__name__}: {e})"
    print(f"[EARS] Speech not understood — no transcript. {what}", flush=True)
    return "UNKNOWN"


#: What listen_to_mic returns when `cancelled` ended it. Nothing was transcribed.
CANCELLED = "CANCELLED"


def _listen_hub(hub, status_callback=None, *, start_timeout_s=None, on_speech=None, cancelled=None):
    from modules.config import get_settings
    st = get_settings()
    _tt.begin_capture()
    stt = None
    try:
        from modules.streaming_stt import get_streaming_stt
        cand = get_streaming_stt()
        stt = cand if cand.is_available() else None
    except Exception:  # noqa: BLE001
        stt = None

    if status_callback: status_callback("listening", "Listening... (Speak clearly)")
    print("[EARS] Listening... (Speak clearly into your microphone)")
    try:
        from modules.sfx_manager import play_sfx
        play_sfx("listening")
    except Exception:
        pass

    diag: dict = {}
    audio, reason = capture_utterance(
        hub,
        pause_s=st.jarvis_stt_pause_s,
        phrase_limit_s=st.jarvis_stt_phrase_limit_s,
        start_timeout_s=st.jarvis_stt_start_timeout_s if start_timeout_s is None else start_timeout_s,
        provisional_s=st.jarvis_stt_provisional_s,
        energy_floor=ENERGY_FLOOR / 32768.0,
        quiet_onset=quiet_onset_for_listen(),
        stt=stt,
        on_partial=lambda t: _publish_partial(t, False),
        on_provisional=lambda t: _publish_partial(t, True) if t else None,
        diag=diag,
        own_quiet_s=speaker.quiet_for(),
        on_speech=on_speech, cancelled=cancelled)
    if reason == "cancelled":
        return CANCELLED
    if audio is None:
        print(timeout_line(diag, "hub"), flush=True)
        if reason == "dead":
            print("[EARS WARNING] Audio hub stopped delivering frames.")
            time.sleep(2)
        return "TIMEOUT"

    _tt.note_endpoint()     # WP-4.8: the endpoint decision; stt_ms starts here
    if status_callback: status_callback("processing_llm", "Processing speech...")
    print("[EARS] Processing speech...")
    try:
        from modules.sfx_manager import play_sfx
        play_sfx("processing")
    except Exception:
        pass
    from modules.stt_route import transcribe as _route
    text, _engine = _route(sr.Recognizer(), audio, cloud_timeout=7,
                           prefer_local=USE_LOCAL_STT, tag="EARS")
    _tt.note_transcript()
    if not text or len(text.strip()) < 2:
        return _no_transcript(audio, diag.get("end_thr", 0.0), diag.get("lead", 0),
                              diag.get("own_tail_s", 0.0))
    if _is_filler(text):
        print(f"[EARS] Filler/noise ignored: '{text}'")
        return "UNKNOWN"
    print(f"\n🗣️ You said: '{text}' [{_engine.upper()} STT]")
    return text


def listen_to_mic(status_callback=None, *, start_timeout_s=None, on_speech=None, cancelled=None):
    """Public entry. Hub capture when an AudioHub is running, else the legacy mic.

    For a follow-up (modules/followup.py): `start_timeout_s` is how long somebody has to
    begin, `on_speech()` is called when they do, and `cancelled()` ends it at any moment
    with CANCELLED. The legacy mic can only look at `cancelled` before and after."""
    take_not_understood()                    # whatever an earlier capture left is stale
    extra = {k: v for k, v in (("start_timeout_s", start_timeout_s), ("on_speech", on_speech),
                               ("cancelled", cancelled)) if v is not None}
    from modules.config import get_settings  # WP-2.5: deafen only without barge-in
    if speaker.is_system_speaking and not get_settings().jarvis_barge_in:
        while speaker.is_system_speaking:
            time.sleep(0.1)
    hub = _get_hub()
    if hub is not None:
        try:
            return _listen_hub(hub, status_callback, **extra)
        except Exception as e:  # noqa: BLE001
            print(f"[EARS WARNING] Hub capture failed ({e}) — using the legacy microphone.")
    extra.pop("on_speech", None)
    return _listen_legacy(status_callback, **extra)


def _listen_legacy(status_callback=None, *, start_timeout_s=None, cancelled=None):
    # --- THE DEAFEN LOOP ---
    # If J.A.R.V.I.S. is actively speaking, trap the script here.
    # It checks every 100ms and only opens the mic once he finishes.
    # WP-2.5: the legacy microphone has no hub, no AEC and no stop grammar, so
    # barge-in cannot work here; it deafens regardless of `jarvis_barge_in`.
    if speaker.is_system_speaking:
        while speaker.is_system_speaking:
            time.sleep(0.1)
    if cancelled is not None and cancelled():
        return CANCELLED
    if start_timeout_s is None:
        start_timeout_s = START_TIMEOUT_S
    _tt.begin_capture()

    # Initialize the recognizer
    recognizer = sr.Recognizer()
    
    # Sensitivity and silence thresholds — see the module header. These are
    # accessibility defaults; the owner stutters and a short pause threshold
    # eats the back half of his sentences.
    recognizer.pause_threshold = PAUSE_THRESHOLD_S
    # Prevents the mic from dynamically adjusting mid-sentence and hanging
    recognizer.dynamic_energy_threshold = False
    
    try:
        # Use the default system microphone
        with sr.Microphone() as source:
            
            # 1. Tell React we are calibrating
            if status_callback: status_callback("calibrating", "Adjusting for background noise...")
            print("\n[EARS] Adjusting for background noise... Please wait 1 second.")
            
            # Cut calibration wait time in half
            recognizer.adjust_for_ambient_noise(source, duration=0.5)
            # `adjust_for_ambient_noise` OVERWRITES energy_threshold, so it has
            # to be floored AFTER the call, not before it. A quiet room can
            # calibrate the threshold low enough that a stutter block's own
            # breath re-triggers speech detection.
            if recognizer.energy_threshold < ENERGY_FLOOR:
                recognizer.energy_threshold = ENERGY_FLOOR

            # 2. Tell React we are listening
            if status_callback: status_callback("listening", "Listening... (Speak clearly)")
            print("[EARS] Listening... (Speak clearly into your microphone)")
            try:
                from modules.sfx_manager import play_sfx
                play_sfx("listening")
            except Exception:
                pass
            
            try:
                # Listen for audio
                audio = recognizer.listen(source, timeout=start_timeout_s,
                                          phrase_time_limit=PHRASE_LIMIT_S)
                if cancelled is not None and cancelled():
                    return CANCELLED
                _tt.note_endpoint()     # WP-4.8: the endpoint decision

                # 3. Tell React we are processing
                if status_callback: status_callback("processing_llm", "Processing speech...")
                print("[EARS] Processing speech...")
                try:
                    from modules.sfx_manager import play_sfx
                    play_sfx("processing")
                except Exception:
                    pass
                
                # --- Phase 8 / F-38: cloud, with the local model behind it ---
                # The timeout branch used to return UNKNOWN outright, which is
                # what a DNS outage looks like from here: every command lost,
                # nothing said. `stt_route` falls back on a NETWORK failure and
                # not on a rejected utterance — see its module docstring for
                # why that line is drawn where it is.
                from modules.stt_route import transcribe as _route
                text, _engine = _route(recognizer, audio, cloud_timeout=7,
                                       prefer_local=USE_LOCAL_STT, tag="EARS")
                _tt.note_transcript()
                if not text or len(text.strip()) < 2:
                    # F-35: this must never be silent. It is the branch that
                    # ate a spoken "yes" to a live authorisation prompt.
                    return _no_transcript(audio, recognizer.energy_threshold / 32768.0)
                if _is_filler(text):
                    print(f"[EARS] Filler/noise ignored: '{text}'")
                    return "UNKNOWN"
                print(f"\n🗣️ You said: '{text}' [{_engine.upper()} STT]")

                return text
                
            except sr.WaitTimeoutError:
                # Never silent (WP-4.8 run 214046). The legacy recogniser keeps
                # no peak, so the line carries its threshold only.
                print(timeout_line({"waited_s": start_timeout_s, "reason": "timeout",
                                    "onset_thr": recognizer.energy_threshold / 32768.0},
                                   "legacy"), flush=True)
                return "TIMEOUT"
            except sr.UnknownValueError:
                # Was silent. Live-gate F-35: the owner answered a governance
                # prompt with "yes", the recogniser could not make out a single
                # short word, and the log showed "Processing speech…" followed
                # by nothing at all — an answered question that looked, in the
                # only record there is, like an unanswered one.
                return _no_transcript(audio, recognizer.energy_threshold / 32768.0)
            except sr.RequestError as e:
                print(f"[EARS] Network error with transcription service: {e}")
                # --- Phase 8: If cloud STT fails, try local as fallback ---
                if not USE_LOCAL_STT:
                    print("[EARS] Attempting local STT fallback...")
                    try:
                        stt = _get_local_stt()
                        raw_data = audio.get_raw_data()
                        text = stt.transcribe_audio_data(raw_data, sample_rate=audio.sample_rate)
                        _tt.note_transcript()
                        if text and len(text.strip()) >= 2:
                            print(f"\n🗣️ You said: '{text}' [LOCAL STT FALLBACK]")
                            return text
                    except Exception:
                        pass
                return "ERROR"
    except Exception as e:
        print(f"[EARS WARNING] Microphone disconnected or unavailable: {e}")
        time.sleep(2) # Prevent massive spinning loops if called repeatedly
        return "TIMEOUT"

if __name__ == "__main__":
    listen_to_mic()