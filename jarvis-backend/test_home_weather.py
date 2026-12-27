import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_home_weather.py - "what is the weather today?" is about home.

Run 171716: asked three times, the web was searched for "weather today" and he was told the
temperature in Jakarta, while the briefing of that evening had the right one from sensors.py.

Real: the recogniser, brain.py's two entry points, the engine's two search actions, sensors.py.
Not real: every network call (requests, Tavily, DuckDuckGo), the model, memory. No .env, no
row in logs/.

Run: venv\\Scripts\\python.exe test_home_weather.py
"""
import asyncio
import contextlib
import io
import json
import os
import sys
import threading
import traceback
import types

import test_empty_capture as rig        # first: it isolates .env and logs/ for every later import
import test_fast_path_ack as ack

import brain  # noqa: E402
import sensors  # noqa: E402
import action_engine  # noqa: E402
from modules import fast_path  # noqa: E402

try:
    from modules import home_weather
except ImportError:                                       # as it was before this fix
    home_weather = types.SimpleNamespace(asked_for=lambda t: None, MEASURED="(none)")

KEY = "harness-key-0123456789"
CITY = "Ichhapur"
# What he said in the run, as it was transcribed, and what the model made of it.
HIS = ("hey Jarvis what is the weather today", "how is the weather today",
       "how is the weather today weather weather weather")
NOW = HIS + ("weather today", "what is the weather today", "what's the weather like", "how's the weather",
             "How is the weather outside?", "weather outside", "can you tell me the current weather please",
             "so what what is the weather like right now", "is it hot outside", "how cold is it outside",
             "what's the temperature outside", "weather", "ajker weather kemon", "what is the weather at home")
LATER = ("will it rain today", "what's the weather tomorrow", "weather forecast", "weather this weekend",
         "is it going to rain tomorrow", "weather on monday")
ELSEWHERE = ("weather in London", "what is the weather in London today", "how's the weather in Jakarta",
             "London weather today", "weather today in new york", "what is the weather there")
NOT_WEATHER = ("open the weather app", "what is the temperature of the sun", "what is the cpu temperature",
               "play the song weather with you", "what time is it", "is the coffee hot", "what is a cold",
               "remind me to check the weather at five", "it was nice weather for a match", "", "today")
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print("FAIL  " + label.replace(KEY, "<the key>"))


class Web:
    """Every way out of the machine. `measured` False: the weather service does not answer."""

    def __init__(self, measured=True, tavily=True):
        self.measured, self.tavily = measured, tavily
        self.sensed, self.searched, self.log = [], [], io.StringIO()

    def __enter__(self):
        web = self

        def get(url, params=None, timeout=None):
            web.sensed.append((url, params["q"]))
            if not web.measured:
                raise sensors.requests.exceptions.ConnectTimeout("no answer")
            return types.SimpleNamespace(status_code=200, json=lambda: {
                "main": {"temp": 20.2, "humidity": 60}, "weather": [{"main": "Haze"}]})

        class Tavily:
            def __init__(self, api_key=None):
                pass

            def search(self, query, **kw):
                web.searched.append(query)
                return {"answer": f"found for {query}", "results": []}

        class Duck:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def text(self, query, **kw):
                web.searched.append(query)
                return [{"title": "t", "body": f"found for {query}"}]

        self.saved = (sensors.requests.get, sensors.API_KEY, sys.modules.get("tavily"), action_engine.DDGS,
                      os.environ.get("TAVILY_API_KEY"))
        sensors.requests.get, sensors.API_KEY, action_engine.DDGS = get, KEY, Duck
        sys.modules["tavily"] = types.SimpleNamespace(TavilyClient=Tavily)
        os.environ.pop("TAVILY_API_KEY", None)
        if self.tavily:
            os.environ["TAVILY_API_KEY"] = KEY
        self.out = contextlib.redirect_stdout(self.log)
        self.out.__enter__()
        return self

    def __exit__(self, *exc):
        self.out.__exit__(*exc)
        sensors.requests.get, sensors.API_KEY, tavily, action_engine.DDGS, key = self.saved
        sys.modules.pop("tavily", None)
        if tavily is not None:
            sys.modules["tavily"] = tavily
        os.environ.pop("TAVILY_API_KEY", None)
        if key is not None:
            os.environ["TAVILY_API_KEY"] = key
        return False


ENGINE = action_engine.ActionEngine.__new__(action_engine.ActionEngine)
DOORS = ("_tavily_search", "_web_search")


def search(door, query, **kw):
    with Web(**kw) as web:
        web.answer = getattr(ENGINE, door)(query)
    return web


# ── which question is it ─────────────────────────────────────────────────────

def t_what_counts():
    for words, want in ((NOW, "now"), (LATER, "later"), (ELSEWHERE + NOT_WEATHER, None)):
        for said in words:
            got = home_weather.asked_for(said)
            check(got == want, f"{said!r}: {want} ({got})")


# ── the search actions, whoever chose them ───────────────────────────────────

def t_without_a_place_it_is_measured_at_home():
    for door in DOORS:
        for query in NOW:
            web = search(door, query)
            check([c for _, c in web.sensed] == [CITY] and web.searched == [],
                  f"{door}({query!r}): sensors.py, and no web search ({web.sensed}, {web.searched})")
            check(CITY in web.answer and "20" in web.answer and "Haze" in web.answer,
                  f"{door}({query!r}): and the answer names the city ({web.answer[:90]})")


def t_a_named_place_is_searched_as_before():
    for door in DOORS:
        for query in ELSEWHERE + ("who won the match today",):
            web = search(door, query)
            check(web.sensed == [] and web.searched == [query],
                  f"{door}({query!r}): searched, word for word ({web.sensed}, {web.searched})")


def t_no_bare_weather_search_ever():
    for door in DOORS:
        for tavily in (True, False):
            for query, kw in [(q, {}) for q in LATER] + [(q, {"measured": False}) for q in NOW]:
                web = search(door, query, tavily=tavily, **kw)
                bare = [q for q in web.searched if CITY not in q]
                check(bare == [], f"{door}({query!r}), tavily={tavily}: always with the city ({bare})")
                if tavily or door == "_web_search":
                    check(len(web.searched) == 1, f"{door}({query!r}): one search ({web.searched})")


def t_his_city_is_the_setting():
    settings = rig._config.get_settings()
    was = settings.jarvis_city
    object.__setattr__(settings, "jarvis_city", "Durgapur")
    try:
        web = search("_tavily_search", "weather today")
        check([c for _, c in web.sensed] == ["Durgapur"], f"JARVIS_CITY is asked for ({web.sensed})")
        web = search("_tavily_search", "weather tomorrow")
        check(web.searched == ["weather tomorrow in Durgapur"], f"...and searched for ({web.searched})")
    finally:
        object.__setattr__(settings, "jarvis_city", was)


def t_the_log():
    web = search("_tavily_search", "weather today")
    log = web.log.getvalue()
    check(f"[SENSORS] weather ok: {CITY} 20 C, Haze, humidity 60%" in log, f"a success is one line ({log})")
    check(KEY not in log and "appid" not in log, "...without the key")
    check(all(u.startswith("https://") for u, _ in web.sensed), "asked over https")
    log = search("_tavily_search", "weather today", measured=False).log.getvalue()
    check("weather ok" not in log and KEY not in log, f"a failure is not one, and shows no key ({log})")


# ── the brain ────────────────────────────────────────────────────────────────

def _streamed(text, **kw):
    with ack._Rig() as r, contextlib.redirect_stdout(io.StringIO()):
        evs = list(brain.process_command_stream(text, "KAUSTAV", cancel=threading.Event(), **kw))
    return r, evs


def t_no_model_chooses():
    for said in HIS + ("will it rain today",):
        r, evs = _streamed(said)
        acts = [json.loads(e[1])["actions"] for e in evs if e[0] == "action"]
        check(acts == [[{"action_type": "tavily_search", "target": said}]] and evs[-1] == ("final", ""),
              f"{said!r}, streamed: the search action with his words ({evs})")
        check(r.llm_calls == 0 and r.classify_calls == 0, f"{said!r}: no model is asked ({r.llm_calls}, {r.classify_calls})")
        check([m["role"] for m in r.mem.buf] == ["user", "assistant"], "the turn is remembered")
        with ack._Rig() as r, contextlib.redirect_stdout(io.StringIO()):
            raw = brain.process_command(said, "KAUSTAV")
        check(isinstance(raw, str) and raw.startswith("{") and
              json.loads(raw)["actions"] == [{"action_type": "tavily_search", "target": said}] and r.llm_calls == 0,
              f"{said!r}, in one piece: the same ({str(raw)[:90]})")
    r, evs = _streamed(HIS[1], persist=False)
    check(evs == [("final", "")] and r.mem.buf == [], f"a guess ahead of time does nothing ({evs})")
    r, evs = _streamed("what is the weather in London")
    check(r.llm_calls > 0, "a named place goes to the model, as before")


def t_nothing_is_added_to_a_measurement():
    web = search("_tavily_search", "weather today")
    rule = brain._synthesis_delivery_rule_three(f"[tavily_search]: {web.answer}", "weather today")
    check(rule == brain._SYNTHESIS_RULE3_STRICT_TOOLS, "measured: only what was measured is said, no chance of rain")
    rule = brain._synthesis_delivery_rule_three("[tavily_search]: Summary: 14 degrees in London", "weather in London")
    check(rule == brain._SYNTHESIS_RULE3_STANDARD, "found on the web: as before")


# ── the clock (the same run, 17:27:08: "5:24 PM") ────────────────────────────

def t_the_clock_is_never_a_models_guess():
    class Clock(fast_path.datetime.datetime if hasattr(fast_path.datetime, "datetime") else fast_path.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 27, 17, 27, 8)

    real = fast_path.datetime
    fast_path.datetime = types.SimpleNamespace(datetime=Clock) if hasattr(real, "datetime") else Clock
    try:
        for said in ("yeah what what time is it", "and what what is the time", "what time is it", "so uh what time is it now",
                     "Jarvis, can you tell me the time?", "what's the time right now"):
            fp = fast_path.match(said) or {}
            check("5:27" in str(fp.get("say")), f"{said!r}: the clock's time ({fp.get('say')})")
            fast = _streamed(said)[0]
            check(fast.llm_calls == 0, f"{said!r}: no model is asked")
        for said in ("what what day is it", "yeah what you know day is it", "what day is it today", "what's the date"):
            fp = fast_path.match(said) or {}
            check("27" in str(fp.get("say")) and "December" in str(fp.get("say")), f"{said!r}: the calendar's day ({fp.get('say')})")
    finally:
        fast_path.datetime = real
    for said in ("what time is it in London", "what time is my meeting", "what is the time difference with tokyo",
                 "what day is christmas", "time", "it is time", "what time is it going to rain", "set the time",
                 "what is the date of the exam"):
        check(fast_path.match(said) is None, f"{said!r} is another question ({fast_path.match(said)})")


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
