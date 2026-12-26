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
