import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_quiet_mic_onset.py - a digitally silent mic hears his quiet commands.

WHY THIS EXISTS
---------------
WP-4.8 run 000541. Kaustav's Realtek rear-panel input reads a hub noise floor
of 0.0000 between words, so the capture's onset threshold was its clamp alone:
ENERGY_FLOOR 150/32768 = 0.0046. His quieter commands peaked at 0.0035-0.0043,
never crossed it, and timed out.

  * When the floor is under DIGITAL_SILENCE_FLOOR (1e-4), the clamp drops to
    QUIET_MIC_ONSET (0.0025).
  * A mic with a measurable floor keeps the old threshold.
  * An explicit JARVIS_STT_ENERGY_FLOOR keeps the old clamp.
  * Silence-window noise (0.0002) is still rejected.

No microphone, no network. Settings are kept off the desk's .env.
"""
import ast
import os
import queue
import sys
import traceback
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None      # never parse the desk's .env
_config.get_settings.cache_clear()

import recorder  # noqa: E402

_checks = 0
_fails: list[str] = []
FS = 320                                 # 20 ms at 16 kHz
ENERGY = recorder.ENERGY_FLOOR / 32768.0 if "JARVIS_STT_ENERGY_FLOOR" not in os.environ else 150 / 32768.0


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")
    else:
        print(f"PASS  {label}")


def seg(rms, seconds):
    return [np.full(FS, int(round(rms * 32768)), dtype=np.int16)
            for _ in range(int(round(seconds / 0.02)))]


class FakeHub:
    def __init__(self, frames, floor):
        self.frames, self.floor = frames, floor

    def noise_floor(self):
        return self.floor

    def tap(self, name):
        q = queue.Queue()
        for f in self.frames:
            q.put(f)
        return q

    def untap(self, name):
        pass

    def recent(self, seconds):
        return np.zeros(0, dtype=np.int16)


def capture(frames, floor, quiet, timeout_s=3.0):
    import inspect
    diag: dict = {}
    takes = "quiet_onset" in inspect.signature(recorder.capture_utterance).parameters
    kw = {"quiet_onset": quiet} if quiet is not None and takes else {}
    audio, reason = recorder.capture_utterance(
        FakeHub(frames, floor), pause_s=1.0, phrase_limit_s=30.0, start_timeout_s=timeout_s,
        provisional_s=0.7, energy_floor=ENERGY, idle_timeout_s=0.05, diag=diag, **kw)
    return audio, reason, diag


def _quiet():
    return getattr(recorder, "QUIET_MIC_ONSET", 0.0025)


# ── the digitally silent mic ────────────────────────────────────────────────
def test_quiet_speech_is_captured_on_a_silent_mic():
    for peak in (0.0035, 0.0043):
        audio, reason, diag = capture(seg(0.0002, 1.0) + seg(peak, 0.6) + seg(0.0, 1.5),
                                      0.0, _quiet())
        check(audio is not None and reason == "ok",
              f"speech at {peak} on a 0.0 floor is captured ({reason}, "
              f"onset_thr={diag.get('onset_thr')})")


def test_silence_window_noise_is_still_rejected():
    audio, reason, diag = capture(seg(0.0002, 1.0), 0.0, _quiet(), timeout_s=0.8)
    check(audio is None and reason == "timeout",
          f"0.0002 noise does not open a capture ({reason}, onset_thr={diag.get('onset_thr')})")


def test_the_threshold_is_the_quiet_clamp():
    audio, reason, diag = capture(seg(0.0002, 0.4), 0.0, _quiet(), timeout_s=0.3)
    check(abs(diag.get("onset_thr", 0) - 0.0025) < 1e-9,
          f"a 0.0 floor opens at 0.0025, not 0.0046 ({diag.get('onset_thr')})")


# ── everything else keeps the old rule ──────────────────────────────────────
def test_a_mic_with_a_floor_keeps_the_old_threshold():
    if not hasattr(recorder, "onset_clamp"):
        check(False, "recorder has no quiet-mic clamp (onset_clamp)")
        return
    for floor in (0.0005, 0.002):
        old = recorder.onset_threshold(floor, ENERGY)
        new = recorder.onset_threshold(floor, ENERGY, _quiet())
        check(abs(old - new) < 1e-12, f"floor {floor}: threshold unchanged ({old:.5f}, {new:.5f})")
    check(abs(recorder.onset_threshold(0.0, ENERGY) - ENERGY) < 1e-12,
          "without quiet_onset a silent mic keeps the 0.0046 clamp")


def test_an_explicit_env_floor_wins():
    saved = os.environ.get("JARVIS_STT_ENERGY_FLOOR")
    os.environ["JARVIS_STT_ENERGY_FLOOR"] = "150"
    try:
        q = recorder.quiet_onset_for_listen()
        audio, reason, diag = capture(seg(0.0035, 0.6) + seg(0.0, 1.5), 0.0, q, timeout_s=1.5)
    finally:
        if saved is None:
            os.environ.pop("JARVIS_STT_ENERGY_FLOOR", None)
        else:
            os.environ["JARVIS_STT_ENERGY_FLOOR"] = saved
    check(q is None, f"an explicit JARVIS_STT_ENERGY_FLOOR turns the quiet clamp off ({q})")
    check(audio is None and reason == "timeout",
          f"and 0.0035 stays under its 0.0046 clamp ({reason})")
    os.environ.pop("JARVIS_STT_ENERGY_FLOOR", None)
    try:
        check(recorder.quiet_onset_for_listen() == 0.0025, "unset, the listener uses 0.0025")
    finally:
        if saved is not None:
            os.environ["JARVIS_STT_ENERGY_FLOOR"] = saved


def test_the_hub_listener_passes_the_quiet_clamp():
    tree = ast.parse((HERE / "recorder.py").read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_listen_hub":
            for call in ast.walk(node):
                if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "capture_utterance":
                    found += [getattr(getattr(kw.value, "func", None), "id", None)
                              for kw in call.keywords if kw.arg == "quiet_onset"]
    check(found == ["quiet_onset_for_listen"],
          f"_listen_hub passes quiet_onset=quiet_onset_for_listen() ({found})")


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
