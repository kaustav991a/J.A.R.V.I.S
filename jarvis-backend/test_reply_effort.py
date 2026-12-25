import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_reply_effort.py - the reply's reasoning effort, an honest first-word time, and a
classify prompt without rules its answer cannot carry.

WP-4.8 run 004205: the [LLM] line's time was 266 to 982 ms short of the first word. Groq
opens a stream with a chunk that carries no text, and the router stopped its clock there.
classify_intent sent 1,484 characters about
list_directory / find_file on every turn, and its JSON has no field for either.

The router, its Groq leg and the real prompt are used; the Groq client is a fake. No
network, no .env, no row in logs/.
"""
import ast
import contextlib
import io
import os
import re
import sys
import tempfile
import time
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-reply-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()
from modules import llm_router as lr  # noqa: E402

FLAG = "JARVIS_REPLY_REASONING_EFFORT"
MSGS = [{"role": "user", "content": "how does a jet engine work"}]
_checks, _fails = 0, []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def ask(chunks=("Four ", "stages."), *, model="openai/gpt-oss-test", order=("groq",), fail=None,
        backup="Backup.", **kw):
    """One router call. `chunks` is Groq's stream, a number is a wait in seconds.
    Returns (text, kwargs Groq got, breakers opened, log)."""
    sent, trips, log = [], [], io.StringIO()

    def stream():
        for c in chunks:
            if isinstance(c, float):
                time.sleep(c)
            else:
                yield types.SimpleNamespace(choices=[types.SimpleNamespace(
                    delta=types.SimpleNamespace(content=c))])

    def create(**k):
        sent.append(k)
        if fail:
            raise RuntimeError(fail)
        return stream()

    client = types.SimpleNamespace(chat=types.SimpleNamespace(
        completions=types.SimpleNamespace(create=create)))
    fakes = {"GROQ_MODEL": model, "_route_order": lambda *a, **k: list(order),
             "_cloud_breaker_open": lambda n: False,
             "_trip_cloud_breaker": lambda n, e=None: trips.append(n),
             "run_with_key_rotation": lambda fn: fn(client),
             "_call_openrouter": lambda *a, **k: iter([backup])}
    saved = {n: getattr(lr, n) for n in fakes}
    for n, v in fakes.items():
        setattr(lr, n, v)
    try:
        with contextlib.redirect_stdout(log):
            text = "".join(lr.universal_llm_call(MSGS, stream=True, **kw))
    finally:
        for n, v in saved.items():
            setattr(lr, n, v)
    return text, sent, trips, log.getvalue()


@contextlib.contextmanager
def flag(value):
    os.environ.pop(FLAG, None)
    if value is not None:
        os.environ[FLAG] = value
    try:
        yield
    finally:
        os.environ.pop(FLAG, None)


def t_the_clock_stops_at_the_first_word():
    text, _, _, log = ask(("", None, 0.15, "Four ", "stages."))
    ms = int((re.search(r"(\d+) ms \(", log) or [0, 0])[1])
    check(text == "Four stages.", f"the reply is whole ({text!r})")
    check(ms >= 140, f"an empty opening chunk does not stop the clock ({ms} ms of a 150 ms wait)")
    check("(first word)" in log, f"and the line says what it timed ({log.strip()!r})")
    text, _, _, _ = ask((" ", "\n", "Four"))
    check(text == " \nFour", f"blank chunks before the word are kept ({text!r})")


def t_a_stream_without_a_word_escalates():
    text, _, trips, log = ask(("", None), order=("groq", "openrouter"))
    check(text == "Backup.", f"the next provider answers ({text!r})")
    check(trips == ["groq"] and "groq answered" not in log, f"groq is not logged as an answer ({trips})")


def t_the_effort_goes_to_the_reply_only():
    with flag(None):
        _, plain, _, _ = ask()
        _, unset, _, _ = ask(purpose="reply")
    check(plain == unset, "unset: the request is byte for byte the same")
    with flag("low"):
        _, sent, _, _ = ask(purpose="reply")
        check(sent[0] == {**plain[0], "reasoning_effort": "low"}, f"set: only the effort is added ({sent[0]})")
        _, sent, _, _ = ask()
        check(sent == plain, "a call that is not the reply does not get it")
        _, sent, _, _ = ask(purpose="classify")
        check(sent == plain, "nor does classify")
        _, sent, _, _ = ask(purpose="reply", model="plain-model")
        check("reasoning_effort" not in sent[0], "nor a model that does not reason")
    with flag("turbo"):
        _, sent, _, log = ask(purpose="reply")
        check(sent == plain and f"{FLAG}='turbo'" in log, f"an unknown effort is reported, not sent ({log!r})")


def t_a_failure_under_the_flag_is_its_own():
    with flag("low"):
        text, _, trips, _ = ask(purpose="reply", fail="400 bad effort", order=("groq", "openrouter"))
        check(text == "Backup." and trips == [], f"set: the turn escalates, no breaker opens ({text!r}, {trips})")
        _, _, trips, _ = ask(purpose="reply", model="plain-model", fail="500", order=("groq", "openrouter"))
        check(trips == ["groq"], f"set but not applicable: the breaker works as before ({trips})")
    with flag(None):
        _, _, trips, _ = ask(purpose="reply", fail="500", order=("groq", "openrouter"))
        check(trips == ["groq"], f"unset: the breaker works as before ({trips})")


BRAIN = ast.parse((HERE / "brain.py").read_text(encoding="utf-8"))
FUNCS = {n.name: n for n in ast.walk(BRAIN) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def t_brain_marks_the_replies():
    for name in ("process_command", "process_command_stream", "process_stream",
                 "synthesize_info", "synthesize_info_gen"):
        for c in ast.walk(FUNCS[name]):
            if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "universal_llm_call":
                got = [getattr(k.value, "value", None) for k in c.keywords if k.arg == "purpose"]
                check(got == ["reply"], f"{name}: the spoken answer is a reply ({got})")


def t_the_classify_prompt_asks_only_for_what_it_returns():
    prompt = next(n.value.value for n in FUNCS["classify_intent"].body if isinstance(n, ast.Assign))
    check(not re.search(r"list_directory|find_file|FILE SYSTEM ROUTING", prompt), "the file rules are gone")
    keys = re.findall(r'^"(\w+)":', prompt, re.M)
    check(keys == ["intent", "emotion", "sarcasm_allowed", "brevity_mode", "response_mode", "sass_index"],
          f"all six fields are still asked for ({keys})")
    for word in ("CODER", "PC_OP", "MENTOR", "GENERAL", "CASUAL", "URGENT", "FRUSTRATED", "INQUISITIVE",
                 "SOMBER", "TACTICAL", "DEV", "CINEMATIC"):
        check(len(re.findall(rf"\b{word}\b", prompt)) >= 2, f"{word} is still offered and explained")
    check("- PC_OP: file management" in prompt, "a file request still routes to PC_OP")
    check("MEMORY ROUTING RULE" in prompt and prompt.endswith("Output ONLY raw JSON. No markdown, no explanation."),
          "the memory rule and the closing line stay")
    check(len(prompt) < 5000, f"the prompt is shorter ({len(prompt)} characters)")


if __name__ == "__main__":
    for _n, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_n} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
