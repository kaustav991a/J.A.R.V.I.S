import modules.utf8_stdout  # noqa: F401  -- must be first
import base64
import os
import re
import sys
import tempfile
import traceback
import types
from io import BytesIO

from PIL import Image

from modules import screen_context as sc
from modules import screen_reader
from modules.config import BACKEND_DIR
from modules.contracts import DemandTier, Ev, VoiceState, VoiceStatePayload, make_event, Source

passed = 0
total = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  PASS {name}")
    else:
        print(f"  FAIL {name} {detail}".rstrip())


def section(title: str, fn) -> None:
    print(f"[{title}]")
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        check(f"{title}: raised {type(exc).__name__}", False, str(exc))
        traceback.print_exc(file=sys.stdout)


class Rig:
    """Fake desktop: foreground window, clock, soft lock, grab counter."""

    def __init__(self, **kw):
        self.t = 100.0
        self.win = (11, "Terminal - build", 501)
        self.locked = False
        self.size = (3200, 1800)
        self.color = (10, 20, 30)
        self.grabs = 0
        self.events = []
        self.d = sc.ScreenContextDaemon(
            self.events.append, foreground=lambda: self.win,
            exe_of=lambda pid: {501: "wt.exe", 502: "vault.exe"}.get(pid, "x.exe"),
            grab=self._grab, soft_lock=lambda: self.locked,
            exclude=kw.get("exclude", ["bitwarden", "Incognito"]), enabled=True,
            clock=lambda: self.t)

    def _grab(self, hwnd):
        self.grabs += 1
        img = Image.new("RGB", self.size, self.color)
        # a gradient stripe so the dHash is not degenerate
        for x in range(0, self.size[0], 50):
            img.paste((x % 255, 200, 100), (x, 0, min(x + 25, self.size[0]), 40))
        return img

    def tick(self, advance=0.0):
        self.t += advance
        self.d._tick()


def t_change_detection():
    r = Rig()
    r.tick()
    r.tick(0.2)
    r.tick(0.2)
    ctx = [e for e in r.events if e.type == Ev.SCREEN_CONTEXT]
    check("one event for an unchanged window", len(ctx) == 1, str(len(ctx)))
    check("payload carries title+exe", ctx[0].payload["title"] == "Terminal - build"
          and ctx[0].payload["exe"] == "wt.exe" and ctx[0].payload["pid"] == 501)
    r.win = (12, "Editor", 502)
    r.tick(0.2)
    r.tick(0.2)
    ctx = [e for e in r.events if e.type == Ev.SCREEN_CONTEXT]
    check("one more event after a change", len(ctx) == 2)
    r.win = (12, "Editor *", 502)           # same hwnd, title changed
    r.tick(0.2)
    check("title change alone is a change",
          len([e for e in r.events if e.type == Ev.SCREEN_CONTEXT]) == 3)
    check("source is SCREEN", all(e.source == Source.SCREEN for e in ctx))


def t_dwell_and_tier():
    r = Rig()
    r.d.set_demand(DemandTier.WATCH)
    r.tick()
    r.tick(1.0)
    check("no capture before 1.5 s dwell", r.grabs == 0 and r.d.get_context().jpeg is None)
    r.tick(0.6)
    check("capture after the dwell", r.grabs == 1 and r.d.get_context().jpeg is not None)
    check("payload reports a frame hash", len(r.d.get_context().payload.frame_hash or "") == 16)

    r2 = Rig()
    r2.d.set_demand(DemandTier.IDLE)
    r2.tick()
    r2.tick(5.0)
    r2.tick(5.0)
    check("no capture below WATCH", r2.grabs == 0 and r2.d.get_context().jpeg is None)

    r.win = (13, "Other", 501)
    r.tick(0.1)
    check("window change drops the stale frame", r.d.get_context().jpeg is None)


def t_exclusion():
    r = Rig()
    r.d.set_demand(DemandTier.WATCH)
    r.tick()
    r.tick(2.0)
    check("frame cached on a normal window", r.d.get_context().jpeg is not None)
    r.win = (21, "My Vault - BitWarden", 502)
    r.tick(0.1)
    r.tick(3.0)
    r.tick(3.0)
    snap = r.d.get_context()
    check("excluded flag set (case-insensitive)", snap.payload.excluded is True)
    check("cached frame dropped", snap.jpeg is None and snap.frame_age_s is None)
    check("no capture while excluded", r.grabs == 1, str(r.grabs))
    check("title redacted in payload", "itwarden" not in snap.payload.title)
    last = [e for e in r.events if e.type == Ev.SCREEN_CONTEXT][-1]
    check("published event is excluded + redacted",
          last.payload["excluded"] is True and "itwarden" not in last.payload["title"])
    r.win = (22, "chrome - INCOGNITO tab", 501)
    r.tick(0.1)
    r.tick(3.0)
    check("second term matches too", r.d.get_context().payload.excluded and r.grabs == 1)


