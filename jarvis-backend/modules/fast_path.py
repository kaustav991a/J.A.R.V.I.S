"""
fast_path.py — Deterministic Low-Latency Lane (Roadmap §3.4)
============================================================

A tiny, LLM-free fast-lane for the most common trivial commands. These need no
reasoning — matching them with regex and answering/acting directly removes the
cloud round-trip entirely, so "mute", "lock the screen", or "what time is it"
respond essentially instantly.

`match(user_text)` returns:
    None                                  → not a fast-path command (use the brain)
    {"say": "<text>"}                     → answer directly, NO action engine call
    {"action": {...}, "say": "<text>"}    → run this one action, then say the line

Deliberately conservative: it only fires on tightly-anchored phrases so it can
never hijack a real, nuanced command. Anything it isn't sure about → None → brain.
"""

from __future__ import annotations

import re
import datetime

# Strip polite/wake prefixes so "jarvis, mute" matches "mute".
_PREFIX_RE = re.compile(
    r"^\s*(hey\s+|ok\s+|okay\s+)?(jarvis|jervis)?[,\s]*\s*(please\s+|could you\s+|can you\s+)?",
    re.IGNORECASE,
)
_TRAILING_RE = re.compile(r"[\s.!,?]+$")


def _normalise(text: str) -> str:
    t = _PREFIX_RE.sub("", text or "", count=1)
    t = _TRAILING_RE.sub("", t)
    return t.strip().lower()


# (compiled pattern, builder) — first full-match wins. Patterns are anchored so
# only a command that IS essentially the trivial phrase matches.
def _time_answer() -> dict:
    now = datetime.datetime.now()
    # Windows strftime lacks %-I, so format 12-hour and strip a leading zero.
    return {"say": f"It's {now.strftime('%I:%M %p').lstrip('0')}, Sir."}


def _date_answer() -> dict:
    now = datetime.datetime.now()
    return {"say": f"It's {now.strftime('%A, %B %d, %Y')}, Sir."}


def _media(cmd: str, say: str) -> dict:
    return {"action": {"action_type": "os_control", "target": cmd}, "say": say}


_RULES: list[tuple[re.Pattern, object]] = [
    # ── Time / date — answered directly, no engine ──────────────────────────
    (re.compile(r"^(what('?s| is) the time|what time is it|tell me the time|the time)$"), _time_answer),
    (re.compile(r"^(what('?s| is) (the |today'?s )?date|what day is it|today'?s date|the date)$"), _date_answer),
    # ── Media / volume / lock — single deterministic os_control action ──────
    (re.compile(r"^(mute|mute (the )?(audio|sound|volume))$"), lambda: _media("mute", "Muted, Sir.")),
    (re.compile(r"^(unmute|unmute (the )?(audio|sound|volume))$"), lambda: _media("unmute", "Unmuted, Sir.")),
    (re.compile(r"^(pause|pause (the )?(music|track|song|media|playback)|pause it)$"),
     lambda: _media("play_pause", "Paused, Sir.")),
    (re.compile(r"^(play|resume|resume (the )?(music|track|song|media|playback)|play it)$"),
     lambda: _media("play_pause", "Resumed, Sir.")),
    (re.compile(r"^(next|next (track|song)|skip|skip (this|the) (track|song))$"),
     lambda: _media("next_track", "Skipped, Sir.")),
    (re.compile(r"^(previous|previous (track|song)|go back a (track|song)|last (track|song))$"),
     lambda: _media("prev_track", "Going back, Sir.")),
    (re.compile(r"^(lock( the| my)? (screen|pc|computer|workstation|system)|lock up|lock it)$"),
     lambda: {"action": {"action_type": "os_control", "target": "lock_screen"}, "say": "Locking down, Sir."}),
    # ── G3 gesture control + presence lock — toggled directly, no engine hop ─
    (re.compile(r"^(hand control|gesture control|gestures|hand gestures) on$"),
     lambda: _gesture_toggle(True)),
    (re.compile(r"^(hand control|gesture control|gestures|hand gestures) off$"),
     lambda: _gesture_toggle(False)),
    (re.compile(r"^(auto ?lock on|enable auto ?lock|presence lock on)$"),
     lambda: _auto_lock_toggle(True)),
    (re.compile(r"^(auto ?lock off|disable auto ?lock|presence lock off)$"),
     lambda: _auto_lock_toggle(False)),
]


