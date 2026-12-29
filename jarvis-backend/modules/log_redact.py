"""log_redact.py -- no API key in a printed URL or request error.

`requests` puts the whole path of a failed request in the text of its error, the query
string included, and some services take their key there. WP-4.8 run 122215: the weather
service timed out and its key stood in the desk log.

    print(f"[SENSORS] Connection Error: {redact(e, API_KEY)}")

masks the value of a sensitive query parameter wherever it stands, and every secret the
caller names, as it is and as a URL has it. Host, path, status and all other parameters
stay, because they are what the log line is for.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, quote_plus

MASK = "<redacted>"

#: name=value, also with the "=" escaped (a URL inside a URL). The name must not be the
#: tail of a longer word ("monkey"), but "x_key" is a key.
_PARAM = re.compile(
    r"(?<![a-z])((?:app_?id|(?:api|access|auth)[_-]?(?:key|token)|key|token|secret|password)(?:=|%3D))"
    r"(?:(?!%26)[^\s&'\"<>()\[\]])+", re.IGNORECASE)
#: What `redact_foreign` looks for as well: a key by its shape, wherever it stands.
_SHAPES = (
    (re.compile(r"://[^/\s:@]+:[^/\s@]+@"), "://" + MASK + "@"),
    (re.compile(r"\b(bearer|basic)\s+[\w.~+/=-]{6,}", re.IGNORECASE), r"\1 " + MASK),
    # "api_key": "...", AUTH_TOKEN=..., password: ...
    (re.compile(r"""([\w-]*(?:key|token|secret|passw(?:or)?d|authorization|credential|cookie)s?["']?\s*[:=]\s*)"""
                r"""("[^"]*"?|'[^']*'?|[^\s,;}\]]+)""", re.IGNORECASE), r"\1" + MASK),
    (re.compile(r"\b\d{8,10}:[\w-]{30,}"), MASK),                                   # a Telegram bot
    (re.compile(r"\b(?:sk|pk|rk|gsk|gh[oprsu]|github_pat|glpat|xox[abeoprs]|AIza|hf|nvapi|tvly|ya29|eyJ)"
                r"[-_.]?[\w.-]{12,}"), MASK),
    (re.compile(r"(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{32,}"), MASK),        # long, letters and digits
)
FOREIGN_LIMIT = 300
#: shorter than this a "secret" is a stray setting, and masking it would eat the text
_MIN_SECRET = 6


def redact(text: Any, *secrets: Any) -> str:
    """`text` (a string or an exception) for the log. Never raises."""
    try:
        out = str(text)
    except Exception:  # noqa: BLE001 -- an error that cannot be printed still has a name
        return type(text).__name__
    for secret in secrets:
        s = str(secret or "").strip()
        if len(s) >= _MIN_SECRET:
            for form in (s, quote(s, safe=""), quote_plus(s)):
                out = out.replace(form, MASK)
    return _PARAM.sub(lambda m: m.group(1) + MASK, out)


def _without(text: str, secrets: "list[str]", n: int = 12) -> str:
    """`text` without any piece of a secret that is `n` characters or longer: a program that
    complains about what it was given rarely repeats all of it."""
    pieces = {s[i:i + n] for s in secrets for i in range(min(len(s), 50_000) - n + 1)}
    out, i = [], 0
    while pieces and i < len(text):
        end = i + n
        if text[i:end] in pieces:
            while end < len(text) and text[end - n + 1:end + 1] in pieces:
                end += 1
            out.append(MASK)
            i = end
        else:
            out.append(text[i])
            i += 1
    return "".join(out) if pieces else text


def redact_foreign(text: Any, *secrets: Any, limit: int = FOREIGN_LIMIT) -> str:
    """`redact` for words that somebody else's program chose. A piece of a secret goes like
    all of it, so does anything with the shape of a key, and what is left is one line of at
    most `limit` characters."""
    try:
        out = str(text)[:20 * limit]
    except Exception:  # noqa: BLE001
        return type(text).__name__
    given = [str(s) for s in secrets if s]
    out = redact(_without(out, given), *(s for s in given if len(s) <= len(out)))
    for shape, instead in _SHAPES:
        out = shape.sub(instead, out)
    out = " ".join("".join(c if c.isprintable() else " " for c in out).split())
    return out if len(out) <= limit else out[:limit].rstrip() + "..."
