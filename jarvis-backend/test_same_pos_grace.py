import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_same_pos_grace.py - a near miss in the owner's own seat is not a stranger yet.

WP-4.8 run 004205: three face checks failed in 4.5 s while Kaustav sat alone at the
desk, and gesture control was released. The scores were not logged. Kaustav chose
Option A: one face that stays where the owner's face just was is held for at most 10 s
and 5 misses. Anything else is judged as strictly as before, and the unlock still needs
a real match. Real FaceGate.check (fake detector and recogniser), real confirmer, real
daemon method, fake clock. No camera, no .env.
"""
import contextlib
import inspect
import io
import os
import re
import sys
import tempfile
import traceback
import types

os.environ["JARVIS_LOG_DIR"] = tempfile.mkdtemp(prefix="jarvis-grace-")
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot
for _k in [k for k in os.environ if k.startswith(("JARVIS_FACE", "JARVIS_STRANGER"))]:
    del os.environ[_k]
from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

import numpy as np  # noqa: E402

import gesture_daemon as gd  # noqa: E402
from modules import face_gate as fg  # noqa: E402

FLAG = "JARVIS_FACE_SAME_POS_GRACE_S"
SEAT = (200.0, 100.0, 120.0, 150.0)
STEP = 1.5                      # the daemon's face cadence while a hand is engaged
_n, _bad = 0, 0


def check(cond, label):
    global _n, _bad
    _n += 1
    if not cond:
        _bad += 1
        print(f"FAIL  {label}")


class _Det:
    faces = None

    def setInputSize(self, size):
        pass

    def detect(self, frame):
        if isinstance(self.faces, Exception):
            raise self.faces
        return 1, self.faces


class _Rec:
    def alignCrop(self, frame, f):
        return f

    def feature(self, f):
        return np.array([[f[4], (1.0 - f[4] ** 2) ** 0.5]])


class _Frame:
    shape = (480, 640, 3)


class Desk:
    """The daemon's face-check block, one check per step."""

    def __init__(self, locked=False):
        self.gate = fg.FaceGate()
        self.gate.available, self.gate._owner_feats = True, [np.array([1.0, 0.0])]
        self.gate._detector, self.gate._recognizer = _Det(), _Rec()
        with contextlib.redirect_stdout(io.StringIO()):
            self.d = gd.GestureDaemon(emit=lambda e: None)
        self.d._locked = locked
        self.alerts = []
        self.d._stranger_alert = lambda frame, why: self.alerts.append(why)
        self.confirmer = fg.StrangerConfirmer()
        self.grace = fg.SamePosGrace() if hasattr(fg, "SamePosGrace") else None
        self.t, self.log = 100.0, []

    def see(self, *faces, step=STEP):
        """faces = (score, box) each; returns whether a stranger is confirmed."""
        self.t += step
        det = self.gate._detector
        det.faces = [list(box) + [score] for score, box in faces] or None
        return self._judge()

    def fault(self):
        self.t += STEP
        self.gate._detector.faces = RuntimeError("camera glitch")
        return self._judge()

    def _judge(self):
        buf, before = io.StringIO(), self.gate.checks_ok
        with contextlib.redirect_stdout(buf):
            res = self.gate.check(_Frame())
            if self.grace is None:                       # the code before the fix
                gd.gesture_state["stranger"] = self.confirmer.update(
                    res.stranger_present, self.t, uncertain=res.uncertain)
            else:
                self.d._judge_stranger(self.confirmer, self.grace, res, self.t,
                                       self.gate.checks_ok != before, _Frame())
        self.log += buf.getvalue().splitlines()
        return bool(gd.gesture_state["stranger"])


def moved(dx=0.0, dy=0.0, k=1.0):
    x, y, w, h = SEAT
    return (x + dx * w, y + dy * h, w * k, h * k)


def seated(**kw):
    desk = Desk(**kw)
    desk.see((0.6, SEAT))
    return desk


LOW, OWNER = (0.2, SEAT), (0.6, SEAT)


def t_misses_in_the_same_seat_are_held_to_the_cap():
    desk = seated()
    got = [desk.see((0.2, moved(dx=0.02 * i))) for i in range(6)]
    check(got == [False] * 5 + [True], f"five misses held, the sixth confirms at once ({got})")
    desk = seated()
    got = [desk.see(LOW), desk.see(LOW), desk.see(LOW), desk.see(OWNER)] + [desk.see(LOW) for _ in range(6)]
    check(got == [False] * 9 + [True], f"a real match starts the count again ({got})")
    desk = seated()
    got = [desk.see(LOW, step=2.9) for _ in range(5)]
    check(got == [False] * 3 + [True] * 2, f"the 10 s cap ends it first at a slow cadence ({got})")