def _gesture_toggle(on: bool) -> dict:
    try:
        from gesture_daemon import active_daemon   # WP-3.2: thread daemon or P2 proxy
        active_daemon().set_gestures_enabled(on)
        return {"say": f"Hand control {'engaged — show me your index finger to start' if on else 'off'}, Sir."}
    except Exception:
        return {"say": "Gesture system is not running, Sir."}


def _auto_lock_toggle(on: bool) -> dict:
    try:
        from gesture_daemon import active_daemon
        active_daemon().set_auto_lock(on)
        return {"say": f"Presence lock {'armed' if on else 'disarmed'}, Sir."}
    except Exception:
        return {"say": "Gesture system is not running, Sir."}


# An explicit lock command, however it is padded: "can you you know lock the
# screen", "lock my pc please", "engage lockdown". The anchored rule above only
# matched the bare phrase, so on 2026-11-15 the padded one went to a model, which
# said "The display is now locked" and locked nothing. A lock must be an action,
# never a sentence, so it is decided here and no model is asked.
_LOCK_CMD_RE = re.compile(
    r"\b(?:lock(?: down| up)?(?: the| my| this| that)? "
    r"(?:screen|pc|computer|workstation|system|desk|display|machine|laptop)|"
    r"(?:engage|initiate|activate|start) (?:the )?lock ?down|lock ?down (?:mode|now)|"
    r"lock (?:it|everything)(?: down| up)?)\b")
# ...unless he is asking ABOUT a lock, undoing one, or forbidding one.
_LOCK_NEGATE_RE = re.compile(
    r"\b(?:un ?lock\w*|auto ?lock|presence lock|don'?t|do not|never|not|no|why|how|when|"
    r"did|does|is|are|was|were|if|should|would|could you not|stop|cancel|disable|"
    r"locked|locks|locking|screen ?saver)\b")
_LOCK_MAX_CHARS = 90


def explicit_lock(user_text: str) -> bool:
    """True when the utterance is an instruction to lock the desk now."""
    text = re.sub(r"[^\w\s']", " ", (user_text or "").lower())
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) > _LOCK_MAX_CHARS:
        return False
    return bool(_LOCK_CMD_RE.search(text)) and not _LOCK_NEGATE_RE.search(text)


# The way OUT is decided here too. Live, 2026-11-15 13:05: he locked the desk by
# voice, the spoken exit instructions were cut off by a barge-in after "say
# 'unlock the desk'", and he said "unlock the screen". That went to a model,
# which answered "Unlock not available via command, Sir" - with the overlay up
# and him behind it. A lock with a deterministic way in and a negotiated way out
# is the 2026-08-30 incident again. Any wording of "unlock <the thing>" clears
# it, and while a voice lock is actually up, the word "unlock" alone is enough.
_UNLOCK_CMD_RE = re.compile(
    r"\bun ?lock(?: the| my| this| that)?(?: (?:screen|pc|computer|workstation|system|desk|"
    r"display|machine|laptop|it|everything|yourself))?\b")
_UNLOCK_TARGETED_RE = re.compile(
    r"\bun ?lock(?: the| my| this| that)? (?:screen|pc|computer|workstation|system|desk|"
    r"display|machine|laptop|it|everything)\b")
_UNLOCK_NEGATE_RE = re.compile(r"\b(?:don'?t|do not|never|why|how|when|did|does|is|are|was|were)\b")


def _voice_lock_up() -> bool:
    try:
        from modules import soft_lock
        return soft_lock.is_up()
    except Exception:  # noqa: BLE001
        return False


