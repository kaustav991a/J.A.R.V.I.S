import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_speaking_state.py - while he says an answer that was looked up, the HUD shows SPEAKING.

Run 182700: "25 °C in Ichhapur currently, Sir" was spoken with the orb in the amber of
EXECUTING and READY on the pill. The three functions that stream such an answer showed its
text and never said that he was speaking.

Real: those functions and the voice loop (lifted from main.py), the voice session that turns
a frame into a state, the HUD's own pill and orb rules (run in node). Not real: the
microphone, the speech, the model, the weather. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_speaking_state.py
"""
import ast
import asyncio
import builtins
import contextlib
import io
import json
import shutil
import subprocess
import sys
import threading
import traceback
import types
from unittest.mock import MagicMock

import test_empty_capture as rig        # first: it isolates .env and logs/, and runs the voice loop

rig.__builtins__ = builtins             # an imported module has a dict there, and the rig looks names up

from modules import absence_lock, action_parser, contracts, fast_path, reasoning_guard  # noqa: E402
from modules.voice_loop import VoiceLoopOwnership  # noqa: E402
from modules.voice_session import VoiceSession  # noqa: E402

FRONTEND = rig.HERE.parent / "jarvis-frontend"
MAIN = ast.parse((rig.HERE / "main.py").read_text(encoding="utf-8"))
ONE, TWO = "It is 25 degrees in Ichhapur, Sir.", "Haze, and 61 percent humidity."
BOTH = f"{ONE} {TWO}"
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


class Desk:
    """The voice session, and what its state was while each sentence was in the air."""

    def __init__(self, cut_after=None):
        self.frames, self.states, self.during = [], [], []
        self.flag, self.cut_after = asyncio.Event(), cut_after
        self.session = VoiceSession(run_body=None, broadcast=self._broadcast, set_state=self._state,
                                    ownership=VoiceLoopOwnership())

    async def _broadcast(self, frame):
        self.frames.append(frame)

    async def _state(self, state, *, legacy=None, **kw):
        self.states.append(state.value)
        if legacy:
            self.frames.append(legacy)

    async def send(self, frame):
        await self.session.safe_send(frame)

    async def speak_text(self, text, **kw):
        await asyncio.sleep(0.005)                       # the audio is on its way
        self.during.append((text, self.states[-1], self.frames[-1].get("status")))
        if self.cut_after == len(self.during):
            self.flag.set()

    def functions(self):
        """The three streaming answers of main.py, wired to this desk."""
        def sentences(*a, **k):
            yield from (ONE, TWO)

        async def briefing(*a, **k):
            for s in (ONE, TWO):
                yield s

        names = ("_reply_frames", "_stream_synthesize_speak", "_stream_briefing_speak", "_stream_deep_memory_speak")
        body = [n for n in MAIN.body if getattr(n, "name", None) in names]
        ns = {"asyncio": asyncio, "threading": threading, "interrupt_flag": self.flag,
              "speaker": types.SimpleNamespace(speak_text=self.speak_text), "episodic_memory": MagicMock(),
              "_BRIEFING_EPISODIC_PLACEHOLDER": "", "synthesize_info_gen": sentences,
              "synthesize_deep_memory_gen": sentences, "synthesize_briefing_gen": briefing}
        exec(compile(ast.Module(body=body, type_ignores=[]), "main.py", "exec"), ns)
        return ns


#: name -> (how it is called, the frame that carries its text)
ANSWERS = {
    "weather": (lambda f, send: f["_stream_synthesize_speak"]("weather", "[tavily_search]: 25", "KAUSTAV", send, False), "complete"),
    "web search": (lambda f, send: f["_stream_synthesize_speak"]("news", "[web_search]: x", "KAUSTAV", send, True), "search_result"),
    "briefing": (lambda f, send: f["_stream_briefing_speak"]("brief me", "[BRIEFING_DATA]", "KAUSTAV", send), "complete"),
    "deep memory": (lambda f, send: f["_stream_deep_memory_speak"]("facts", "KAUSTAV", send), "complete"),
}


def answer(name, **kw):
    async def go():
        d = Desk(**kw)
        await d.send({"status": "executing", "intent": {}})
        with contextlib.redirect_stdout(io.StringIO()):
            d.text = await ANSWERS[name][0](d.functions(), d.send)
        return d
    return asyncio.run(asyncio.wait_for(go(), 10))


def t_each_answer_is_spoken_as_speaking():
    for name, (_, carries) in ANSWERS.items():
        d = answer(name)
        check(d.during == [(ONE, "SPEAKING", "speaking"), (TWO, "SPEAKING", "speaking")],
              f"{name}: SPEAKING while each sentence is said ({d.during})")
        said = [f["message"] for f in d.frames if f.get("status") == "speaking"]
        check(said == [ONE, BOTH], f"{name}: the text grows with him ({said})")
        shown = [f["result"] for f in d.frames if f.get("status") == carries][:2]
        check(shown == [ONE, BOTH], f"{name}: its {carries} frames are still there ({shown})")
        check(d.frames[-1] == {"status": "complete", "result": BOTH} and d.text == BOTH,
              f"{name}: the last frame no longer says that he speaks ({d.frames[-1]})")


def t_cut_off_he_does_not_speak_on():
    for name in ANSWERS:
        d = answer(name, cut_after=1)
        said = [f["message"] for f in d.frames if f.get("status") == "speaking"]
        check(len(d.during) == 1 and said == [ONE], f"{name}: nothing after a stop ({said})")


def weather_turn():
    """The whole turn, from his question to the open follow-up window. -> the HUD's frames"""
    frames = []

    async def run(payload, *a, **k):
        return {"result": "Summary: Live weather in Ichhapur right now: 25 °C", "success": True}

    with rig.desk() as ear:
        d = Desk()

        async def send(frame):
            frames.append(frame)
        lifted = d.functions()
        spoken = []

        async def speak_text(text, **kw):
            spoken.append((text, frames[-1].get("status") if frames else None))
        lifted["speaker"].speak_text = speak_text

        async def synth(query, raw, who, _send, web, **kw):
            async def both(frame):
                await send(frame)
            return await lifted["_stream_synthesize_speak"](query, raw, who, both, web)

        asyncio.run(rig.conversation(
            ear, [(rig.SPEECH, "what is the weather today"), (rig.SILENCE, "")], frames=frames,
            get_settings=lambda: types.SimpleNamespace(jarvis_stream_turn=False), fast_path=fast_path,
            process_command=lambda text, who: json.dumps({"actions": [{"action_type": "tavily_search", "target": text}]}),
            action_parser=action_parser, reasoning_guard=reasoning_guard, speculator=None, absence_lock=absence_lock,
            DATA_ACTIONS={"tavily_search"}, _stream_synthesize_speak=synth, get_last_sass_index=lambda: 50,
            engine=types.SimpleNamespace(execute_with_retry=run, new_trace_id=lambda: "t1",
                                         _pending_notepad_decision=None, _pending_save_decision=None),
            _normalize_os_control_batch=lambda acts, text: acts, _actions_include_satellite=lambda acts: False,
            _is_ghost_command=lambda *a: False, _is_simple_goodbye=lambda *a: False,
            answer_or_admission=lambda t: t, _decision_words=(), _jarvis_command_words=(), _QUEUE_STATUS_PHRASES=()))
    return frames, spoken


