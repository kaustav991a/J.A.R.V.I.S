import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_stt_lang.py - Google is told that it hears Indian English (JARVIS_STT_LANG).

The recogniser was called without a language, so the library's own en-US was used for an
Indian voice and for names such as Kaustav, Ichhapur and Kolkata.

Real: the setting, the route, the speech_recognition library up to its web request. Not real:
that request, which is caught before it leaves. No network, no .env, no row in logs/.

Run: venv\\Scripts\\python.exe test_stt_lang.py
"""
import contextlib
import io
import os
import sys
import traceback
import urllib.parse

import test_empty_capture as rig        # first: it isolates .env and logs/

import speech_recognition as sr  # noqa: E402
from speech_recognition.recognizers import google  # noqa: E402

from modules import config, stt_route  # noqa: E402

VAR = "JARVIS_STT_LANG"
_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


@contextlib.contextmanager
def env(value):
    old = os.environ.pop(VAR, None)
    if value is not None:
        os.environ[VAR] = value
    config.get_settings.cache_clear()
    try:
        yield
    finally:
        os.environ.pop(VAR, None)
        if old is not None:
            os.environ[VAR] = old
        config.get_settings.cache_clear()


class Ear:
    """The recogniser, noting the language it was given."""
    operation_timeout = None

    def __init__(self):
        self.languages = []

    def recognize_google(self, audio, key=None, language="en-US", **kw):
        self.languages.append(language)
        return "hello jarvis"


def asked(value):
    with env(value):
        ear = Ear()
        with contextlib.redirect_stdout(io.StringIO()):
            got = stt_route.transcribe(ear, sr.AudioData(b"\x01\x00" * 8000, 16000, 2))
        return ear.languages, got


def t_the_default_is_indian_english():
    langs, got = asked(None)
    check(langs == ["en-IN"], f"without the variable it is en-IN ({langs})")
    check(got == ("hello jarvis", "cloud"), f"and the transcript comes back as before ({got})")


def t_the_variable_changes_it():
    for value, want in (("en-US", "en-US"), ("en-GB", "en-GB"), ("bn-IN", "bn-IN"), ("en", "en"),
                        (" en-US ", "en-US"), ("cmn-Hans-CN", "cmn-Hans-CN")):
        langs, _ = asked(value)
        check(langs == [want], f"{value!r} gives {want} ({langs})")


def t_a_typo_does_not_make_him_deaf():
    for value in ("", "   ", "english please", "en_IN", "en-IN&key=x", "e", "12-34"):
        langs, got = asked(value)
        check(langs == ["en-IN"] and got[0] == "hello jarvis", f"{value!r} gives the default ({langs}, {got})")


def t_another_broken_setting_does_not_make_him_deaf():
    os.environ["JARVIS_STT_PHRASE_LIMIT_S"] = "not a number"
    try:
        langs, got = asked("en-GB")
    finally:
        del os.environ["JARVIS_STT_PHRASE_LIMIT_S"]
        config.get_settings.cache_clear()
    check(langs == ["en-IN"] and got == ("hello jarvis", "cloud"), f"he still hears, in the default ({langs}, {got})")


def t_the_request_itself_carries_it():
    """The real library, up to the point where it would open the connection."""
    seen = []

    def caught(request, timeout=None):
        seen.append(urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query).get("lang"))
        raise OSError("the harness has no network")
    real, google.urlopen = google.urlopen, caught
    try:
        class Sound(sr.AudioData):
            def get_flac_data(self, *a, **k):               # no encoder program needed
                return b"fLaC"
        for value, want in ((None, "en-IN"), ("en-US", "en-US")):
            with env(value), contextlib.redirect_stdout(io.StringIO()):
                stt_route._local = type("Local", (), {
                    "transcribe_audio_data": staticmethod(lambda data, sample_rate=16000: "x")})()
                stt_route.transcribe(sr.Recognizer(), Sound(b"\x01\x00" * 8000, 16000, 2))
            check(seen[-1:] == [[want]], f"the web request says lang={want} ({seen[-1:]})")
    finally:
        google.urlopen = real


if __name__ == "__main__":
    for _name, _fn in [(n, f) for n, f in list(globals().items()) if n.startswith("t_")]:
        try:
            _fn()
        except BaseException:  # noqa: BLE001 -- a raising test is one failed check
            _checks += 1
            _fails.append(_name)
            print(f"FAIL  {_name} raised")
            traceback.print_exc(file=sys.stdout)
    check(str(rig._config.get_settings().jarvis_log_dir) == rig._TMP.name, "log rows go to a temp dir, not logs/")
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
