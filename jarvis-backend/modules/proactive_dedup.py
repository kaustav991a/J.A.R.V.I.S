"""proactive_dedup.py -- what he has been told today, so that nobody tells him twice (M3B).

The desk and the gateway in the cloud both speak unprompted, and neither knew what the other
had said. Each keeps a `Ledger`; over the bridge they exchange its keys and nothing else.

A key is a word out of four, a date in UTC and, when there are several a day, a hash:

    briefing:2026-12-29      reminder:2026-12-29:0f3a9c51d2b7e684

There is no title, name, place or time of day in it, and `merge()` refuses anything that does
not look like one. Standard library only: the gateway imports this file as well.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

FRAME = "proactive"
CATEGORIES = ("briefing", "nudge", "commute", "reminder")
_KEY = re.compile(r"(?:%s):(\d{4}-\d{2}-\d{2})(?::[0-9a-f]{16})?" % "|".join(CATEGORIES))
KEPT_DAYS = 2
KEPT_KEYS = 200


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def key(category: str, ref: Any = "", *, at: Optional[float] = None) -> str:
    """`ref` tells several of one day apart (an event id, a place id); only its hash is kept.
    `at` is the moment it is about, in seconds since 1970; now, when it is left out."""
    if category not in CATEGORIES:
        raise ValueError("not a proactive category")
    when = _utc_now() if at is None else datetime.datetime.fromtimestamp(at, datetime.timezone.utc)
    tail = f":{hashlib.sha256(str(ref).encode('utf-8')).hexdigest()[:16]}" if ref else ""
    return f"{category}:{when.date().isoformat()}{tail}"


def day_key(category: str, ref: Any = "", *, now: Optional[datetime.datetime] = None) -> str:
    """The key of something he is told once a day. `now` is the time where he is. The key is
    that of his noon: midnight in UTC can be his breakfast, and then a line at 9:00 and one at
    7:30 the next morning would share a date, and the second would be taken for a repeat."""
    here = now if now is not None else datetime.datetime.now().astimezone()
    return key(category, ref, at=here.replace(hour=12, minute=0, second=0, microsecond=0).timestamp())


class Ledger:
    """Safe from any thread. A file that cannot be read or written costs a repeat, not a line."""

    def __init__(self, path: "Optional[str | os.PathLike]" = None,
                 now: Callable[[], datetime.datetime] = _utc_now) -> None:
        self._path, self._now = Path(path) if path else None, now
        self._lock = threading.Lock()
        self._keys: "dict[str, None]" = {}           # in the order they came
        self.on_change: Optional[Callable[[], Any]] = None
        if self._path is not None:
            try:
                self.restore(json.loads(self._path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass

    def seen(self, k: str) -> bool:
        with self._lock:
            return k in self._keys

    def mark(self, k: str) -> bool:
        """It has been delivered. -> was that news?"""
        return bool(self.merge([k]))

    def merge(self, keys: Any) -> "list[str]":
        """Take over what the other side has said. -> the keys that were new. Anything that is
        not a key of the last days is dropped unread."""
        today, days = self._now().date(), datetime.timedelta(days=KEPT_DAYS)
        oldest, newest = (today - days).isoformat(), (today + days).isoformat()
        new = []
        with self._lock:
            for k in keys if isinstance(keys, (list, tuple)) else ():
                m = _KEY.fullmatch(k) if isinstance(k, str) and len(k) < 64 else None
                if m and oldest <= m.group(1) <= newest and k not in self._keys:
                    self._keys[k] = None
                    new.append(k)
            if new:
                live = [k for k in self._keys if k.split(":")[1] >= oldest][-KEPT_KEYS:]
                self._keys = dict.fromkeys(live)
                self._save()
        if new and self.on_change is not None:
            try:
                self.on_change()
            except Exception:                        # noqa: BLE001 -- a link that is down
                pass
        return new

    def keys(self) -> "list[str]":
        with self._lock:
            return list(self._keys)

    def state(self) -> dict:
        return {"keys": self.keys()}

    def restore(self, state: Any) -> int:
        return len(self.merge(state.get("keys") if isinstance(state, dict) else None))

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"keys": list(self._keys)}), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            pass
