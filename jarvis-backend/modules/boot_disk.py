"""boot_disk.py -- the big libraries are read from the disk one after the other (M4B).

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
"""
from __future__ import annotations

import contextlib
import threading
import time
from typing import Iterator

from modules.jlog import get_logger

_log = get_logger("BOOT")

#: One that hangs must not keep the others from ever being read. They share the disk again then.
WAIT_S = 180.0
_turn = threading.RLock()


@contextlib.contextmanager
def turn(what: str) -> Iterator[bool]:
    """Read `what` when nobody else in here reads. Blocking: for a thread, never for the event
    loop. True if it has the disk to itself. Take it before the import, not inside one."""
    begun = time.monotonic()
    alone = _turn.acquire(timeout=WAIT_S)
    waited, begun = time.monotonic() - begun, time.monotonic()
    try:
        yield alone
    finally:
        if alone:
            _turn.release()
        took = time.monotonic() - begun
        if waited + took >= 1.0:                    # after the first time it is there at once
            _log.info("library read", what=what, waited_s=round(waited, 1), took_s=round(took, 1), alone=alone)