def t_a_break_confirms_on_that_very_check():
    for name, faces in (
            ("the face moved aside", [(0.2, moved(dx=0.6))]),
            ("the face moved down", [(0.2, moved(dy=0.6))]),
            ("a much nearer face", [(0.2, moved(dx=-0.3, dy=-0.3, k=1.6))]),
            ("a second face", [LOW, (0.1, (500.0, 100.0, 60.0, 75.0))])):
        desk = seated()
        held = [desk.see(LOW) for _ in range(3)]
        now = desk.see(*faces)
        check(held == [False] * 3 and now, f"{name}: confirmed at once ({held}, {now})")
        check(desk.see(LOW), f"{name}: coming back does not restart the grace")


def t_the_grace_is_never_looser_than_that():
    desk = Desk()
    check([desk.see(LOW) for _ in range(3)] == [False, False, True], "no owner seen first: strict")
    desk = seated()
    got = [desk.see((0.2, moved(dx=1.5))) for _ in range(3)]
    check(got == [False, False, True], f"a face elsewhere from the start: strict ({got})")
    desk = Desk()
    desk.see(OWNER, (0.1, (500.0, 100.0, 60.0, 75.0)))
    desk.see(OWNER, (0.1, (500.0, 100.0, 60.0, 75.0)))
    check([desk.see(LOW) for _ in range(1)] == [True], "an owner with company never arms it")
    desk = seated()
    desk.see()
    check([desk.see(LOW) for _ in range(3)] == [False, False, True], "an empty seat ends it: strict")
    desk = seated()
    desk.see(LOW)
    desk.fault()
    got = [desk.see(LOW) for _ in range(1)]
    check(got == [True], f"a failed check ends it ({got})")
    creep = seated()
    got = [creep.see((0.2, moved(dx=0.15 * i))) for i in range(1, 5)]
    check(got[-1], f"the seat does not follow a face that creeps away ({got})")


def t_zero_is_the_strict_mode():
    for value, want in (("0", 3), ("-1", 3), ("", 6), ("ten", 6), ("4", 3)):
        os.environ[FLAG] = value
        desk = seated()
        got = [desk.see(LOW) for _ in range(6)]
        first = got.index(True) + 1 if True in got else None
        check(first == want, f"{FLAG}={value!r}: confirmed on miss {want} ({first})")
    os.environ.pop(FLAG)


def t_the_lock_still_needs_a_real_match():
    desk = seated(locked=True)
    got = [desk.see(LOW, step=0.5) for _ in range(3)]
    check(got == [False, False, True] and len(desk.alerts) == 1, f"locked: strict, and alerted ({got})")
    desk = seated()
    before = desk.d._last_owner_t
    desk.see(LOW)
    check(desk.d._last_owner_t == before and not desk.gate.last.owner_present,
          "a held miss is not an owner sighting")
    src = inspect.getsource(gd.GestureDaemon)
    sets = re.findall(r"(.*)\n\s+self\._last_owner_t = now", src)
    check(len(sets) == 1 and sets[0].strip() == "if res.owner_present:",
          f"only a match counts as a sighting ({sets})")
    check(re.search(r"if self\._locked:\s+if owner_ok:\s+self\._unlock\(\)", src) is not None,
          "and the unlock reads that sighting")


def t_every_check_logs_its_scores():
    desk = seated()
    desk.see((0.312, SEAT))
    desk.see(LOW, (0.05, (500.0, 100.0, 60.0, 75.0)))
    lines = [ln for ln in desk.log if ln.startswith("[FACE-GATE] score=")]
    check(len(lines) == 3, f"one score line per check ({len(lines)})")
    check(any("score=0.312 need=0.363 faces=1 miss" in ln for ln in lines), f"a miss names its score ({lines})")
    check(any("score=0.200,0.050" in ln and "faces=2" in ln for ln in lines), "every face is scored")
    check(any("score=0.600" in ln and ln.endswith("owner") for ln in lines), "a match is logged too")
    desk.see()
    check(len([ln for ln in desk.log if ln.startswith("[FACE-GATE] score=")]) == 3, "no face, no score line")
    check(any("miss 1/5 held" in ln for ln in desk.log) and any("grace over: second face" in ln for ln in desk.log),
          "the grace says when it holds and why it ends")


if __name__ == "__main__":
    for _name, _f in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _f()
        except Exception:  # noqa: BLE001
            check(False, f"{_name} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"\n{_n - _bad}/{_n} passed.")
    sys.exit(1 if _bad else 0)
