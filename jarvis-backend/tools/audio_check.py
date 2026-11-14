"""audio_check.py -- does JARVIS actually make sound on THIS machine's speakers?

    venv\\Scripts\\python.exe tools\\audio_check.py            speech + every SFX
    venv\\Scripts\\python.exe tools\\audio_check.py --no-sfx    speech only

No mocks. It calls the real `speaker.speak_text` / `speaker.speak_stream` and
the real `sfx_manager.play_sfx`, and while each one plays it reads the Windows
peak meter of the DEFAULT OUTPUT DEVICE (IAudioMeterInformation). A peak above
zero means samples reached that device's mix; it is the same number the volume
mixer's green bar shows. It also reports master volume and mute, because a
perfect pipeline into a muted device is still silence.

It cannot hear the room: an amplifier that is switched off reads as a pass.

2026-11-15: written after the first live desk run was silent end to end
(edge-tts 7.2.8 answered HTTP 403 on every request) and nothing said so.
Exit code 0 only if every check produced sound and no cloud-voice fallback
was needed.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import ctypes
import io
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import comtypes  # noqa: E402
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, HRESULT, IUnknown  # noqa: E402
from ctypes import POINTER, c_float, c_int, c_uint, c_void_p  # noqa: E402
from ctypes.wintypes import BOOL, DWORD  # noqa: E402

AUDIBLE_PEAK = 0.01          # 1% of full scale; silence reads 0.0000


class IAudioMeterInformation(IUnknown):
    _iid_ = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")
    _methods_ = [COMMETHOD([], HRESULT, "GetPeakValue", (["out"], POINTER(c_float), "peak"))]


class IAudioEndpointVolume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p, "p")),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p, "p")),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "n")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], c_float, "db"), (["in"], c_void_p, "ctx")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "v"), (["in"], c_void_p, "ctx")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "db")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "v")),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], c_uint, "ch"), (["in"], c_float, "db"), (["in"], c_void_p, "ctx")),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], c_uint, "ch"), (["in"], c_float, "v"), (["in"], c_void_p, "ctx")),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], c_uint, "ch"), (["out"], POINTER(c_float), "db")),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], c_uint, "ch"), (["out"], POINTER(c_float), "v")),
        COMMETHOD([], HRESULT, "SetMute", (["in"], BOOL, "mute"), (["in"], c_void_p, "ctx")),
        COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(BOOL), "mute")),
    ]


class IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], DWORD, "ctx"),
                  (["in"], c_void_p, "params"), (["out"], POINTER(c_void_p), "iface")),
    ]


class IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int, "flow"), (["in"], DWORD, "mask"),
                  (["out"], POINTER(c_void_p), "devices")),
        COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int, "flow"), (["in"], c_int, "role"),
                  (["out"], POINTER(POINTER(IMMDevice)), "endpoint")),
    ]


def _activate(device, iface):
    raw = device.Activate(ctypes.byref(iface._iid_), CLSCTX_ALL, None)
    return ctypes.cast(raw, POINTER(iface))


class OutputMeter:
    """Peak meter + volume of the default render endpoint (eRender=0, eMultimedia=1)."""

    def __init__(self) -> None:
        comtypes.CoInitialize()
        enum = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"),
                                         IMMDeviceEnumerator, CLSCTX_ALL)
        self._dev = enum.GetDefaultAudioEndpoint(0, 1)
        self._meter = _activate(self._dev, IAudioMeterInformation)
        self._vol = _activate(self._dev, IAudioEndpointVolume)

    def peak(self) -> float:
        return float(self._meter.GetPeakValue())

    def volume(self) -> float:
        return float(self._vol.GetMasterVolumeLevelScalar())

    def muted(self) -> bool:
        return bool(self._vol.GetMute())


def device_name() -> str:
    try:
        import sounddevice as sd
        return str(sd.query_devices(kind="output")["name"])
    except Exception as e:  # noqa: BLE001
        return f"(unknown: {type(e).__name__})"


def measure(action, settle_s: float = 0.35) -> dict:
    """Run `action()` while sampling the output peak every 20 ms."""
    peaks: list[float] = []
    stop = threading.Event()
    ready = threading.Event()

    def sampler() -> None:
        m = OutputMeter()
        ready.set()
        while not stop.is_set():
            peaks.append(m.peak())
            time.sleep(0.02)

    t = threading.Thread(target=sampler, daemon=True)
    t.start()
    ready.wait(5)
    log = io.StringIO()
    t0 = time.perf_counter()
    err = None
    try:
        with contextlib.redirect_stdout(log):
            action()
            time.sleep(settle_s)
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    dur = time.perf_counter() - t0
    stop.set()
    t.join(2)
    loud = [p for p in peaks if p >= AUDIBLE_PEAK]
    return {"seconds": round(dur, 2), "peak": round(max(peaks) if peaks else 0.0, 4),
            "audible_ms": len(loud) * 20, "error": err, "log": log.getvalue()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-sfx", action="store_true")
    ap.add_argument("--text", default="Systems online, Sir.")
    a = ap.parse_args()

    m = OutputMeter()
    vol, muted = m.volume(), m.muted()
    print(f"output device : {device_name()}")
    print(f"master volume : {vol * 100:.0f}%   muted: {muted}")
    if muted or vol < 0.02:
        print("FAIL: the default output device is muted or at zero. Nothing below can be heard.")
        return 2
    idle = measure(lambda: time.sleep(0.6), settle_s=0)
    print(f"idle peak     : {idle['peak']:.4f}  (something else is playing if this is not ~0)")

    import speaker
    import edge_tts
    from importlib.metadata import version
    print(f"edge-tts      : {version('edge-tts')}   voice: {speaker.VOICE}   "
          f"baseline (pitch, rate): {speaker._emotion_baseline()}")
    del edge_tts

    async def _stream():
        async def gen():
            for s in ("Streaming check.", "Second sentence, Sir."):
                yield s
        await speaker.speak_stream(gen())

    checks = [
        ("speak_text", lambda: asyncio.run(speaker.speak_text(a.text))),
        ("speak_stream", lambda: asyncio.run(_stream())),
    ]
    if not a.no_sfx:
        from modules import sfx_manager
        sfx_manager.init_sfx()
        for name in sorted(sfx_manager._sounds):
            snd = sfx_manager._sounds[name]
            checks.append((f"sfx:{name}",
                           lambda n=name, s=snd: (sfx_manager.play_sfx(n), time.sleep(s.get_length()))))

    ok = True
    for label, action in checks:
        r = measure(action)
        fallback = "CLOUD VOICE UNAVAILABLE" in r["log"]
        skipped = "skipped (unsynthesisable)" in r["log"]
        good = r["error"] is None and r["peak"] >= AUDIBLE_PEAK and not skipped
        verdict = "PASS" if good and not fallback else ("PASS (OFFLINE VOICE)" if good else "FAIL")
        ok = ok and good and not fallback
        print(f"{label:16s} {verdict:20s} peak {r['peak']:.4f}  audible {r['audible_ms']:5d} ms  "
              f"took {r['seconds']:.2f} s" + (f"  error: {r['error']}" if r["error"] else ""))
        for line in r["log"].splitlines():
            if "WARNING" in line or "UNAVAILABLE" in line or "Failed" in line:
                print("    " + line[:200])
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
