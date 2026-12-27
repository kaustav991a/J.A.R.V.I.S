import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_presence_grace.py - a faceless person is not a stranger, and every
sensor that can see the owner keeps the same presence grace.

WHY THIS EXISTS
---------------
WP-4.8 run 214046 (desk-20261223-214046.log), 2026-12-23, owner at the desk:

  * D:209  ambient raised its raw intruder flag 13 s after it had known him.
  * D:348  "Security alert ... alerted your phone", while he was saying wake
           words (D:337, D:367).
  * D:527  "I notice you've stepped away", one second before he barged it.

ambient_vision labelled every person box WITHOUT a matched face "Unknown
Person" (head turned to the screen counted as a stranger), and two such reads
raised the flag. background_monitor's 180 s grace was stamped by the ambient
camera alone, and its absence acted on ambient's "no person for 30 s" alone,
ignoring the gesture camera's owner verdict and his voice.

Now:
  * ambient: only a face that was FOUND and scored below the SFace threshold
    is "Unknown Person". A faceless body is present (the absence clock
    restarts) but neither raises nor clears the intruder flag.
  * background_monitor: the gesture daemon's owner verdict
    (presence_probe.at_desk) and a voice turn refresh the 180 s grace; an
    absence needs no person, no owner sighting AND no voice for 30 s.

