"""home_weather.py - "what is the weather today?" means at home.

Run 171716: he asked it three times. The model searched the web for "weather today", with
no place in it, and he was told "30.4 °C in Jakarta". The briefing of the same evening had
the right weather, because it asks sensors.py, which knows his city.

`asked_for` tells such a question from one that names a place. It does not look for a
place: it checks that EVERY word is one that says nothing about where ("what is the
weather today"). One word it does not know ("weather in London", "the weather app") and
the question goes where it always went. brain.py uses it before a model is asked, and the
search actions use it on whatever query a model wrote.
"""
from __future__ import annotations

import re
from typing import Optional

from modules import fast_path

_WEATHER = frozenset("weather forecast abohawa".split())
#: These are about the weather only next to a word of _AIR ("the temperature" may be the CPU's).
_FEEL = frozenset("temperature raining rain hot cold humid sunny".split())
_AIR = frozenset("outside today tonight tomorrow outdoors baire ajke aajke ajker aajker".split())
#: sensors.py measures. It cannot say what comes.
_LATER = frozenset("""forecast tomorrow tonight weekend week later rain next monday tuesday wednesday
    thursday friday saturday sunday kal kalke kalker""".split())
_PLACELESS = _WEATHER | _FEEL | _AIR | _LATER | frozenset("""
    a about again ajk aj aaj akhon am an and any around at be can check could current currently day days
    do does ekhon ekhane evening find for from get give going gonna hello here hey hi hobe how how's hows
    i in is it it's its jarvis keep ki kemon know let like local look looking me moment morning my
    near nearby need now of off ok okay on our out over please report rest right say see should show
    sir so ta tell temp the then these this time to today's todays try update us want was we what
    what's whats when will with would yeah yes yep you afternoon area city home house place town
    bolo ache acche amar""".split())


def _plain(text: str) -> str:
    return fast_path.spoken_question(text)


def asked_for(text: str) -> Optional[str]:
    """"now" or "later" for a weather question without a place, else None."""
    words = _plain(text).split()
    if not words or len(words) > 16:
        return None
    have = set(words)
    if not (have & _WEATHER or (have & _FEEL and have & _AIR)) or have - _PLACELESS:
        return None
    return "later" if have & _LATER else "now"


def with_city(query: str, city: str) -> str:
    """The same question, for a search engine."""
    return f"{_plain(query)} in {city}"


#: brain.py knows a measured result by this, and then adds nothing to it (no chance of rain).
MEASURED = "Summary: Live weather in "


def line(weather: dict) -> str:
    """What sensors.py measured, as the result of a search action."""
    return (f"{MEASURED}{weather['city']} right now: {weather['temp']} °C, "
            f"{weather['condition']}, humidity {weather['humidity']}%.")


def look_up(query: str) -> "tuple[str, str]":
    """-> (the answer or "", the query to search with). Blocks on the network."""
    when = asked_for(query)
    if when is None:
        return "", query
    import sensors
    if when == "now":
        weather = sensors.fetch_weather()
        if weather:
            return line(weather), query
    return "", with_city(query, sensors.home_city())