def t_soft_lock():
    r = Rig()
    r.d.set_demand(DemandTier.WATCH)
    r.tick()
    r.tick(2.0)
    check("captured before lock", r.grabs == 1)
    r.locked = True
    r.tick(2.0)
    check("locked: frame dropped, no capture", r.grabs == 1 and r.d.get_context().jpeg is None)
    r.tick(2.0)
    check("still no capture while locked", r.grabs == 1)
    r.locked = False
    r.tick(2.0)
    check("capture resumes after unlock", r.grabs == 2)
    # the real signal
    mod = types.ModuleType("gesture_daemon")
    mod.gesture_state = {"locked": True}
    prev = sys.modules.get("gesture_daemon")
    sys.modules["gesture_daemon"] = mod
    try:
        check("default soft-lock reads gesture_state['locked']", sc._soft_lock_up() is True)
        mod.gesture_state["locked"] = False
        check("default soft-lock false when unlocked", sc._soft_lock_up() is False)
    finally:
        if prev is None:
            sys.modules.pop("gesture_daemon", None)
        else:
            sys.modules["gesture_daemon"] = prev


def t_hash_and_cap():
    r = Rig()
    r.d.set_demand(DemandTier.WATCH)
    r.tick()
    r.tick(2.0)
    first = r.d.get_context().jpeg
    check("one encode so far", r.d.encodes == 1)
    img = Image.open(BytesIO(first))
    check("long side capped at 1600", max(img.size) == 1600, str(img.size))
    check("is JPEG", img.format == "JPEG")
    r.tick(1.5)
    r.tick(1.5)
    check("grabbed again but identical hash -> no re-encode", r.grabs >= 3 and r.d.encodes == 1)
    check("same bytes object kept", r.d.get_context().jpeg is first)
    check("age refreshed by the identical grab", r.d.get_context().frame_age_s < 0.5)
    r.color = (200, 10, 10)
    r.size = (3200, 1800)

    def other(_h):
        r.grabs += 1
        im = Image.new("RGB", (3200, 1800), (0, 0, 0))
        for y in range(0, 1800, 100):
            im.paste((255, 255, 255), (0, y, 1600, y + 50))
        return im
    r.d._grab = other
    r.tick(1.5)
    check("different pixels -> replaced", r.d.encodes == 2 and r.d.get_context().jpeg is not first)
    r.size = (800, 600)
    check("dhash is 64-bit", len(sc.dhash64(Image.new("RGB", (800, 600)))) == 16)


def t_no_disk():
    with tempfile.TemporaryDirectory() as tmp:
        cwd = os.getcwd()
        os.chdir(tmp)
        try:
            r = Rig()
            r.d.set_demand(DemandTier.WATCH)
            r.tick()
            r.tick(2.0)
            r.tick(2.0)
            after = os.listdir(tmp)
        finally:
            os.chdir(cwd)
        check("zero files written to cwd", after == [] and r.grabs >= 1, str(after))
    src = open(os.path.join(BACKEND_DIR, "modules", "screen_context.py"), encoding="utf-8").read()
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    code = "\n".join(ln.split("#")[0] for ln in code.splitlines())
    check("source has no open( call", "open(" not in code)
    saves = re.findall(r"\.save\(([^)]*)\)", code)
    check("only .save() is into a BytesIO", saves and all(s.startswith("buf") for s in saves), str(saves))
    check("no model/network call in source", not re.search(r"llm_router|requests|universal_vision", code))


def t_demand():
    r = Rig()

    class Bus:
        def __init__(self):
            self.h = None

        def subscribe(self, pattern, handler, *, name, **kw):
            self.h = (pattern, handler, name)
            return lambda: None
    bus = Bus()
    r.d.attach(bus)
    check("subscribes to VOICE_STATE", bus.h[0] == Ev.VOICE_STATE)

    def ev(state):
        return make_event(Ev.VOICE_STATE, Source.VOICE, VoiceStatePayload(state=state))
    check("starts at IDLE", r.d._tier == DemandTier.IDLE)
    bus.h[1](ev(VoiceState.LISTENING))
    check("LISTENING raises to WATCH", r.d._tier == DemandTier.WATCH)
    bus.h[1](ev(VoiceState.STANDBY))
    check("STANDBY returns to IDLE", r.d._tier == DemandTier.IDLE)


def t_freshness_and_module_accessor():
    sc.clear_daemon()
    check("current_context() None with no daemon", sc.current_context() is None)
    check("get_daemon() None with no daemon", sc.get_daemon() is None)
    r = Rig()
    check("get_context None before first reading", r.d.get_context() is None)
    r.tick()
    sc.set_daemon(r.d)
    try:
        snap = sc.current_context()
        check("module accessor returns the daemon's snapshot", snap is not None and snap.payload.exe == "wt.exe")
        r.t += 6.0
        check("read age grows", sc.current_context().read_age_s >= 6.0)
    finally:
        sc.clear_daemon(r.d)
    d2 = sc.ScreenContextDaemon(lambda e: None, foreground=lambda: (1, "x", 1),
                                exe_of=lambda p: "x", grab=lambda h: None, enabled=False, exclude=[])
    d2._tick()
    check("disabled setting: no reading", d2.get_context() is None)
    check("parse_excludes lowercases and trims", sc.parse_excludes(" Bank, ,Foo") == ("bank", "foo"))