No camera, no models, no network.
"""
import asyncio
import sys
import time
import traceback
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import ambient_vision as av  # noqa: E402
import background_monitor as bm  # noqa: E402
from background_monitor import ProactiveAgent  # noqa: E402
from modules.contracts import Ev, Source, VoiceState, make_event  # noqa: E402
from test_proactive_rules import SETTINGS, FakeBus, FakeOrch, _FakeSpeaker, quiet  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


# ── ambient_vision ──────────────────────────────────────────────────────────

class _Frame:
    shape = (480, 640, 3)


PERSON = ("person", (100, 100, 300, 400), 0.9)          # px x1,y1,x2,y2
FACE_IN_PERSON = (150, 110, 80, 90)                     # x,y,w,h, centre inside PERSON


class Rig:
    def __init__(self):
        self.events = []
        self.t = 1000.0
        self.scene = {"persons": [], "faces": []}
        self.d = av.AmbientVisionDaemon(
            interval=0.001, publish=self.events.append,
            detector=lambda f: list(self.scene["persons"]),
            identifier=lambda f: list(self.scene["faces"]),
            has_identities=lambda: True,
            grab=lambda: _Frame(), check_camera=lambda: True,
            clock=lambda: self.t, wall=lambda: self.t)
        av.shared_optical_cache.update({
            "objects_in_view": set(), "people_in_view": set(), "dominant_emotion": "neutral",
            "last_updated": 0, "camera_active": False, "last_person_seen_time": 0,
            "user_absent": False, "intruder_detected": False, "last_known_user": None,
            "detections": [], "frame_w": 0, "frame_h": 0, "daemon_error": None})

    def tick(self, dt=6.0):
        self.t += dt
        self.d._tick()

    def owner(self):
        self.scene = {"persons": [PERSON], "faces": [("KAUSTAV", FACE_IN_PERSON, 0.8)]}

    def stranger(self):                         # a face was found, below threshold
        self.scene = {"persons": [PERSON], "faces": [(None, FACE_IN_PERSON, 0.1)]}

    def faceless(self):                         # a body, no detectable face
        self.scene = {"persons": [PERSON], "faces": []}

    def flag(self):
        return av.shared_optical_cache["intruder_detected"]


def test_faceless_person_never_raises_the_intruder_flag():
    r = Rig()
    r.owner()
    r.tick()
    r.faceless()
    flags = []
    for _ in range(6):                          # 36 s of him looking at the screen
        r.tick()
        flags.append(r.flag())
    check(not any(flags), f"no intruder flag from a faceless body ({flags})")
    check(r.d.intruder_streak == 0, f"no intruder streak ({r.d.intruder_streak})")
    dets = av.shared_optical_cache["detections"]
    check(dets and dets[0].get("identity") == av.FACE_NOT_VISIBLE,
          f"the box is labelled face-not-visible ({dets and dets[0].get('identity')})")
    check("Unknown Person" not in av.shared_optical_cache["people_in_view"],
          "a faceless body is not added to people_in_view as a stranger")
    check(av.shared_optical_cache["last_person_seen_time"] == r.t,
          "but it still counts as someone present (the absence clock restarts)")


def test_face_below_threshold_still_raises_it():
    r = Rig()
    r.stranger()
    r.tick()
    check(r.flag() is False and r.d.intruder_streak == 1, "one stranger read: streak 1, no flag")
    r.tick()
    check(r.flag() is True, "two stranger reads: the intruder flag is up, as before")


def test_faceless_reads_neither_raise_nor_clear():
    r = Rig()
    r.stranger()
    r.tick()
    r.tick()
    r.faceless()
    for _ in range(3):
        r.tick()
    check(r.flag() is True, "a real stranger who turns away stays flagged")


def test_faceless_person_keeps_absence_away():
    r = Rig()
    r.owner()
    r.tick()
    r.faceless()
    for _ in range(10):                         # 60 s, more than the 30 s absence
        r.tick()
    check(av.shared_optical_cache["user_absent"] is False,
          "60 s of a faceless body at the desk is not an absence")


def test_hud_sees_a_faceless_box_as_before():
    r = Rig()
    r.faceless()
    r.tick()
    pub = [e for e in r.events if e.type == Ev.VISION_DETECTIONS]
    ident = pub[-1].payload["detections"][0]["identity"] if pub else "missing"
    check(ident is None, f"the HUD gets identity None, its existing 'person' look ({ident!r})")


# ── background_monitor ──────────────────────────────────────────────────────

def _agent(at_desk=lambda: False):
    bus = FakeBus()

    async def speak(text):
        pass

    async def broadcast(payload):
        pass

    kw = dict(settings_fn=lambda: SETTINGS, queue_results_fn=lambda: [],
              top_process_fn=lambda k: None)
    try:
        agent = ProactiveAgent(broadcast, speak, None, owner_at_desk_fn=at_desk, **kw)
    except TypeError:
        # an agent with no owner-sighting seam (pre-fix): built anyway, so the
        # checks below fail on behaviour rather than on the constructor
        agent = ProactiveAgent(broadcast, speak, None, **kw)
    phone = []

    async def alert_phone(msg):
        phone.append(msg)

    agent._alert_phone = alert_phone
    agent._owner_match_age_fn = lambda: None              # each test says when he was matched
    agent.attach(bus, FakeOrch())
    quiet(agent)
    return agent, bus, phone


def _voice(state, user=None):
    return make_event(Ev.VOICE_STATE, Source.SYSTEM,
                      {"state": state, "prev": "STANDBY", "user": user, "reason": "", "legacy": {}})


def _kinds(bus, kind):
    return [e for e in bus.of(Ev.STIMULUS) if e.payload.get("kind") == kind]


class _Scene:
    """Set the shared cache for one scenario; restore it afterwards."""
    KEYS = ("camera_active", "intruder_detected", "people_in_view", "user_absent",
            "last_known_user")

    def __init__(self, **vals):
        self.vals = vals

    def __enter__(self):
        c = bm.shared_optical_cache
        self.saved = {k: c.get(k, "<unset>") for k in self.KEYS}
        self.saved_sensors, self.saved_speaker = bm.sensors, sys.modules.get("speaker")

        async def no_weather():
            return None

        bm.sensors = types.SimpleNamespace(get_weather_data=no_weather,
                                           get_system_telemetry=lambda: {})
        sys.modules["speaker"] = _FakeSpeaker("speaker")
        c.update({"camera_active": True, "intruder_detected": False, "people_in_view": set(),
                  "user_absent": False, "last_known_user": None})
        c.update(self.vals)
        return self

    def __exit__(self, *exc):
        c = bm.shared_optical_cache
        for k, v in self.saved.items():
            if v == "<unset>":
                c.pop(k, None)
            else:
                c[k] = v
        bm.sensors = self.saved_sensors
        if self.saved_speaker is None:
            sys.modules.pop("speaker", None)
        else:
            sys.modules["speaker"] = self.saved_speaker


async def t_gesture_owner_sighting_holds_the_intruder_alarm():
    with _Scene(intruder_detected=True):
        agent, bus, phone = _agent(at_desk=lambda: True)
        agent._last_known_person_t = 0.0          # ambient has not known him for ages
        for _ in range(4):
            await agent._check_cycle()
        check(_kinds(bus, "intruder") == [] and phone == [],
              "the gesture camera seeing the owner holds the intruder alarm")
        check(time.time() - agent._last_known_person_t < 5,
              "and it refreshed the 180 s grace")


async def t_voice_turn_holds_the_intruder_alarm():
    with _Scene(intruder_detected=True):
        agent, bus, phone = _agent()
        agent._last_known_person_t = 0.0
        await bus.fire(_voice("THINKING"))        # an utterance was just captured
        for _ in range(4):
            await agent._check_cycle()
        check(_kinds(bus, "intruder") == [] and phone == [],
              "a voice turn from the owner's session holds the intruder alarm")


async def t_another_users_voice_turn_does_not():
    with _Scene(intruder_detected=True):
        agent, bus, phone = _agent()
        agent._last_known_person_t = 0.0
        await bus.fire(_voice("THINKING", user="SOMEONE_ELSE"))
        for _ in range(3):
            await agent._check_cycle()
        check(len(_kinds(bus, "intruder")) == 1,
              "a turn in someone else's session does not vouch for the owner")


async def t_intruder_still_fires_when_nothing_vouches():
    with _Scene(intruder_detected=True):
        agent, bus, phone = _agent()
        agent._last_known_person_t = 0.0
        for _ in range(3):
            await agent._check_cycle()
        check(len(_kinds(bus, "intruder")) == 1 and len(phone) == 1,
              "no sighting, no voice: the confirmed intruder still fires and alerts the phone")


class _Match:
    """Seconds since the gesture camera matched his face, as the harness says."""

    def __init__(self, age):
        self.age, self.asked = age, 0

    def __call__(self):
        self.asked += 1
        return self.age


def _matched(age):
    """An agent whose once-a-minute question misses him every time. Only the match is there."""
    agent, bus, phone = _agent(at_desk=lambda: False)
    agent._last_known_person_t = 0.0
    agent._owner_match_age_fn = match = _Match(age)
    return agent, bus, phone, match


async def t_a_face_match_between_two_polls_holds_the_alarm():
    """Run 010607, log line 1335: matched at 0.422, looked away, alarm to his phone."""
    for age in (0.0, 4.0, 45.0, 89.0):
        with _Scene(intruder_detected=True):
            agent, bus, phone, match = _matched(age)
            for _ in range(4):
                await agent._check_cycle()
            check(_kinds(bus, "intruder") == [] and phone == [] and match.asked >= 4,
                  f"matched {age:.0f} s ago: no alarm on the desk or the phone ({len(phone)} sent)")


async def t_after_the_match_grace_a_stranger_is_reported():
    with _Scene(intruder_detected=True):
        agent, bus, phone, match = _matched(10.0)
        for _ in range(3):
            await agent._check_cycle()
        check(phone == [], "inside the grace: held")
        match.age = 91.0
        await agent._check_cycle()
        check(len(_kinds(bus, "intruder")) == 1 and len(phone) == 1,
              f"91 s after the match, still a stranger: one alarm, at once ({len(phone)} sent)")
        await agent._check_cycle()
        check(len(phone) == 1, "and only one")


async def t_no_match_at_all_vouches_for_nobody():
    def broken():
        raise RuntimeError("no camera")
    for label, fn in (("never matched", _Match(None)), ("a clock that ran backwards", _Match(-5.0)),
                      ("a broken probe", broken)):
        with _Scene(intruder_detected=True):
            agent, bus, phone, _m = _matched(None)
            agent._owner_match_age_fn = fn
            for _ in range(3):
                await agent._check_cycle()
            check(len(_kinds(bus, "intruder")) == 1 and len(phone) == 1, f"{label}: the alarm goes off as before")


async def t_the_real_probe_is_what_the_agent_asks():
    from modules import presence_probe as pp
    names = ("_desk_present", "_desk_stamp", "_owner_match_stamp")
    saved = {n: getattr(pp, n, None) for n in names}
    try:
        with _Scene(intruder_detected=True):
            agent, bus, phone = _agent(at_desk=lambda: False)
            agent._last_known_person_t = 0.0
            agent._owner_match_age_fn = getattr(bm, "_default_owner_match_age", lambda: None)
            pp.note_desk_presence(True, now=time.monotonic() - 40.0)
            pp.note_desk_presence(False)                       # looked away, the verdict is "no"
            for _ in range(3):
                await agent._check_cycle()
            check(phone == [], f"a match 40 s ago that no poll saw holds the alarm ({len(phone)} sent)")
            pp.note_desk_presence(True, now=time.monotonic() - 95.0)
            pp.note_desk_presence(False)
            await agent._check_cycle()
            check(len(phone) == 1, f"one 95 s ago does not ({len(phone)} sent)")
    finally:
        for n, v in saved.items():
            setattr(pp, n, v)


async def t_no_stepped_away_while_he_is_talking():
    with _Scene(user_absent=True, last_known_user="KAUSTAV"):
        agent, bus, _ = _agent()
        await bus.fire(_voice("LISTENING"))
        await agent._check_cycle()
        check(_kinds(bus, "absence") == [] and not getattr(agent, "absence_notified", False),
              "no 'stepped away' while he is talking to it")


async def t_no_stepped_away_while_the_gesture_camera_sees_him():
    with _Scene(user_absent=True, last_known_user="KAUSTAV"):
        agent, bus, _ = _agent(at_desk=lambda: True)
        await agent._check_cycle()
        check(_kinds(bus, "absence") == [],
              "no 'stepped away' while the gesture camera still sees the owner")


async def t_stepped_away_after_30_quiet_seconds():
    with _Scene(user_absent=True, last_known_user="KAUSTAV"):
        agent, bus, _ = _agent()
        agent._last_voice_t = time.time() - 60.0
        await agent._check_cycle()
        check(len(_kinds(bus, "absence")) == 1,
              "no person, no sighting, no voice for 30 s: the absence still locks")


async def _run_async():
    for fn in (t_gesture_owner_sighting_holds_the_intruder_alarm,
               t_voice_turn_holds_the_intruder_alarm,
               t_another_users_voice_turn_does_not,
               t_intruder_still_fires_when_nothing_vouches,
               t_a_face_match_between_two_polls_holds_the_alarm,
               t_after_the_match_grace_a_stranger_is_reported,
               t_no_match_at_all_vouches_for_nobody,
               t_the_real_probe_is_what_the_agent_asks,
               t_no_stepped_away_while_he_is_talking,
               t_no_stepped_away_while_the_gesture_camera_sees_him,
               t_stepped_away_after_30_quiet_seconds):
        global _checks
        try:
            await asyncio.wait_for(fn(), 20)
        except Exception:
            _checks += 1
            _fails.append(fn.__name__)
            print(f"FAIL  {fn.__name__} raised")
            traceback.print_exc()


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
    asyncio.run(_run_async())
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
