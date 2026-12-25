"""speech_sanitizer.py -- code and markup are never read aloud.

Desk, 2026-11-15 03:16. Asked for a web page, he spoke this through the speaker,
character by character, for forty seconds:

    [JARVIS] {"actions":[{"action_type":"workspace_write","target":"F:/work/nike_shoes.html|<!DOCTYPE html>\\n<html lang=\\"en\\">...
    [JARVIS] Here's the HTML, Sir: ```html <!DOCTYPE html> <html lang="en"> ...

Two different leaks, one cause: a reply that was not prose reached the voice. The
first is an action payload the parser refused (truncated), which then fell
through as "text"; the second is an authored code fence. Neither is a sentence.

Every spoken line funnels through `speaker.speak_text` / `speaker.speak_stream`,
so this is applied there, after the reasoning guard: the last thing before TTS.

What is removed
    fenced blocks            ```...``` (an unterminated fence runs to the end)
    whole documents          <!DOCTYPE ...>, <html>...</html>
    blocks                   <style>, <script>, <div>, <svg>, <table>, <head>, <body>...
    action payloads          {"actions": [...]}, anything carrying "action_type"
    code-shaped text         more than MAX_TAGS tags, or more than MAX_CODE_MARKS
                             braces / semicolons with a real sign of code among
                             them: semicolons alone are a list of files

What is said instead: the prose around it, plus ONE short confirmation. A reply
that was nothing but code becomes just the confirmation, so the room is never
left silent after a request that did produce something.

Pure functions, no I/O, no imports beyond `re`.
"""
from __future__ import annotations

import re

CONFIRMATION = "I have generated the code for you, Sir."

#: "any string with >3 HTML tags/code braces"
MAX_TAGS = 3
MAX_CODE_MARKS = 3

_FENCE = re.compile(r"```.*?```", re.DOTALL)
_FENCE_OPEN = re.compile(r"```.*\Z", re.DOTALL)
_DOCTYPE = re.compile(r"<!DOCTYPE\b.*\Z", re.DOTALL | re.IGNORECASE)
_HTML_DOC = re.compile(r"<html\b.*?(?:</html\s*>|\Z)", re.DOTALL | re.IGNORECASE)
_BLOCK = re.compile(
    r"<(style|script|div|svg|table|head|body|nav|section|header|footer|main|form|ul|ol)\b"
    r"[^>]*>.*?(?:</\1\s*>|\Z)", re.DOTALL | re.IGNORECASE)
_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
#: a real tag: <div>, </p>, <img src=...>, <br/>. Not "3 < 5" and not "<3".
_TAG = re.compile(r"</?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^<>]*)?/?>")
_ACTION_JSON = re.compile(r"\{\s*\"actions\"\s*:|\"action_type\"\s*:", re.IGNORECASE)
_CODE_MARK = re.compile(r"[{};]|=>|\)\s*:\s*$|^\s*(?:def|class|function|const|let|var|import|from)\s",
                        re.MULTILINE)
#: What prose with semicolons does not have. WP-4.8 run 222558: asked for the files on
#: the Desktop he spoke the confirmation instead, as "a.lnk; b.lnk; c.lnk; d.lnk; e.lnk" does.
_CODE_SIGN = re.compile(
    r"[{}]|=>|\)\s*:\s*$|^\s*(?:def|class|function|const|let|var|import|from)\s"
    r"|\w\s*=\s*\S"                                    # x = 1
    r"|\w\(\s*\)\s*;|\w\.\w+\([^()]*\)\s*;"            # run();  console.log(x);
    r"|\w\([^()]*[\"'][^()]*\)\s*;"                      # print("x");  not photo(1);
    r"|(?:^\s*[\w-]+\s*:[^;\n]+;\s*$\n?){2}"             # two lines of CSS
    r"|\b(?:SELECT|INSERT INTO|UPDATE|DELETE FROM|CREATE TABLE|DROP TABLE)\b", re.MULTILINE)
#: a line that only made sense as the lead-in to the block that was removed
_LEFTOVER = re.compile(
    r"\b(?:here(?:'s| is| are| you go| you are)|below is)\b[^.!?\n:：]*[:：]\s*(?=```|<[!a-zA-Z])",
    re.IGNORECASE)
_LEFTOVER_END = re.compile(
    r"(?:^|(?<=[.!?])\s+)(?:here(?:'s| is| are| you go| you are)|below is)\b[^.!?\n:：]*[:：]\s*$",
    re.IGNORECASE)
_CODE_LINE = re.compile(r"[{};]")
_SPACE = re.compile(r"[ \t]*\n[ \t\n]*|[ \t]{2,}")


