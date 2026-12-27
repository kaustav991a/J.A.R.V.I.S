import os
import speech_recognition as sr
import threading
import speaker

# ==========================================
# PHASE 8: LOCAL STT TOGGLE
# Mirrors the toggle in recorder.py
# ==========================================
USE_LOCAL_STT = False

# ==========================================
# §1.3 FULL-DUPLEX (headphone-safe)
# When enabled (JARVIS_FULL_DUPLEX=1), barge-in doesn't just STOP playback — it
# CAPTURES and transcribes what you said over J.A.R.V.I.S. and hands it back as the
# next command, so you can talk over him and he adapts to your actual words.
# Use headphones so the mic never hears his own TTS (cheap echo cancellation).
# ==========================================
FULL_DUPLEX = os.getenv("JARVIS_FULL_DUPLEX", "0").strip().lower() in ("1", "true", "yes", "on")

# A command captured during full-duplex over-talk, waiting to be consumed by the
# main loop (so the first words you speak over him are never lost).
_pending_utterance: str | None = None


def set_pending_utterance(text: str) -> None:
    global _pending_utterance
    _pending_utterance = text


def pop_pending_utterance() -> str | None:
    """Return and clear any over-talk utterance captured during full-duplex barge-in."""
    global _pending_utterance
    u = _pending_utterance
    _pending_utterance = None
    return u

# --- Phase 8: Lazy-load local STT model only when needed ---
_local_stt_instance = None
def _get_local_stt():
    global _local_stt_instance
    if _local_stt_instance is None:
        from modules.local_stt import get_stt
        _local_stt_instance = get_stt()
    return _local_stt_instance

def _transcribe(recognizer, audio):
    """Unified transcription that routes to local or cloud STT.

    F-38: the cloud leg used to be the only leg here, so a DNS outage made the
    wake word unusable — "hello jarvis" transcribed as '' and the owner had no
    way to tell a deaf system from an ignoring one. `stt_route` falls back to
    the local model when the NETWORK fails, and deliberately does not when the
    cloud heard the audio and rejected it.
    """
    from modules.stt_route import transcribe as _route
    text, _engine = _route(recognizer, audio, cloud_timeout=5,
                           prefer_local=USE_LOCAL_STT, tag="STT")
    return (text or "").lower().strip()

# 1. Global kill-switch for graceful shutdowns
is_shutting_down = threading.Event()

# ==========================================
# CLICK-TO-TALK (POST /api/listen)
# ==========================================
# The HUD has no microphone of its own — the mic lives here, on the server — and
# both loops below block inside recognizer.listen(), so the event loop cannot
# interrupt them. The button therefore sets this flag and the loops consume it
# between listen windows. See modules/listen_request.py for why it expires.
from modules.listen_request import ListenRequest  # noqa: E402  (stdlib-only)

listen_request = ListenRequest()

# What a button press means at the offline stage. Deliberately the GUEST phrase,
# never "admin override": a click must not hand out admin, it goes through the
# same biometric boot a spoken "wake up" does.
CLICK_WAKE_PHRASE = "wake up"


# ==========================================
# WP-2.2: keyword-spotter wake path (vosk grammar on the AudioHub)
# ==========================================
def _kws_wait(accept, should_abort=None, clicked_value=None, stop_when_speaking=True):
    """Block until the spotter hears a phrase `accept(phrase)` allows.

    Returns (kind, value): ("hit", phrase) | ("click", clicked) | ("abort", None)
    | ("down", None) on shutdown. Returns None when KWS is unavailable (flag off,
    no hub, model missing) so the caller runs the legacy window loop unchanged.
    """
    try:
        from modules import wake_kws
        spotter = wake_kws.get_spotter()
    except Exception:
        return None
    if spotter is None:
        return None
    import time
    hit = {}
    evt = threading.Event()

    def _on_hit(phrase, mode, ms):
        if mode == "wake" and accept(phrase) and not speaker.is_system_speaking:
            hit["phrase"] = phrase
            evt.set()

    remove = spotter.add_listener(_on_hit)
    try:
        while not is_shutting_down.is_set():
            if should_abort is not None and should_abort():
                return ("abort", None)
            from modules.config import get_settings  # WP-2.5: deafen only without barge-in
            if speaker.is_system_speaking and not get_settings().jarvis_barge_in:
                time.sleep(0.1)
                continue
            clicked = listen_request.consume()
            if clicked:
                return ("click", clicked)
            if evt.wait(0.1):
                return ("hit", hit["phrase"])
        return ("down", None)
    finally:
        remove()

