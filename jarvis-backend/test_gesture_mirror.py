import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_gesture_mirror.py - one mirror setting, per camera, env first.

WHY THIS EXISTS
---------------
WP-4.8 step 7, live 2026-12-22: "moving my hand left moves the pointer right".
models/gesture_calibration.json held ONE global `"mirror": false` -- most likely
saved for an IP-Webcam phone stream, which can arrive pre-mirrored -- and the
session ran on local webcam 0 (desk-20261222-221437.log:189), which needs the
flip. gesture_daemon read `load().get("mirror", <env>)`: the FILE before
JARVIS_CAM_MIRROR, the reverse of the order gesture_calibration documents, so
setting the env var could not fix it either.

Now gesture_calibration.resolve_mirror(source) is the one resolver:
JARVIS_CAM_MIRROR > mirror_by_source[this camera] > default ON. The legacy
global flag is honoured for network streams only.

No camera, no mediapipe: synthetic landmarks through the real GestureEngine.
"""
import json
import os
import re
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import gesture_calibration as gc  # noqa: E402
from modules.gesture_engine import GestureConfig, GestureEngine  # noqa: E402
from test_gesture_engine import make_hand  # noqa: E402

_checks = 0
_fails: list[str] = []

TODAYS_FILE = {"mirror": False, "palm_sign": -1, "sensitivity": 3.0}   # the live file
PHONE = "http://user:secret@192.0.2.7:8080/video?x=1"                  # TEST-NET address


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


def _resolve(*a, **k):
    fn = getattr(gc, "resolve_mirror", None)
    if fn is None:
        raise AttributeError("gesture_calibration.resolve_mirror does not exist")
    return fn(*a, **k)


def _flip(lm):
    """What cv2.flip(frame, 1) does to normalised landmark coordinates."""
    return [(1.0 - p[0], p[1], p[2]) for p in lm]


# ── precedence ──────────────────────────────────────────────────────────────
def test_env_beats_the_file():
    cal = {"mirror": False, "mirror_by_source": {"local:0": False}}
    on, src = _resolve(0, cal=cal, env="1")
    check(on is True and "JARVIS_CAM_MIRROR" in src, f"env=1 beats the file ({on}, {src})")
    off, src = _resolve(0, cal={"mirror_by_source": {"local:0": True}}, env="0")
    check(off is False and "JARVIS_CAM_MIRROR" in src, f"env=0 beats the file ({off}, {src})")


def test_a_camera_entry_beats_the_default():
    v, src = _resolve(0, cal={"mirror_by_source": {"local:0": False}}, env="")
    check(v is False and "local:0" in src, f"this camera's saved value wins ({v}, {src})")
    v, src = _resolve(1, cal={"mirror_by_source": {"local:0": False}}, env="")
    check(v is True and "default" in src, f"another camera keeps the default ({v}, {src})")


def test_todays_file_no_longer_unmirrors_webcam_0():
    v, src = _resolve(0, cal=dict(TODAYS_FILE), env="")
    check(v is True and "default" in src,
          f"the phone-era global 'mirror': false no longer applies to webcam 0 ({v}, {src})")
    v, src = _resolve(PHONE, cal=dict(TODAYS_FILE), env="")
    check(v is False and "legacy" in src,
          f"it still applies to a network stream, where it was set ({v}, {src})")


def test_camera_keys_are_stable_and_carry_no_secrets():
    check(gc.source_key(0) == "local:0" and gc.source_key("0") == "local:0",
          "an index and its string are one camera")
    k = gc.source_key(PHONE)
    check(k == "net:192.0.2.7:8080", f"a stream is keyed by host:port ({k})")
    check("secret" not in k and "user" not in k and "video" not in k,
          "no credentials, path or query in the key")


def test_saving_writes_this_camera_and_keeps_the_others():
    cfg = GestureConfig()
    snap = gc.from_config(cfg, mirror=True, source=0,
                          existing={"mirror": False,
                                    "mirror_by_source": {"net:192.0.2.7:8080": False}})
    check(snap.get("mirror_by_source") == {"net:192.0.2.7:8080": False, "local:0": True},
          f"the save merges per camera ({snap.get('mirror_by_source')})")
    check(snap.get("mirror") is False, "the network streams' legacy flag survives a save")
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "cal.json")
        check(gc.save(snap, p), "the per-camera map saves")
        got = gc.load(p)
        check(got.get("mirror_by_source", {}).get("local:0") is True, "and round-trips")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"mirror_by_source": "not-a-map", "sensitivity": 1.2}, fh)
        got = gc.load(p)
        check("mirror_by_source" not in got and got.get("sensitivity") == 1.2,
              "a malformed map is skipped, not fatal")


def test_daemon_and_spike_use_the_one_resolver():
    for name in ("gesture_daemon.py", "gesture_spike.py"):
        src = (HERE / name).read_text(encoding="utf-8", errors="replace")
        check("gesture_calibration.resolve_mirror(" in src, f"{name} calls resolve_mirror")
        check(not re.search(r'load\(\)\.get\(\s*"mirror"', src),
              f"{name} no longer reads the file's mirror before the env var")
    daemon = (HERE / "gesture_daemon.py").read_text(encoding="utf-8", errors="replace")
    check("[GESTURE] mirror=" in daemon, "the daemon logs the value and where it came from")


# ── what he sees ────────────────────────────────────────────────────────────
def test_moving_the_hand_left_moves_the_pointer_left():
    """His hand moves to HIS left. A raw (unmirrored) webcam sees it move to the
    image's RIGHT: raw x increases. With today's file on webcam 0, the daemon's
    flip decision must turn that into a pointer moving left."""
    mirror, _src = _resolve(0, cal=dict(TODAYS_FILE), env="")
    eng = GestureEngine(GestureConfig(sensitivity=1.5))
    xs = []
    t = 0.0
    for i in range(12):
        raw = make_hand(shift=(0.005 * i, 0.0))      # moving to his left
        lm = _flip(raw) if mirror else raw
        eng.process(lm, t, "Left" if mirror else "Right")
        if eng.hand_xy is not None:
            xs.append(eng.hand_xy[0])
        t += 1 / 30
    check(len(xs) >= 10 and xs[-1] < xs[0] - 0.05,
          f"pointer x falls as the hand moves left ({xs[0]:.3f} -> {xs[-1]:.3f})")


def test_palm_facing_survives_the_mirror():
    """A frame flip mirrors the cross product AND MediaPipe's left/right label,
    so palm_sign (-1 in the live file) needs no change when the mirror does."""
    eng = GestureEngine(GestureConfig(palm_sign=-1))
    for facing in (True, False):
        lm = make_hand(facing=facing)
        raw_view = eng._palm_facing(lm, "Right")
        mirrored_view = eng._palm_facing(_flip(lm), "Left")
        check(raw_view == mirrored_view,
              f"facing={facing}: same verdict raw/Right and mirrored/Left "
              f"({raw_view} vs {mirrored_view})")


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _checks += 1                     # a raising test is one failed check
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
