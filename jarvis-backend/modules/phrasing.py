"""phrasing.py -- how a line nobody asked for may sound (M3B).

One guard for everything that speaks or shows itself unprompted. He is brief, he does not
chat, he does not shout, and he does not claim to have looked at something he has not.

`tidy()` is for every such line, on the HUD as well: contracts.StimulusPayload runs it, so a
new source cannot forget to. `brief()` is for the part that is said aloud, and the
Orchestrator runs that one. What is in quotes is the name of something (an event, a task, a
headline) and is not reworded. Standard library only: the gateway in the cloud uses it too.
"""
from __future__ import annotations

import re
from typing import Optional

MAX_SENTENCES = 2
MAX_WORDS = 26

#: 'Mum's birthday', "Launch!" and the curly ones. The apostrophe of a word opens nothing.
_QUOTED = re.compile(r"(?<!\w)'[^'\n]+(?:'\w[^'\n]*)*'(?!\w)|\"[^\"\n]+\"|\u201c[^\u201d\n]+\u201d")
_HELD = re.compile("\x00(\\d+)\x00")

_START = r"(?:(?<=[.!?]\s)|^)\s*"
_REST = r"[^.!?]*[.!?]*\s*"
_SIR = r"(?:,?\s+(?:sir|madam)\b(?=\s*[.!]))?"
_FILLER = tuple(re.compile(p, re.I) for p in (
    r"\b(?:(?:this is|here is|here's)\s+)?(?:just\s+)?(?:a|your)\s+(?:quick|friendly|gentle|little|kind)\s+"
    r"(?:(?:friendly|gentle|little)\s+)?reminder\b(?:\s+that\b)?[\s,:;.!\u2013\u2014-]*",
    r"\b(?:hey|hi|hello)\s+(?:there|buddy|boss|friend|champ)\b" + _SIR + r"[\s,:;.!]*",
    _START + r"(?:hey|guess what|heads up|good news|great news|awesome|yay|whoa|oops|psst)\b" + _SIR
    + r"\s*[,:;.!\u2013\u2014-]+\s*",
    _START + r"(?:i\s+)?(?:just\s+)?(?:hope|trust)\s+(?:you(?:'re| are)\s+(?:having|doing)|this helps|that helps)" + _REST,
    _START + r"(?:please\s+)?(?:feel free to|don't hesitate to)" + _REST,
    _START + r"let me know if (?:you need|there's|there is|i can)" + _REST,
    _START + r"have a (?:great|nice|wonderful|lovely|good|fantastic) (?:day|one|time|weekend)" + _REST,
))
#: Claims about the machine that no reading stands behind. One that does carries its number.
_UNFOUNDED = tuple(re.compile(p, re.I) for p in (
    r"\ball (?:the |of the |your )?systems?\b.*\b(?:nominal|operational|optimal|normal|green|secure|stable|functional)\b",
    r"\bsystems? (?:are |is )?(?:running|operating) (?:smoothly|normally|optimally|perfectly|flawlessly)\b",
    r"\beverything (?:is|'s|looks|appears) (?:in order|fine|nominal|under control|normal|optimal|running)\b",
    r"\bdiagnostics? (?:are |is |came back |look |show )?(?:complete|clean|clear|nominal|green|normal)\b",
    r"\b(?:at|with) (?:peak|optimal|maximum|full) (?:efficiency|performance|capacity)\b",
    r"\bi(?:'ve| have) been (?:monitoring|optimi[sz]ing|scanning|analy[sz]ing|recalibrating|defragmenting)\b",
))
#: A sentence that owns up to something is never taken for a boast.
_ADMITS = re.compile(r"\b(?:not|no longer|never|cannot|unable|fail\w*|error\w*|unavailable|unreachable|lost)\b|n't\b", re.I)
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|St|No|vs|e\.g|i\.e)\.|(?:\b[A-Z]\.){2,})$")
#: Where a long sentence may stop. Never before the half that takes something back.
_CLAUSE = re.compile(r"(?:[,;:]|\s[\u2013\u2014-])\s+(?!(?:but|except|although|though|however|unless|not|if|or|only)\b)", re.I)
_BAD_NEWS = re.compile(r"\b(?:fail\w*|error\w*|unable|cannot|incomplete|unfinished|cancelled)\b|n't\b"
                       r"|\b(?:could|did|was|were|is|are|has|have) not\b", re.I)