def wait_for_wake_word(should_abort=None):
    """STAGE 1: The Initial Boot (Only happens once)

    `should_abort` is a zero-argument predicate checked once per listen window
    (so within ~5s). Returning True makes this return "" and, crucially, leave
    the `sr.Microphone()` context — releasing the DEVICE, not just the caller.

    Review finding R5: the wake-word loop is owned by one WebSocket connection
    at a time, and until this existed the owner had no way to be told it had
    stopped being the owner. Reloading the HUD left the old connection blocked
    in here forever, holding both the ownership token and the microphone, while
    the new HUD sat view-only reporting that it was listening.
    """
    # WP-2.2: keyword-spotter path; falls through to the legacy loop when unavailable.
    # Only "wake up" boots from offline (the admin phrase is never in the grammar).
    _k = _kws_wait(lambda p: p == "wake up", should_abort)
    if _k is not None:
        kind, val = _k
        if kind == "hit":
            print("[KWS] Offline wake phrase heard.", flush=True)
            # The legacy loop below chimes on a hit; this path never did, so on a
            # KWS box "wake up" was acknowledged by nothing at all.
            try:
                from modules import absence_lock
                from modules.sfx_manager import play_sfx
                if not absence_lock.soft_locked():       # main.py refuses that wake
                    play_sfx("wake")
            except Exception:
                pass
            return val
        if kind == "click":
            print(f"[WAKE] Boot requested by {val} (mic button).", flush=True)
            return CLICK_WAKE_PHRASE
        return "" if kind == "abort" else None

    # --- LAZY IMPORT FIX: Prevents Uvicorn infinite loops on Windows ---
    from modules.wake_engine import has_human_speech
    
    recognizer = sr.Recognizer()
    recognizer.energy_threshold = 300
    
    # --- NEW: Speed optimizations to stop the mic hanging ---
    recognizer.pause_threshold = 0.5 
    recognizer.dynamic_energy_threshold = False
    
    print("[DEBUG] Attempting to connect to Microphone...", flush=True)
    
    try:
        with sr.Microphone() as source:
            print("[DEBUG] Microphone connected! Adjusting for noise...", flush=True)
            # Calibrate only on initial boot
            recognizer.adjust_for_ambient_noise(source, duration=1)
            
            # F-27: names only 'wake up'. This line was printed on every idle
            # cycle, on a screen anyone in the room can read, and the phrase it
            # advertised granted admin from a substring with no authentication.
            # The override still exists as a recovery path — it is authenticated
            # in main.py now — but it is a secret, and a secret that is printed
            # is not one.
            print("[SYSTEM] Offline. Waiting for 'wake up'...", flush=True)
            
            while not is_shutting_down.is_set():
                # R5: stand down for the connection that now owns the loop.
                # Checked here, at the top of the window, so the device is
                # released before the next 5-second listen begins.
                if should_abort is not None and should_abort():
                    print("[WAKE] Standing down — this connection no longer "
                          "owns the microphone.", flush=True)
                    return ""

                # --- DEAFEN LOOP: Disable Barge-in by ignoring wake words while speaking ---
                # WP-2.5: this is the LEGACY raw-microphone loop (no hub, no AEC, no
                # stop grammar), so barge-in cannot work here and un-deafening would
                # only let him wake on his own voice. It deafens regardless of the flag.
                if speaker.is_system_speaking:
                    import time
                    time.sleep(0.1)
                    continue

                # Click-to-talk: the HUD mic button boots him exactly as saying
                # "wake up" does (biometric path — never the admin bypass).
                clicked = listen_request.consume()
                if clicked:
                    print(f"[WAKE] Boot requested by {clicked} (mic button).", flush=True)
                    return CLICK_WAKE_PHRASE

                try:
                    # 5-second listen window for the initial wake
                    audio = recognizer.listen(source, timeout=5, phrase_time_limit=5)
                    
                    # --- NEW: Zero-Idle VAD Filter ---
                    if not has_human_speech(audio):
                        print("[VAD] Silence/Noise ignored.", flush=True)
                        continue
                        
                    print("[VAD] Speech detected. Transcribing...", flush=True)
                    text = _transcribe(recognizer, audio)
                    print(f"[STT] Heard: '{text}'", flush=True)
                    
                    # The override phrase is still RETURNED — main.py is where it
                    # is judged, and an authenticated override that never reached
                    # the judge could not boot at all. What changed is that
                    # reaching the judge is no longer the same as passing it.
                    if "wake up" in text or "admin override" in text or "wakeup" in text:
                        print(f"\n[BOOT SEQUENCE INITIATED VIA: {text}]", flush=True)
                        return text  # CRITICAL: We return the string, not a boolean
                    
                except sr.WaitTimeoutError:
                    continue 
                except sr.UnknownValueError:
                    continue 
                except Exception:
                    continue
    except Exception as e:
        print(f"[SYSTEM WARNING] No audio input detected ({e}). Running in TEXT-ONLY mode for backdoor testing.", flush=True)
        # Sleep infinitely so the system doesn't crash, allowing backdoor commands
        while not is_shutting_down.is_set():
            import time
            # With no microphone there is no spoken way in at all, so the mic
            # button is the ONLY wake path left — honour it here too.
            clicked = listen_request.consume()
            if clicked:
                print(f"[WAKE] Boot requested by {clicked} (no microphone — text mode).", flush=True)
                return CLICK_WAKE_PHRASE
            time.sleep(1)
            
    return None 