def explicit_unlock(user_text: str, *, locked: "bool | None" = None) -> bool:
    """True when the utterance is an instruction to unlock the desk."""
    text = re.sub(r"[^\w\s']", " ", (user_text or "").lower())
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) > _LOCK_MAX_CHARS:
        return False
    locked = _voice_lock_up() if locked is None else locked
    if locked:
        # behind the overlay there is nothing else "unlock" could mean, and a
        # question about it ("how do I unlock") wants the same answer
        return bool(_UNLOCK_CMD_RE.search(text)) and not re.search(r"\b(?:don'?t|do not|never)\b", text)
    return bool(_UNLOCK_TARGETED_RE.search(text)) and not _UNLOCK_NEGATE_RE.search(text)


# "can you see me" / "what am I holding" must be a LOOK, never a sentence.
# Live, 2026-11-16 00:08: both went to the model as chat. It answered "Yes, the
# camera feed is active - I can see the live image" and then, asked what he held,
# "I'm unable to identify the object" four times - claiming sight it never used,
# because nothing ever took a frame. Like a lock, this is decided here and no
# model is asked. It is NOT a `match()` rule: a fast-path action's result is
# discarded for a fixed line, and a look is worth nothing unless its result is
# spoken - so the brain emits the `look` action and the result goes through
# synthesis like read_screen.
_LOOK_RE = re.compile(
    r"\b(?:(?:can|could|do|did) you (?:still )?see (?:me|this|that|it|what)|"
    r"(?:are|is) (?:you|the camera) (?:able to )?(?:see|seeing|looking at) (?:me|this|that)|"
    r"look at (?:me|this|that|what)|"
    r"what (?:am i|i am|i'?m) (?:holding|wearing|showing|doing)|"
    r"what(?:'?s| is) (?:in )?my hand|what do i have in my hand|"
    r"what (?:do|can) you see(?: now| right now| here)?|"
    # 2026-12-19: "tell me what you see" was a sentence, not a look.
    r"(?:tell me|say|describe) what you (?:can )?see)\b")
_LOOK_NEGATE_RE = re.compile(
    r"\b(?:why|how|when|if|whether|don'?t|do not|never|stop|screen|monitor|"
    r"display|email|file|files|document|code|website|page|logs?|terminal|output|"
    r"error|errors|traceback|diff)\b")
_LOOK_MAX_CHARS = 80


def look_intent(user_text: str) -> bool:
    """True when the utterance asks JARVIS to look through the camera right now."""
    text = re.sub(r"[^\w\s']", " ", (user_text or "").lower())
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) > _LOOK_MAX_CHARS:
        return False
    return bool(_LOOK_RE.search(text)) and not _LOOK_NEGATE_RE.search(text)


# "fix this error" must READ THE SCREEN, never ask him to paste it. Desk run
# 2026-12-22 (221437, desk:536-544): he said "yeah fix fix this error see on the
# screen", the classifier picked CODER and the model asked him to share the error
# text. Only his second, more insistent turn got a read_screen. The prompt carries
# the active window's title, never its contents, so the model cannot know there
# is an error to read. Like a look, this is decided here and no model is asked; like
# a look it is not a `match()` rule, because the OCR text must reach synthesis.
# Only DEICTIC wording counts ("this error", "on my screen"): "how do I fix a
# KeyError in Python" is a coding question and stays with the model.
# "the error" points at nothing by itself, so "fix the error" counts only as the whole
# request (_FIX_THE_ERR_RE; said twice in run 170819, and the model got both).
_SCREEN_ERR_NOUN = (r"(?:errors?|exceptions?|tracebacks?|stack ?traces?|warnings?|"
                    r"crash(?:es)?|bugs?|error messages?)")
_SCREEN_ERR_RE = re.compile(
    # "fix this error", "what is this exception", "check this traceback",
    # "this python error", "these warnings"
    r"\b(?:this|that|these|those) (?:\w+ )?" + _SCREEN_ERR_NOUN + r"\b|"
    # "the error on my screen", "error in the terminal"
    # ("my own screen" counts too: WP-4.8 run 000541 said "error you can see
    # on my own screen", and the extra word broke every form below.)
    r"\b" + _SCREEN_ERR_NOUN + r" (?:on|in) (?:my|the|this)(?: own)? "
    r"(?:screen|monitor|display|terminal|console|window)\b|"
    # "check it on the screen", "see on the screen", "read what's on my screen"
    r"\b(?:read|check|see|scan|look)\b(?: \w+){0,4} (?:on|at) (?:my|the)(?: own)? screen\b|"
    r"\b(?:read|check|scan) (?:my|the)(?: own)? screen\b|"
    r"\bwhat(?:'?s| is) on (?:my|the)(?: own)? screen\b")
