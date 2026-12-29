"""boot_disk.py -- the big things are read from the disk one after the other (M4B).

    with boot_disk.turn("embedder"):
        from sentence_transformers import SentenceTransformer

A cold boot, desk-20261229-152246.log: the embedder (transformers), the hand control
(TensorFlow, through mediapipe) and the room camera (torch, through ultralytics) were
imported at the same time, each on a thread of its own, from one hard disk. The embedder
took 374 s, /health missed 18 probes, and both stall dumps show an event loop that was alive
and threads that were inside an import. Such a thread holds Python's lock whenever a library
sets itself up, and it holds it longer while the disk is busy for somebody else.

Measured on this machine with the same libraries, three pairs of runs: at the same time all
of them are there after 47 to 55 s, in turns after 31 to 33 s, and the embedder after 21 s
instead of 45 to 54. The missed probes did not come back in either order (the longest gap was
0.23 s; the files were out of the cache, the rest of a boot was missing), so that this ends
them too is likely and not shown.

M4B.1: Whisper takes a turn as well, for its 574 MB model and its first run. In the first
boot after the above (desk-20261229-182203.log) it started in the second in which the hand
control began to read, and had not answered after 90 s. Turns go to who asked first: Whisper
asks when the embedder is done, so a camera that already waits is not kept waiting by it.
"""
from __future__ import annotations

import contextlib
import threading
import time
from typing import Callable, Iterator, Optional

from modules.jlog import get_logger

_log = get_logger("BOOT")

#: One that hangs must not keep the others from ever being read. They share the disk again then.
WAIT_S = 180.0
_change = threading.Condition()
_line: "list[int]" = []         # the threads that want to read, as they came; the first one does


@contextlib.contextmanager
def turn(what: str, wait_s: Optional[float] = None, wanted: Callable[[], bool] = lambda: True) -> Iterator[bool]:
    """Read `what` when nobody else in here reads. Blocking: for a thread, never for the event
    loop. True if it has the disk to itself. Take it before the import, not inside one.
    `wait_s` instead of WAIT_S; it also stops waiting, soon, when `wanted()` is no longer true."""
    begun, me = time.monotonic(), threading.get_ident()
    until = begun + (WAIT_S if wait_s is None else wait_s)
    with _change:
        _line.append(me)                            # twice, when it reads one thing within another
        while _line[0] != me and (left := until - time.monotonic()) > 0 and wanted():
            _change.wait(min(left, 0.2))
        alone = _line[0] == me
        if not alone:
            _line.remove(me)
    waited, begun = time.monotonic() - begun, time.monotonic()
    try:
        yield alone
    finally:
        if alone:
            with _change:
                _line.remove(me)
                _change.notify_all()
        took = time.monotonic() - begun
        if waited + took >= 1.0:                    # after the first time it is there at once
            _log.info("library read", what=what, waited_s=round(waited, 1), took_s=round(took, 1), alone=alone)
