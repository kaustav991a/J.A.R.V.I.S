"""jlog.py — one logging signature. Keeps the `[TAG] message` stdout format the
live-gate log greps depend on, and adds a JSONL file for latency and soak analysis."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import modules.utf8_stdout  # noqa: F401  — a log character must not abort an operation

_lock = threading.Lock()
_file = None
_day = ""


def _sink():
    global _file, _day
    from modules.config import get_settings
    cfg = get_settings()
    if not cfg.jarvis_log_jsonl:
        return None
    day = time.strftime("%Y%m%d")
    if _file is None or day != _day:
        Path(cfg.jarvis_log_dir).mkdir(parents=True, exist_ok=True)
        if _file is not None:
            _file.close()
        _file = open(Path(cfg.jarvis_log_dir) / f"jarvis-{day}.jsonl", "a", encoding="utf-8")
        _day = day
    return _file


class Logger:
    __slots__ = ("tag",)

    def __init__(self, tag: str) -> None:
        self.tag = tag.upper()

    def _emit(self, level: str, msg: str, kv: dict[str, Any]) -> None:
        tail = (" " + " ".join(f"{k}={v}" for k, v in kv.items())) if kv else ""
        mark = "" if level == "info" else f" {level.upper()}:"
        print(f"[{self.tag}]{mark} {msg}{tail}", flush=True)
        try:
            with _lock:
                sink = _sink()
                if sink is not None:
                    sink.write(json.dumps({"t": round(time.time(), 3), "lvl": level, "tag": self.tag,
                                           "msg": msg, **kv}, default=str) + "\n")
                    sink.flush()
        except Exception:                                  # noqa: BLE001 — logging never raises
            pass

    def info(self, msg: str, **kv: Any) -> None: self._emit("info", msg, kv)
    def warn(self, msg: str, **kv: Any) -> None: self._emit("warn", msg, kv)
    def error(self, msg: str, **kv: Any) -> None: self._emit("error", msg, kv)


def get_logger(tag: str) -> Logger:
    return Logger(tag)