_SCREEN_ERR_NEGATE_RE = re.compile(
    r"\b(?:don'?t|do not|never|ignore|stop|without|forget)\b")
_SCREEN_ERR_MAX_CHARS = 100
_FIX_THE_ERR_RE = re.compile(
    r"(?:(?:hey|jarvis|yeah|yes|yep|ok|okay|alright|so|now|just|please) ){0,3}"
    r"(?:(?:can|could|will|would) you (?:please )?)?"
    r"(?:fix )?fix the errors?(?: (?:please|now|jarvis|sir))?")


def screen_error_intent(user_text: str) -> bool:
    """True when the utterance points at an error (or text) on his screen right now."""
    text = re.sub(r"[^\w\s']", " ", (user_text or "").lower())
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) > _SCREEN_ERR_MAX_CHARS:
        return False
    if _FIX_THE_ERR_RE.fullmatch(text):
        return True
    return bool(_SCREEN_ERR_RE.search(text)) and not _SCREEN_ERR_NEGATE_RE.search(text)


# A bare acknowledgement asks for nothing, so it is answered here: no model, no
# action. WP-4.8 run 000541: after a read_screen turn he said "ok", the model
# saw "[Executed: read_screen. Done.]" as the last thing it had done, and ran
# the read again. Only the WHOLE utterance counts. "ok fix this error", "okay
# open chrome" and "ok mute the tv" are commands, and never match. Yes/no words
# are left out on purpose: those answer questions. Run 222558: "yeah, thank you"
# went to the model three times. A filler may come first now. After "yeah" the word
# must be a thanks or a verdict: "yeah, okay" is how he accepts an offer.
_ACK_THANKS = (r"(?:got it|thanks(?: (?:a lot|so much))?|thank you(?: (?:so|very) much)?|cool|"
               r"great|perfect|noted|understood|nice)")
_ACK_WORD = r"(?:ok(?:ay)?|okey|alright|all right|fine|" + _ACK_THANKS + ")"
_ACK_FILLER = r"(?:(?:oh|ah|um|uh|well|right|so|and) ){0,2}(?:(?:yeah|yep) (?=" + _ACK_THANKS + r"\b))?"
_BARE_ACK_RE = re.compile(
    r"(?:(?:hey )?jarvis )?" + _ACK_FILLER + _ACK_WORD + r"(?: " + _ACK_WORD + r")?(?: (?:jarvis|sir))?")
ACK_REPLY = "Very good, Sir."


def bare_ack(user_text: str) -> bool:
    """True when the whole utterance is an acknowledgement and nothing more."""
    text = re.sub(r"[^\w\s']", " ", (user_text or "").lower())
    text = re.sub(r"\s+", " ", text).strip()
    return bool(text) and bool(_BARE_ACK_RE.fullmatch(text))


def match(user_text: str):
    """Return a fast-path directive dict, or None to defer to the brain."""
    if not user_text:
        return None
    if explicit_unlock(user_text):
        # "keep": clear the lock and leave any auto-lock setting as he had it
        return {"action": {"action_type": "unlock_desk", "target": "keep"},
                "say": "Unlocking, Sir."}
    if explicit_lock(user_text):
        return {"action": {"action_type": "os_control", "target": "lock_screen"},
                "say": "Locking down, Sir."}
    if bare_ack(user_text):
        # "ack" lets the voice door hand it to the model after all when the
        # last reply asked him something ("Shall I open it?" "Okay.").
        return {"say": ACK_REPLY, "ack": True}
    norm = _normalise(user_text)
    if not norm or len(norm) > 40:   # trivial commands are short
        return None
    for pattern, builder in _RULES:
        if pattern.fullmatch(norm):
            try:
                return builder()
            except Exception:
                return None
    return None