NODE = """
import { readFileSync } from "node:fs";
import { pillState } from "./src/voicePill.js";
import { visualState } from "./src/voiceVisual.js";
const rows = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify(rows.map(([state, status]) => [pillState(status).label, visualState(state, status)])));
"""


def t_the_weather_from_question_to_follow_up():
    frames, spoken = weather_turn()
    at = next((i for i, f in enumerate(frames) if f.get("status") == "executing"), None)
    check(at is not None, f"the action runs ({[f.get('status') for f in frames]})")
    if at is None:
        return
    rest = frames[at:]

    async def states():
        d = Desk()
        rows = []
        for f in rest:
            await d.send(dict(f))
            rows.append([d.states[-1], f.get("status")])
        return rows
    rows = asyncio.run(states())
    names = [s for i, (s, _) in enumerate(rows) if i == 0 or rows[i - 1][0] != s]
    check(names[:3] == ["EXECUTING", "SPEAKING", "FOLLOWUP_LISTENING"], f"amber, speaking, then his turn ({names})")
    check(names[-1] == "STANDBY", f"and standby when he says nothing more ({names})")

    node = shutil.which("node")
    check(node is not None, "node is on PATH (the HUD is built with it)")
    if node is None:
        return
    p = subprocess.run([node, "--input-type=module", "-e", NODE], cwd=FRONTEND, input=json.dumps(rows),
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    check(p.returncode == 0, f"the HUD's own rules ran ({p.stderr[-300:]})")
    if p.returncode:
        return
    seen = [tuple(x) for x, (_, status) in zip(json.loads(p.stdout), rows) if status == "speaking"]
    check(len(seen) == 2 and set(seen) == {("SPEAKING", "SPEAKING")}, f"the pill and the orb both say SPEAKING ({seen})")


def t_a_typed_turn_does_not_stay_speaking():
    """It has no follow-up frame: what the function sends last is what stays on the pill."""
    for name in ANSWERS:
        check(answer(name).frames[-1]["status"] == "complete", f"{name}: ends on 'complete'")
    check(contracts.VoiceState.SPEAKING.value == "SPEAKING", "the state's name is the HUD's")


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