def _code_marks(text: str) -> int:
    return len(_CODE_MARK.findall(text))


def _code_shaped(text: str) -> bool:
    return _code_marks(text) > MAX_CODE_MARKS and bool(_CODE_SIGN.search(text))


def looks_like_code(text: str) -> bool:
    """True when `text` is code or markup rather than a sentence."""
    if not text:
        return False
    if "```" in text or _ACTION_JSON.search(text):
        return True
    if len(_TAG.findall(text)) > MAX_TAGS:
        return True
    return _code_shaped(text)


def _tidy(text: str) -> str:
    text = _SPACE.sub(" ", text).strip()
    # "Here's the HTML, Sir:" with the HTML gone ends on a colon to nowhere
    text = _LEFTOVER_END.sub("", text)
    text = re.sub(r"\s*[:：]\s*$", ".", text)
    return re.sub(r"\s+([.,!?])", r"\1", text).strip()


def strip_code(text: str) -> "tuple[str, bool]":
    """-> (what is left to say, whether anything was removed)."""
    if not text:
        return "", False
    original = text
    if _ACTION_JSON.search(text):
        # An action payload is not partly speakable: its "target" is a file.
        head = text[:_ACTION_JSON.search(text).start()]
        head = head[:head.rfind("{")] if "{" in head else head
        return _tidy(head), True
    for pattern in (_LEFTOVER, _FENCE, _FENCE_OPEN, _COMMENT, _DOCTYPE, _HTML_DOC, _BLOCK):
        text = pattern.sub(" ", text)
    removed = text.strip() != original.strip()
    if len(_TAG.findall(text)) > MAX_TAGS or _code_shaped(text):
        # still code-shaped after the blocks came out: keep only the lines that
        # read as prose
        kept = [ln for ln in text.splitlines()
                if ln.strip() and not _TAG.search(ln) and not _CODE_LINE.search(ln)]
        text, removed = "\n".join(kept), True
    if _TAG.search(text):
        # one or two stray tags: drop the tags, keep their words
        text, removed = _TAG.sub(" ", text), True
    return _tidy(text), removed


def sanitize_spoken(text: str, confirmation: str = CONFIRMATION) -> str:
    """The speakable form of `text`. Prose is returned unchanged."""
    if not text or not text.strip():
        return text or ""
    if not ("<" in text or "`" in text or "{" in text or ";" in text):
        return text                                   # the common case: plain prose
    spoken, removed = strip_code(text)
    if not removed:
        return text
    if not spoken:
        return confirmation
    if "generated the code" in spoken.lower():
        return spoken
    return f"{spoken} {confirmation}"


class StreamSanitizer:
    """`sanitize_spoken` for a reply that arrives one sentence at a time.

    A fence opened in one sentence and closed five sentences later has to be
    tracked across them, and the confirmation must be said once, not once per
    dropped sentence.
    """

    def __init__(self, confirmation: str = CONFIRMATION) -> None:
        self._confirmation = confirmation
        self._in_fence = False
        self._in_doc = False
        self._payload = False
        self._confirmed = False

    def _confirm(self, prose: str = "") -> str:
        if self._confirmed:
            return prose
        self._confirmed = True
        return f"{prose} {self._confirmation}".strip()

    def feed(self, sentence: str) -> str:
        """The speakable form of this sentence; "" when it should not be spoken."""
        if not sentence or not sentence.strip():
            return ""
        if self._payload:
            return self._confirm()
        fences = sentence.count("```")
        if self._in_fence:
            if fences % 2 == 1:                       # this sentence closes it
                self._in_fence = self._in_doc = False
                tail = sentence[sentence.rfind("```") + 3:]
                rest, _ = strip_code(tail)
                return self._confirm(rest)
            return self._confirm()
        if self._in_doc:
            low = sentence.lower()
            if "</html" in low:
                self._in_doc = False
                rest, _ = strip_code(sentence[low.rfind("</html"):].split(">", 1)[-1])
                return self._confirm(rest)
            return self._confirm()
        if _ACTION_JSON.search(sentence):
            # the rest of this reply is the payload, however many "sentences"
            # the splitter finds inside the file it carries
            self._payload = True
            return self._confirm(strip_code(sentence)[0])
        if fences % 2 == 1:
            self._in_fence = True
        low = sentence.lower()
        if (not self._in_fence and ("<!doctype" in low or "<html" in low)
                and "</html" not in low):
            self._in_doc = True
        spoken, removed = strip_code(sentence)
        if not removed:
            return sentence
        return self._confirm(spoken)
