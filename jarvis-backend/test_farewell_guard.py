import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_farewell_guard.py - "good night" is answered, and "you too" is not a search.

WHY THIS EXISTS
---------------
Run 033457 (desk-20261227-033457.log), 2026-12-27, two farewells in a row:

  * 'I am going to sleep': "Displays cleared and media paused. Goodnight, sir."
    Then 'YouTube channel': "Which YouTube channel should I open for you, Sir?"
  * 'good night Jarvis': the model was asked, "Good night, Sir." Then 'YouTube': the
    classifier said PC_OP, `web_search target='YouTube'` ran, the model wrote about "an
    American online video-sharing platform", and the HUD opened a panel with it.

He had said "you too" both times. The speech recognition wrote YouTube.

Now a farewell is answered by the fast path: a fixed line, no model, no action, no panel.
"You too", however it was heard, closes the conversation quietly when it is all he says
within 20 s of a farewell. Anything else that has YouTube in it is what it was.

Real: the fast path, the brain's stream, the speculation guard and main.py's voice loop and
phone door (lifted from the source). Not real: the microphone, the speech recognition, the
model and the memory. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_farewell_guard.py
"""
import ast
import asyncio
import builtins
import sys
import threading
import traceback
import types
from unittest.mock import MagicMock

import test_empty_capture as rig        # first: it isolates .env and logs/, and runs the voice loop

rig.__builtins__ = builtins             # an imported module has a dict there, and the rig looks names up

import brain  # noqa: E402
import test_fast_path_ack as ack  # noqa: E402  -- the brain with the model and the memory faked
from modules import absence_lock, action_parser, fast_path, reasoning_guard  # noqa: E402

MAIN_SRC = (rig.HERE / "main.py").read_text(encoding="utf-8")
SLEEP_SAID = "Displays cleared and media paused. Goodnight, sir."
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


# ── the words ────────────────────────────────────────────────────────────────

NIGHT = ["good night", "Good night.", "goodnight", "Goodnight!", "good night Jarvis", "good night, Jarvis.",
         "Goodnight, Jarvis!", "hey Jarvis, good night", "jarvis good night", "ok good night", "Okay, good night Jarvis.",
         "good night sir", "have a good night", "Alright Jarvis, have a good night.", "thank you, good night",
         "good night then", "good night and sweet dreams", "sweet dreams", "good night good night"]
#: said in one breath, with the "you too" as it was heard
COLLIDED = ["good night you too", "good night you to", "good night you two", "good night youtube",
            "good night YouTube channel", "Good night, you too.", "good night Jarvis, you too", "Goodnight Jarvis YouTube",
            "good night and you too", "you too good night", "YouTube, good night Jarvis", "good night you too Jarvis",
            "good night to you too"]
BYE = ["goodbye", "good bye Jarvis", "bye", "bye bye Jarvis", "see you tomorrow", "ok see you later"]
#: more than a farewell: the words after it are a command, or it is about something else
MORE = ["good night mode", "turn on good night mode", "say good night to Mousumi", "tell her good night",
        "good night, lock the screen", "good night Jarvis, shut down the computer", "good night, play some rain sounds",
        "good night, play lofi on YouTube", "good night, open YouTube", "set an alarm and good night",
        "what does good night mean in Bengali", "good evening", "good morning", "good", "night", "is it a good night to go out",
        "play the song good night", "see you", "buy", "say goodbye to her", "good night my love"]
YOUTUBE = ["open youtube", "Open YouTube.", "open the YouTube channel", "launch youtube", "go to youtube",
           "play lofi on youtube", "play despacito on YouTube", "search youtube for lofi beats",
           "search YouTube for cats", "youtube lofi beats", "youtube music", "show me YouTube trending", "close youtube",
           "pause the youtube video", "what is YouTube", "you too should see this", "you two are funny"]
ECHOES = ["you too", "You too.", "you to", "you two", "youtube", "YouTube", "YouTube.", "you tube", "YouTube channel",
          "and you too", "you too Jarvis", "Yeah, you too.", "thank you, you too", "same to you"]


def t_a_farewell_gets_one_line():
    for said, want in [(t, "Good night, Sir.") for t in NIGHT + COLLIDED] + [(t, "Goodbye, Sir.") for t in BYE]:
        got = fast_path.match(said)
        check(got == {"say": want, "farewell": True}, f"{said!r}: {want!r} and no action ({got})")
    for said in MORE:
        got = fast_path.match(said)
        check(fast_path.farewell(said) is None and not (got or {}).get("farewell"), f"{said!r} is not a farewell ({got})")
    for said in ("", None, "   ", "...", "😀"):
        check(fast_path.farewell(said) is None, f"{said!r} is not one either")


def t_real_youtube_commands_are_what_they_were():
    fast_path.note_reply("Good night, Sir.", now=100.0)
    for said in YOUTUBE:
        check(fast_path.match(said) is None and not fast_path.farewell_echo(said, now=101.0),
              f"{said!r} goes where it went, even a second after a farewell")
    fast_path.note_reply("", now=100.0)
    for said in ECHOES[:9]:
        got = fast_path.match(said)
        check(got is None and not fast_path.farewell_echo(said, now=101.0),
              f"{said!r} without a farewell before it is not swallowed ({got})")


def t_you_too_counts_only_right_after_a_farewell():
    for reply in ("Good night, Sir.", SLEEP_SAID, "Goodnight, Sir!", "Sleep well, Sir.", "Goodbye, Sir.",
                  "Rest well, Madam.", "All off. Good night, Mr. Kinshuk."):
        fast_path.note_reply(reply, now=100.0)
        for said in ECHOES:
            check(fast_path.farewell_echo(said, now=100.0 + 9.1), f"{said!r} 9 s after {reply!r} is his answer")
        check(not fast_path.farewell_echo("youtube", now=121.0), f"21 s after {reply!r} it is a request again")
        check(not fast_path.farewell_echo("youtube", now=99.0), "a clock that ran backwards opens nothing")
    for reply in ("Which YouTube channel should I open for you, Sir?", "Opening it now, Sir.", "Which site, Sir?",
                  "Good night mode is on, Sir.", "I told her good night and she replied, Sir.", "", None):
        fast_path.note_reply("Good night, Sir.", now=100.0)
        fast_path.note_reply(reply, now=103.0)
        check(not fast_path.farewell_echo("YouTube", now=104.0), f"after {reply!r}, 'YouTube' is an answer to that")


# ── the brain ────────────────────────────────────────────────────────────────

def _stream(text, user="KAUSTAV", **kw):
    with ack._Rig() as r:
        evs = list(brain.process_command_stream(text, user, cancel=threading.Event(), **kw))
    return r, evs


def t_no_model_is_asked():
    fast_path.note_reply("")
    for said in ("good night Jarvis", "good night you too", "good night youtube", "goodnight"):
        r, evs = _stream(said)
        check(evs == [("sentence", "Good night, Sir."), ("final", "Good night, Sir.")], f"{said!r}: one line ({evs})")
        check(r.llm_calls == 0 and r.classify_calls == 0, f"{said!r}: no model ({r.llm_calls}, {r.classify_calls})")
        check([m["content"] for m in r.mem.buf] == [said, "Good night, Sir."], "the turn is remembered")
    _r, evs = _stream("good night", user="MOUSUMI")
    check(evs[-1] == ("final", "Good night, Madam."), f"her title ({evs})")
    r, evs = _stream("open youtube")
    check(r.llm_calls >= 1, "'open youtube' still reaches the model")


def t_a_guess_at_his_words_asks_no_model_either():
    """The speculation runs the brain on half-heard words, before he is done."""
    fast_path.note_reply("Good night, Sir.")
    r, evs = _stream("YouTube", persist=False)
    check(evs == [("final", "")] and r.llm_calls + r.classify_calls == 0 and r.mem.buf == [],
          f"'YouTube' after the farewell: nothing is started ({evs}, {r.llm_calls} calls)")
    r, _evs = _stream("search youtube for lofi", persist=False)
    check(r.llm_calls + r.classify_calls >= 1, "a real request is still prepared")
    fast_path.note_reply("Opening it now, Sir.")
    r, _evs = _stream("YouTube", persist=False)
    check(r.llm_calls + r.classify_calls >= 1, "so is 'YouTube' after anything else")


# ── the voice door: main.py's own loop ───────────────────────────────────────

def talk(script, *, sleeps=(), user="KAUSTAV", late=0.0, on_turn=lambda text: None, **over):
    """The real loop, the real fast path. Returns what was said, sent and asked.
    `sleeps`: the utterances the model turns into the sleep protocol. `captures`: what each
    capture was opened with, {} for a plain one. `on_turn(text)` runs while the model answers."""
    asked, facts, frames, captures = [], [], [], []
    fast_path.note_reply("")

    async def stream_turn(text, who, send, **kw):
        fp = fast_path.match(text)
        if fp and not fp.get("action"):
            await send({"status": "speaking", "message": fp["say"]})
            return {"mode": "spoken", "text": fp["say"]}
        asked.append(text)
        on_turn(text)
        if text in sleeps:
            return {"mode": "action", "raw": '{"actions": [{"action_type": "sleep_protocol", "target": ""}]}'}
        await send({"status": "search_result", "message": text})
        return {"mode": "spoken", "text": f"About {text}, Sir."}

    async def run(payload, *a, **k):
        return {"result": "UI_WIDGET_TOGGLE:close_display", "success": True}

    async def rate(*a, **k):
        return None

    engine = MagicMock(name="engine")
    engine._pending_notepad_decision = engine._pending_save_decision = None
    engine.execute_with_retry = run
    shift = [0.0]
    clock = types.SimpleNamespace(monotonic=lambda: rig.time.monotonic() + shift[0])
    real, fast_path.time = fast_path.time, clock
    hear_real = rig.recorder.listen_to_mic

    def hear(cb=None, **kw):
        captures.append(kw)
        got = hear_real(cb, **kw)
        shift[0] += late                                 # so long after his last word
        return got

    rig.recorder.listen_to_mic = hear
    try:
        with rig.desk() as ear:
            said = asyncio.run(rig.conversation(
                ear, [(rig.SPEECH, s) if isinstance(s, str) and s != "wake" else s for s in script],
                frames=frames, user=user, **over,
                fast_path=fast_path, _stream_voice_turn=stream_turn, engine=engine, absence_lock=absence_lock,
                extract_and_store_memory=lambda text, who: facts.append(text), action_parser=action_parser,
                reasoning_guard=reasoning_guard, speculator=None, DATA_ACTIONS=set(),
                process_command=lambda text, who: asked.append(text) or "The one-shot model.",
                _decision_words=(), _jarvis_command_words=(), _SLEEP_PROTOCOL_SAID=SLEEP_SAID,
                _normalize_os_control_batch=lambda acts, text: acts, _actions_include_satellite=lambda acts: False,
                _is_ghost_command=lambda *a: False))
    finally:
        fast_path.time = real
        rig.recorder.listen_to_mic = hear_real
    return types.SimpleNamespace(said=said, asked=asked, facts=facts, frames=frames, captures=captures,
                                 panels=[f for f in frames if f.get("status") == "search_result"])


def t_the_second_farewell_of_the_run():
    for heard in ("YouTube", "you too", "you to", "YouTube channel"):
        r = talk(["good night Jarvis", heard])
        check(len(r.captures) == 1 and r.asked == [], f"nobody listens after a good night ({len(r.captures)}, {r.asked})")
        check(any(f.get("message") == "RESUMING STANDBY PROTOCOLS." for f in r.frames[-2:]),
              f"...he is on standby ({r.frames[-2:]})")
        # A cough that sounds like "hey jarvis" opens the microphone all the same.
        r = talk(["good night Jarvis", "wake", heard])
        check(r.asked == [] and r.facts == [], f"good night, then {heard!r}: no model at all ({r.asked}, {r.facts})")
        check(r.panels == [], f"...and no panel ({r.panels})")
        check(r.frames[-1].get("status") == "online" or r.frames[-2].get("message") == "RESUMING STANDBY PROTOCOLS.",
              f"...he goes back to standby ({r.frames[-2:]})")
        check(any(f.get("message") == "RESUMING STANDBY PROTOCOLS." for f in r.frames), "...and the HUD is told")
    r = talk(["good night Jarvis", "wake", "YouTube", "wake", "open youtube"])
    check(r.asked == ["open youtube"] and r.facts == ["open youtube"],
          f"called again, 'open youtube' is a request like any other ({r.asked})")
    r = talk(["good night Jarvis", "wake", "open youtube"])
    check(r.asked == ["open youtube"], f"and so it is straight after the farewell ({r.asked})")


def t_the_window_closes():
    r = talk(["good night Jarvis", "wake", "YouTube"], late=21.0)
    check(r.asked == ["YouTube"], f"'YouTube' 21 s later is asked for ({r.asked})")
    r = talk(["what is the weather", "YouTube"])
    check(r.asked == ["what is the weather", "YouTube"], f"and so it is after any other turn ({r.asked})")
    r = talk(["good night Jarvis", "wake", "what is the weather", "YouTube"])
    check(r.asked == ["what is the weather", "YouTube"], f"a turn in between closes the window ({r.asked})")


def t_the_first_farewell_of_the_run():
    r = talk(["I am going to sleep", "YouTube channel"], sleeps=("I am going to sleep",))
    check(len(r.captures) == 1, f"nor does he listen after the sleep protocol ({len(r.captures)})")
    r = talk(["I am going to sleep", "wake", "YouTube channel"], sleeps=("I am going to sleep",))
    check(SLEEP_SAID in r.said, f"the sleep protocol says goodnight ({r.said})")
    check(r.asked == ["I am going to sleep"] and r.panels == [],
          f"'YouTube channel' after it asks nobody 'which channel' ({r.asked})")


# ── the other two doors, and the wiring ──────────────────────────────────────

def _function(name):
    tree = ast.parse(MAIN_SRC)
    return next(ast.get_source_segment(MAIN_SRC, n) for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def t_every_farewell_he_says_aloud_opens_the_window():
    check(MAIN_SRC.count(SLEEP_SAID) == 1, "the sleep protocol's line exists once")
    check(MAIN_SRC.count("speak_text(_SLEEP_PROTOCOL_SAID)") == 2
          and MAIN_SRC.count("fast_path.note_reply(_SLEEP_PROTOCOL_SAID)") == 2, "both desk doors note it when they say it")
    loop, typed, phone = (_function(n) for n in ("_voice_turn_loop", "backdoor_command", "run_remote_command"))
    check(loop.count("fast_path.farewell_echo(command_text)") == 1, "the voice loop looks for the echo")
    check("farewell_echo" not in typed and "farewell_echo" not in phone,
          "typed words were not misheard: the desk's text box and the phone keep 'youtube'")
    check("fast_path.note_reply(_fp_say)" in typed, "a typed good night is answered aloud, so it opens the window")
    check('_fp.get("farewell") and tier != ADMIN_TIER' in phone, "a guest on the phone gets a warm answer, not this line")
    for name, src in (("voice", loop), ("typed", typed), ("phone", phone)):
        check("fast_path.farewell(command_text)" in src, f"{name}: no model looks for a fact in a good night")


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
    check(str(rig._config.get_settings().jarvis_log_dir) == rig._TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