def _read_with(rig, fresh_frame=True):
    """Run read_active_screen against fakes; return (result, vision_img_b64, shots)."""
    seen = {"b64": None, "shots": 0}
    fake_pg = types.ModuleType("pyautogui")

    def shot():
        seen["shots"] += 1
        return Image.new("RGB", (64, 64), (1, 2, 3))
    fake_pg.screenshot = shot
    import modules.llm_router as lr

    def vision(prompt, b64):
        seen["b64"] = b64
        return "a terminal"
    old = (sys.modules.get("pyautogui"), lr.universal_vision_call,
           screen_reader._open_window_titles, screen_reader.VLM_PROVIDER)
    sys.modules["pyautogui"] = fake_pg
    lr.universal_vision_call = vision
    screen_reader._open_window_titles = lambda limit=14: []
    screen_reader.VLM_PROVIDER = "auto"
    try:
        out = screen_reader.read_active_screen()
    finally:
        if old[0] is None:
            sys.modules.pop("pyautogui", None)
        else:
            sys.modules["pyautogui"] = old[0]
        lr.universal_vision_call, screen_reader._open_window_titles, screen_reader.VLM_PROVIDER = old[1:]
    return out, seen


def t_screen_reader():
    r = Rig()
    r.d.set_demand(DemandTier.WATCH)
    r.tick()
    r.tick(2.0)
    sc.set_daemon(r.d)
    try:
        jpeg = r.d.get_context().jpeg
        out, seen = _read_with(r)
        check("fresh cached frame used (no screenshot)", seen["shots"] == 0
              and seen["b64"] == base64.b64encode(jpeg).decode(), str(seen["shots"]))
        check("reader still returns the description", out.startswith("a terminal"))
        r.t += 2.9
        r.d._read_at = r.t
        out, seen = _read_with(r)
        check("frame at 2.9 s still used", seen["shots"] == 0)
        r.t += 0.3
        r.d._read_at = r.t
        out, seen = _read_with(r)
        check("frame older than 3 s -> fresh capture", seen["shots"] == 1)
        # excluded
        r.win = (31, "bitwarden vault", 502)
        r.tick(0.1)
        out, seen = _read_with(r)
        check("excluded window: reader refuses", "cannot see" in out.lower() and seen["b64"] is None
              and seen["shots"] == 0, out)
        check("refusal does not echo the title", "bitwarden" not in out.lower())
    finally:
        sc.clear_daemon(r.d)
    src = open(os.path.join(BACKEND_DIR, "modules", "screen_reader.py"), encoding="utf-8").read()
    check("F-61 grounding kept", "_GROUND_TRUTH_RULE.format(" in src and "UNVERIFIED:" in src)


def t_prompt():
    import brain
    cls = {"intent": "GENERAL", "emotion": "CASUAL", "classified": True}

    def build():
        return brain.build_dynamic_prompt(cls, "Kaustav", "", "", "10:00", "morning", "SECURE",
                                          "", "", "", include_actions=False)
    r = Rig()
    r.tick()
    r.t += 4.0
    sc.set_daemon(r.d)
    try:
        p = build()
        check("fresh: ACTIVE WINDOW line with title, exe, dwell",
              "ACTIVE WINDOW: Terminal - build (wt.exe), in focus 4s" in p)
        check("exactly one ACTIVE WINDOW line", p.count("ACTIVE WINDOW:") == 1)
        r.t += 2.0
        p = build()
        check("stale: stated as absence, no title", "ACTIVE WINDOW: unknown" in p
              and "Terminal - build" not in p and "do not guess" in p)
        r.win = (41, "Bitwarden", 502)
        r.tick()
        p = build()
        check("excluded: private and not visible", "private" in p and "not visible" in p
              and "Bitwarden" not in p)
    finally:
        sc.clear_daemon(r.d)
    p = build()
    check("no daemon: absence wording", "ACTIVE WINDOW: unknown" in p)
    check("count pin untouched", open(os.path.join(BACKEND_DIR, "brain.py"), encoding="utf-8").read()
          .count('or not classification.get("classified", True)') == 3)


if __name__ == "__main__":
    section("change detection", t_change_detection)
    section("dwell and tier", t_dwell_and_tier)
    section("exclusion", t_exclusion)
    section("soft lock", t_soft_lock)
    section("hash dedupe + long-side cap", t_hash_and_cap)
    section("nothing on disk", t_no_disk)
    section("demand on LISTENING", t_demand)
    section("freshness + accessor", t_freshness_and_module_accessor)
    section("screen_reader cache", t_screen_reader)
    section("prompt line", t_prompt)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
