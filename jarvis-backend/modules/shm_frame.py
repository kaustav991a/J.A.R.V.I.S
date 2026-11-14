"""
shm_frame.py — cross-process camera frame transport (blueprint §2.7, WP-3.1).

The perception process (P2) owns the camera and writes each frame into a named
shared-memory segment; the main process (P1) reads it through `frame_bus`.

Layout: 32-byte header ``struct "<QdIIII"`` = ``seq, mono_ts, w, h, c, nbytes``
followed by raw BGR ``uint8`` pixels (capacity 1280x720x3 by default).

Seqlock: the writer makes ``seq`` odd, writes the pixels and the rest of the
header, then makes ``seq`` even. A reader accepts a copy only when ``seq`` is
even, non-zero and identical before and after its copy; otherwise it retries
(bounded) and finally returns None rather than a torn frame.

``seq`` advances by 2 per frame, so the public frame number is ``seq // 2``
(1, 2, 3 ...); `after_seq` and the returned seq use that frame number, matching
`frame_bus.latest()`.

numpy is imported lazily inside the functions that need it, so importing this
module is cheap. The timestamp is `time.monotonic()`, which is system-wide on
Windows, so ages computed in another process are meaningful.
"""

import math
import struct
import time
from multiprocessing import shared_memory

from modules.jlog import get_logger

log = get_logger("SHMFRAME")

DEFAULT_NAME = "jarvis_frame_v1"
DEFAULT_CAPACITY = 1280 * 720 * 3
HEADER_FMT = "<QdIIII"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 32
_SEQ_FMT = "<Q"
MAX_READ_RETRIES = 3
DEFAULT_MAX_AGE_S = 1.5


def _open(name: str, create: bool = False, size: int = 0):
    """SharedMemory without the POSIX resource tracker (we manage unlink)."""
    try:
        return shared_memory.SharedMemory(name=name, create=create, size=size,
                                          track=False)
    except TypeError:  # Python < 3.13
        return shared_memory.SharedMemory(name=name, create=create, size=size)


def _downscale(arr, capacity: int):
    """Stride-subsample until the pixel payload fits `capacity` (no cv2)."""
    if arr.nbytes <= capacity:
        return arr
    k = max(2, math.ceil(math.sqrt(arr.nbytes / float(capacity))))
    while True:
        out = arr[::k, ::k]
        if out.nbytes <= capacity:
            return out
        k += 1