#: Said when a line cannot be made short without changing what it says.
ON_THE_HUD = "There is something for you on the HUD, Sir."
_NOT_ALL_WELL = "Not all of it went well; the details are on the HUD."
#: What he is asked to approve has to be read in full, so he is told where it is.
_ASKS = re.compile(r"\bauthori[sz]|\bapprov", re.I)
_DETAILS = "The details are on the HUD."


def _hold(text: str) -> "tuple[str, list[str]]":
    names: "list[str]" = []

    def keep(m: "re.Match[str]") -> str:
        names.append(m.group(0))
        return f"\x00{len(names) - 1}\x00"

    return _QUOTED.sub(keep, text.replace("\x00", "")), names


def _give_back(text: str, names: "list[str]") -> str:
    return _HELD.sub(lambda m: names[int(m.group(1))], text)


def sentences(text: str) -> "list[str]":
    """Split where a sentence ends. "Mr. Stark", "2.5 GB" and "chrome.exe" do not end one."""
    out, start = [], 0
    for m in re.finditer(r"[.!?\u2026]+[\"'\u201d)]*\s+(?=[\"'\u201c(\x00]*[A-Z0-9\x00])", text):
        if not _ABBREVIATION.search(text[start:m.end()].rstrip()):
            out.append(text[start:m.end()].strip())
            start = m.end()
    out.append(text[start:].strip())
    return [s for s in out if s]


def tidy(text: Optional[str]) -> Optional[str]:
    """The same line without the chatter, the exclamation marks and the empty claims. A line
    that has none of them comes back as it was."""
    if not text:
        return text
    held, names = _hold(str(text))
    was = held
    for pattern in _FILLER:
        held = pattern.sub(" " if held.strip() else "", held)
    if any(p.search(held) for p in _UNFOUNDED):
        held = " ".join(s for s in sentences(held)
                        if _ADMITS.search(s) or not any(p.search(s) for p in _UNFOUNDED))
    held = re.sub(r"([?.\u2026])!+", r"\1", held)
    held = re.sub(r"!+(\?)", r"\1", held)
    held = re.sub(r"!+", ".", held)
    if held == was:
        return text
    held = re.sub(r"[ \t]{2,}", " ", held).strip(" ,;:")
    held = re.sub(r"\s+([.,;:?])", r"\1", held)
    return _give_back(held[:1].upper() + held[1:], names)


def _words(held: str) -> int:
    """A name counts as one word: it is his, and cutting it would name something else."""
    return len(held.split())


def _clip(sentence: str, words: int) -> str:
    best = ""
    for m in _CLAUSE.finditer(sentence):
        head = sentence[:m.start()]
        if 4 <= _words(head) <= words:
            best = head
    return best.rstrip(" ,;:") + "." if best else ""


def brief(text: Optional[str]) -> "tuple[str, bool]":
    """(what is said aloud, was anything left out?) At most two sentences, about 26 words.

    Whole sentences go first, then a clause. A time or a figure is never cut in half, and
    if what is left out is the bad news, the short version says that there is some."""
    line = tidy(text) or ""
    held, names = _hold(line)
    parts = sentences(held)
    kept: "list[str]" = []
    for part in parts[:MAX_SENTENCES]:
        if sum(map(_words, kept)) + _words(part) > MAX_WORDS:
            break
        kept.append(part)
    if parts and not kept:
        clipped = _clip(parts[0], MAX_WORDS)
        kept = [clipped or ON_THE_HUD]
    said = " ".join(kept)
    cut = len(kept) < len(parts) or bool(parts and kept[0] != parts[0])
    if cut and kept[0] != ON_THE_HUD:
        if _ASKS.search(held):
            said = kept[0] + " " + _DETAILS
        elif _BAD_NEWS.search(held) and not _BAD_NEWS.search(said):
            said = kept[0] + " " + _NOT_ALL_WELL
    # An exclamation mark inside a name stays on the HUD; aloud it is only shouting.
    return _give_back(said, [n.replace("!", "") for n in names]), cut


def invents_numbers(line: str, source: str) -> bool:
    """Does a line that a model worded contain a figure that was not in what it was given?"""
    figures = re.compile(r"\d+(?:\.\d+)?")
    return bool({float(n) for n in figures.findall(line)} - {float(n) for n in figures.findall(source)})
