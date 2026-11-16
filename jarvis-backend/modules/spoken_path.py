"""spoken_path.py -- find the file he SAID, when the path that was heard does not exist.

Live, twice (2026-11-15 03:44 and 13:02). He asked for "SOP underscore HTML
underscore scss underscore JS MD" in the work folder. The file is

    F:\\work\\SOP_HTML_SCSS_JS.md

and what reached `workspace_read` was

    Downloads/SOP_HTML_scss_JS                (no extension)
    work/SOP_HTML_scss_JS_MD.yono             ("MD" folded into the name, and
                                               "you know" transcribed as an extension)

A file name spoken aloud loses its punctuation, its case and usually its
extension, and gains whatever the transcriber made of the filler around it.
An exact path lookup on that can only miss, and he was told "I've lost the
trail on that file" about a file sitting in the folder he named.

`find` is only consulted AFTER the exact lookup has missed. It compares the
letters and digits of what was heard against the names actually present in the
workspace roots (and the folder he named, if it is one of them), and answers
only when one file is clearly the best match. Read-only: it never creates,
renames or guesses a path to write to.
"""
from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import Iterable, Optional

#: similarity (0..1) a candidate needs, and the lead it needs over the runner-up
MIN_SCORE = 0.84
MIN_LEAD = 0.04
MAX_FILES_PER_DIR = 4000

_NOISE_EXT = re.compile(r"\.(?:yono|you ?know|dot|file)$", re.IGNORECASE)


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _score(heard: str, candidate: Path) -> float:
    full, stem = _key(candidate.name), _key(candidate.stem)
    if not heard or not full:
        return 0.0
    if heard in (full, stem):
        return 1.0
    return max(difflib.SequenceMatcher(None, heard, full).ratio(),
               difflib.SequenceMatcher(None, heard, stem).ratio())


def _dirs(raw: str, roots: Iterable[Path]) -> "list[Path]":
    """The folders worth looking in: every root, plus the sub-folder he named."""
    roots = [Path(r) for r in roots]
    out: list[Path] = []
    parts = [p for p in re.split(r"[\\/]+", raw.strip()) if p][:-1]
    for root in roots:
        # "work/..." when a root IS the work folder means that root, not root/work
        sub = [p for p in parts if p.lower() != root.name.lower()]
        if sub:
            named = root.joinpath(*sub)
            if named.is_dir():
                out.append(named)
        out.append(root)
    seen, unique = set(), []
    for d in out:
        k = str(d).lower()
        if k not in seen and d.is_dir():
            seen.add(k)
            unique.append(d)
    return unique


_REF_EXT_WORDS = r"(?:md|markdown|txt|json|ya?ml|csv|rst|html?|scss|css|js|ts|py)"
#: "SOP_HTML_SCSS_JS" / "style-guide.md": a name with an underscore, or an explicit extension
_NAMELIKE = re.compile(
    r"(?<![\w.])([A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)+(?:\.[A-Za-z0-9]{1,5})?|[A-Za-z0-9_-]+\.[A-Za-z0-9]{1,5})(?![\w])")
_DOC_EXTS = frozenset({"md", "markdown", "txt", "json", "yaml", "yml", "csv", "rst"})
_TRAILING_EXT = re.compile(r"\s*(" + _REF_EXT_WORDS + r")\b", re.IGNORECASE)


def normalise_spoken(text: str) -> str:
    """Undo how a file name is dictated: "SOP underscore HTML dot md" -> "SOP_HTML.md"."""
    t = re.sub(r"\s*\b(?:under\s?score)\b\s*", "_", str(text or ""), flags=re.IGNORECASE)
    t = re.sub(r"\s*\b(?:dash|hyphen)\b\s*", "-", t, flags=re.IGNORECASE)
    t = re.sub(r"\s+\bdot\s+(" + _REF_EXT_WORDS + r")\b", r".\1", t, flags=re.IGNORECASE)
    return t


def names_in(text: str, limit: int = 4) -> "list[str]":
    """File-name-shaped words in a spoken sentence, extension restored where it
    was said as a separate word ("SOP underscore HTML underscore JS MD" ->
    "SOP_HTML_JS.md"). Candidates only: nothing here says the file exists."""
    t = normalise_spoken(text)
    out: list[str] = []
    for m in _NAMELIKE.finditer(t):
        name = m.group(1)
        if "." not in name:
            # Words after the name that are file-type words belong to it: the
            # transcriber dropped the underscores ("SOP_HTML CSS JS MD", heard live
            # 2026-11-16). The last one is the extension when it is a document type.
            words, pos = [], m.end()
            while True:
                tail = _TRAILING_EXT.match(t, pos)
                if not tail or len(words) >= 6:
                    break
                words.append(tail.group(1).lower())
                pos = tail.end()
            ext = words.pop() if words and words[-1] in _DOC_EXTS else None
            if not words and ext is None and "_" not in name:
                continue                  # "up-to-date": a hyphenated word, not a file
            name += "".join(f"_{w}" for w in words)
            if ext:
                name += f".{'md' if ext == 'markdown' else ext}"
        elif name.count(".") == 1 and name.split(".")[0].replace("-", "").replace("_", "").isdigit():
            continue                      # "3.5", "v2.0"
        if name.lower() not in (n.lower() for n in out):
            out.append(name)
        if len(out) >= limit:
            break
    return out


def find(raw: str, roots: Iterable[Path], min_score: float = MIN_SCORE) -> Optional[Path]:
    """The one existing file that `raw` most plausibly names, or None.

    `min_score` is lowered only by callers that read a document into a prompt
    (code_writer / brain): a wrong read there costs a paragraph of context, where
    a wrong read for `workspace_read` is a wrong answer."""
    name = re.split(r"[\\/]+", str(raw or "").strip())[-1]
    name = _NOISE_EXT.sub("", name)
    heard_full, heard_stem = _key(name), _key(os.path.splitext(name)[0])
    if len(heard_stem) < 3:
        return None
    scored: list[tuple[float, Path]] = []
    for folder in _dirs(str(raw), roots):
        try:
            entries = list(os.scandir(folder))[:MAX_FILES_PER_DIR]
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file():
                continue
            p = Path(entry.path)
            s = max(_score(heard_full, p), _score(heard_stem, p))
            if s >= min_score:
                scored.append((s, p))
    if not scored:
        return None
    scored.sort(key=lambda t: t[0], reverse=True)
    best = scored[0]
    rivals = [s for s, p in scored[1:] if p.name.lower() != best[1].name.lower()]
    if rivals and best[0] - rivals[0] < MIN_LEAD:
        return None                         # two different files fit: do not guess
    return best[1]