class SharedFrameWriter:
    """Creates (and on close unlinks) the segment. Single writer only."""

    def __init__(self, name: str = DEFAULT_NAME, capacity: int = DEFAULT_CAPACITY):
        self.name = name
        self.capacity = int(capacity)
        self._seq = 0
        self._closed = False
        self._shm = self._create_reclaiming()

    def _create_reclaiming(self):
        size = HEADER_SIZE + self.capacity
        try:
            shm = _open(self.name, create=True, size=size)
        except FileExistsError:
            # Stale segment from a crashed run: attach, unlink, create afresh.
            try:
                old = _open(self.name)
                try:
                    old.close()
                    old.unlink()  # no-op on Windows (freed when handles close)
                except Exception:
                    pass
            except Exception:
                pass
            try:
                shm = _open(self.name, create=True, size=size)
            except FileExistsError:
                # Windows: a live reader still holds the old segment open, so
                # the name cannot be recreated. Adopt it if it is big enough.
                shm = _open(self.name)
                if shm.size < size:
                    shm.close()
                    raise
                # A reader that outlived the previous writer is still attached
                # and its consumers hold an `after_seq` from that run. Zeroing
                # the header would restart frame numbers at 1 and every frame
                # would look "not newer" until the count caught up — so the
                # sequence CONTINUES from where the dead writer left it (rounded
                # up to even: a writer killed mid-frame leaves it odd).
                prev = struct.unpack_from(_SEQ_FMT, shm.buf, 0)[0]
                self._seq = prev + (prev & 1)
                struct.pack_into(_SEQ_FMT, shm.buf, 0, self._seq)
                log.info("adopted existing segment", name=self.name, seq=self._seq // 2)
                return shm
        shm.buf[:HEADER_SIZE] = struct.pack(HEADER_FMT, 0, 0.0, 0, 0, 0, 0)
        return shm

    def write(self, frame, now: float | None = None) -> int:
        """Publish one frame; returns the frame number (0 if not written)."""
        if self._closed or frame is None:
            return 0
        import numpy as np
        arr = np.asarray(frame)
        if arr.dtype != np.uint8:
            arr = arr.astype(np.uint8)
        if arr.ndim == 2:
            arr = arr[:, :, None]
        if arr.ndim != 3:
            return 0
        arr = np.ascontiguousarray(_downscale(arr, self.capacity))
        h, w, c = arr.shape
        n = int(arr.nbytes)
        ts = time.monotonic() if now is None else now
        buf = self._shm.buf
        odd = self._seq + 1
        struct.pack_into(HEADER_FMT, buf, 0, odd, ts, w, h, c, n)
        buf[HEADER_SIZE:HEADER_SIZE + n] = memoryview(arr).cast("B")
        self._seq = odd + 1
        struct.pack_into(_SEQ_FMT, buf, 0, self._seq)
        return self._seq // 2

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        shm, self._shm = self._shm, None
        try:
            shm.close()
        except Exception:
            pass
        try:
            shm.unlink()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class SharedFrameReader:
    """Attaches lazily and fails soft: absent writer means None/False, never raises."""

    def __init__(self, name: str = DEFAULT_NAME):
        self.name = name
        self._shm = None

    def _attach(self) -> bool:
        if self._shm is not None:
            return True
        try:
            self._shm = _open(self.name)
            return True
        except Exception:
            self._shm = None
            return False

    def _header(self):
        return struct.unpack_from(HEADER_FMT, self._shm.buf, 0)

    def _read_raw(self):
        """Consistent (frame, seq, ts) or None; bounded seqlock retries."""
        import numpy as np
        buf = self._shm.buf
        for _ in range(MAX_READ_RETRIES):
            seq1, ts, w, h, c, n = self._header()
            if seq1 == 0 or seq1 & 1:
                continue
            if n == 0 or n != w * h * c or HEADER_SIZE + n > len(buf):
                continue
            data = bytes(buf[HEADER_SIZE:HEADER_SIZE + n])
            seq2 = struct.unpack_from(_SEQ_FMT, buf, 0)[0]
            if seq2 != seq1:
                continue
            frame = np.frombuffer(data, dtype=np.uint8).reshape(h, w, c)
            return frame, seq1 // 2, ts
        return None

    def latest(self, max_age_s: float | None = DEFAULT_MAX_AGE_S,
               after_seq: int | None = None, now: float | None = None):
        """Newest frame as ``(frame, frame_no)`` or None (cold/stale/not newer/torn)."""
        try:
            if not self._attach():
                return None
            seq, ts = self._header()[0], self._header()[1]
            if seq == 0:
                return None
            t = time.monotonic() if now is None else now
            if max_age_s is not None and (t - ts) > max_age_s:
                return None
            if after_seq is not None and seq // 2 <= after_seq:
                return None
            got = self._read_raw()
            if got is None:
                return None
            frame, frame_no, _ts = got
            if after_seq is not None and frame_no <= after_seq:
                return None
            return frame, frame_no
        except Exception:
            return None

    def age(self, now: float | None = None) -> float | None:
        """Seconds since the last write (header timestamp), None if never written."""
        try:
            if not self._attach():
                return None
            seq, ts = self._header()[0], self._header()[1]
            if seq == 0:
                return None
            t = time.monotonic() if now is None else now
            return t - ts
        except Exception:
            return None

    def active(self, max_age_s: float = DEFAULT_MAX_AGE_S,
               now: float | None = None) -> bool:
        a = self.age(now)
        return a is not None and a <= max_age_s

    def close(self) -> None:
        shm, self._shm = self._shm, None
        if shm is not None:
            try:
                shm.close()
            except Exception:
                pass