def _chime_when_called() -> None:
    """The sound that says he heard his name. Not at a locked desk: there the call is
    refused, and nobody who is meant to hear it is there."""
    try:
        from modules import absence_lock
        if absence_lock.desk_locked():
            return
        from modules.sfx_manager import play_sfx
        play_sfx("wake")
    except Exception:
        pass


def wait_for_jarvis():
    """STAGE 2: Passive Background Listening"""
    _k = _kws_wait(lambda p: p != "wake up")
    if _k is not None:
        kind, val = _k
        if kind in ("hit", "click"):
            if kind == "click":
                print(f"[WAKE] Listen requested by {val} (mic button).", flush=True)
            else:
                print("\n[JARVIS CALLED]", flush=True)
            _chime_when_called()
            return True
        return False

    # --- LAZY IMPORT FIX: Prevents Uvicorn infinite loops on Windows ---
    from modules.wake_engine import has_human_speech
    
    recognizer = sr.Recognizer()
    recognizer.energy_threshold = 300
    
    # --- NEW: Speed optimizations to make him listen instantly ---
    recognizer.pause_threshold = 0.5 
    recognizer.dynamic_energy_threshold = False
    
    try:
        with sr.Microphone() as source:
            # We DO NOT calibrate here so the mic is instantly ready
            print("[SYSTEM] Passive Listening for 'Hello Jarvis'...", flush=True)
            
            while not is_shutting_down.is_set():
                # --- BARGE-IN DISABLED (deafen while speaking) ---
                # Barge-in let the mic listen WHILE J.A.R.V.I.S. spoke, which on a
                # headset picked up his own TTS / breath-noise and re-triggered an
                # endless talk loop. Now we simply wait until he finishes speaking
                # before listening again — no interruption, no self-trigger.
                if speaker.is_system_speaking:
                    import time
                    time.sleep(0.1)
                    continue

                # Click-to-talk: same effect as being called by name. Checked
                # AFTER the deafen guard on purpose — a click while he is
                # talking stays pending (that would be barge-in, not this) and
                # fires the moment he stops, if it hasn't expired by then.
                clicked = listen_request.consume()
                if clicked:
                    print(f"[WAKE] Listen requested by {clicked} (mic button).", flush=True)
                    _chime_when_called()
                    return True

                try:
                    # Shorter 3-second timeout keeps the loop snappy
                    audio = recognizer.listen(source, timeout=3, phrase_time_limit=3)
                    
                    # --- NEW: Zero-Idle VAD Filter ---
                    if not has_human_speech(audio):
                        print("[VAD] Silence/Noise ignored.", flush=True)
                        continue
                        
                    print("[VAD] Speech detected. Transcribing...", flush=True)
                    text = _transcribe(recognizer, audio)
                    print(f"[STT] Heard: '{text}'", flush=True)
                    
                    # --- Phonetic Net (trimmed to avoid false positives) ---
                    # Only trigger on words that actually sound like "Jarvis"
                    jarvis_aliases = [
                        "hello jarvis", "hello jervis", "hello chavis",
                        "hey jarvis", "hey jervis",
                        "hi jarvis", "hi jervis",
                        "jarvis", "jervis", "chavis", "charvis"
                    ]
                    
                    # Skip very short transcriptions (likely noise fragments)
                    if len(text.strip()) < 3:
                        continue
                    
                    if any(alias in text for alias in jarvis_aliases):
                        print("\n[JARVIS CALLED]", flush=True)
                        _chime_when_called()
                        return True
                    
                except sr.WaitTimeoutError:
                    continue 
                except sr.UnknownValueError:
                    continue 
                except Exception:
                    continue
    except Exception as e:
        # Prevent crash if mic disconnected while running
        while not is_shutting_down.is_set():
            import time
            time.sleep(1)
            
    return False