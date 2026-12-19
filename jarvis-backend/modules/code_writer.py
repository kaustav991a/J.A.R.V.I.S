"""code_writer.py -- file contents come from a dedicated, high-token coding call.

Desk, 2026-11-15 03:27-03:50. He asked seven times for "a Nike HTML file with
lots of animations, a navbar, a banner and a footer". What happened:

    [ACTION PARSER] refusing truncated 'workspace_write': the reply was cut off mid-value
    [JARVIS] {"actions":[{"action_type":"workspace_write","target":"F:/work/nike_shoes.html|<!DOCTYPE html>...
    ...
    workspace_write - writing 38 lines to F:\\work\\nike_shoes.html

The file's content was being written INSIDE the turn's reply: one JSON string,
in a call capped at 3072 tokens that also has to hold the persona, the action
catalogue and the model's reasoning. A real page does not fit, so the reply was
either cut off (refused, and then read aloud) or the model shrank the page until
it did fit - three boxes, no navbar, no banner, no footer.

And for "update the file with 3 + 1" it emitted

    workspace_patch  script.py | print(2+2) | print(2+2)\\nprint(3+1)

which is an append wearing a patch's clothes.

So the turn's reply now only has to decide WHICH file. What goes in it is
produced here, by a second call that does nothing else:

  * max_tokens=8192, complexity="heavy" (always the cloud cascade);
  * a system prompt with one job - a complete file, and for a web page a
    complete, responsive, animated one with navbar, hero, sections and footer;
  * for an existing file the CURRENT contents are handed over and the WHOLE new
    file comes back, so an update is a clean replacement, never a concatenation.

`upgrade_reply` is the one entry point. It is fail-safe: if the coding call
fails or returns something that is not a file, the original reply is returned
untouched and the turn behaves exactly as it did before this module existed.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Optional

MAX_TOKENS = 8192
TIMEOUT_S = 120.0
#: an existing file larger than this is not round-tripped through a model
MAX_EXISTING_CHARS = 60_000

WEB_EXTS = frozenset({".html", ".htm"})
CODE_EXTS = WEB_EXTS | frozenset({
    ".css", ".scss", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".vue", ".svelte",
    ".py", ".php", ".java", ".c", ".h", ".cpp", ".cs", ".go", ".rs", ".rb", ".kt",
    ".swift", ".sh", ".ps1", ".bat", ".sql", ".json", ".yaml", ".yml", ".xml", ".svg",
})
FILE_ACTIONS = ("workspace_write", "workspace_patch")

SYSTEM_PROMPT = """You are the code-generation core of J.A.R.V.I.S. You write files for a senior web developer who shows your output to his clients.

OUTPUT CONTRACT
- Output ONLY the complete contents of ONE file: the file named in the request.
- No markdown fences, no explanation, no preamble, no closing remarks. The first character you output is the first character of the file.
- The file must be COMPLETE and working as delivered. Never output a stub, a skeleton, "TODO", "...", or "rest of the code here".
- Do not use the escape sequences \\n or \\t inside string literals; use template literals or separate statements instead.

WHEN THE FILE IS A WEB PAGE (.html)
Build a complete, modern, production-quality, single-file page (embedded <style> and <script>, no build step):
- Semantic HTML5 with <header>/<nav>/<main>/<section>/<footer>, a <meta name="viewport">, a real <title>.
- A sticky NAVBAR: brand/logo, navigation links to the page's sections, a call-to-action, and a working mobile hamburger menu.
- A full-viewport HERO BANNER: strong headline, supporting copy, primary and secondary call-to-action, a visual.
- At least THREE further content sections that fit the subject (for a product: a featured-products grid of cards with hover states, a features/technology section, and a testimonial, stats or newsletter band). Make them interactive where it is natural (tabs, carousel, filter, counters, accordion).
- A FOOTER with link columns, social links and a copyright line.
- RICH ANIMATION: CSS @keyframes, transitions, staggered scroll-reveal driven by IntersectionObserver, hover micro-interactions, an animated hero (gradient, floating shapes or parallax). Honour prefers-reduced-motion.
- RESPONSIVE and fluid: mobile-first CSS, grid/flexbox, clamp() for type and spacing, sensible breakpoints, no horizontal scroll at 360px.
- Visuals must not be broken: use inline SVG, CSS gradients and shapes rather than image URLs that do not exist (never example.com or placeholder hosts).
- Accessible: sufficient contrast, alt text, focus states, buttons that are <button>, links that are <a>.
- A coherent visual identity: CSS custom properties for colour and spacing, one deliberate type scale.
Unless the request says otherwise, include ALL of the above even if only "a page" was asked for.

WHEN YOU ARE GIVEN THE CURRENT CONTENTS OF THE FILE
- Return the complete NEW file, with the requested change integrated properly.
- This is a clean rewrite of the whole file, never a concatenation: do not paste new content after the old content, and do not leave the old version beside the new one.
- If he asks to CHANGE or UPDATE something to something else, the new thing REPLACES the old thing. Keep both only when he explicitly says "add", "also" or "keep".
- Preserve everything he did not ask to change. Refactor around the change so the result reads as if it had been written that way from the start.

WHEN REFERENCE DOCUMENTS ARE GIVEN (an SOP, style guide, spec)
- They are what he told you to follow. The file you write must conform to them: structure, file layout, naming, class and id conventions, tokens, libraries, comments, whatever they prescribe.
- Where a reference document conflicts with the defaults above, the reference document wins. Where it is silent, the defaults above apply.
- Never copy the reference document's own text into the file unless the file is meant to contain it.

WHEN THE FILE IS A SCRIPT OR SOURCE FILE
- Complete, runnable, idiomatic code for the language the file extension implies, with brief comments only where the logic is not obvious."""

_FENCE_WRAP = re.compile(r"\A\s*```[\w+-]*[ \t]*\r?\n(.*?)(?:\r?\n```\s*\Z|\Z)", re.DOTALL)
#: a (possibly truncated) file action in raw reply text: target "path|content"
_RAW_PIPE = re.compile(
    r'"action_type"\s*:\s*"(workspace_write|workspace_patch)"\s*,\s*"target"\s*:\s*"((?:[^"\\|]|\\.)+)\|')
#: the off-spec shape the desk also produced: {"target": "path", "content": "..."}
_RAW_CONTENT_KEY = re.compile(
    r'"action_type"\s*:\s*"(workspace_write|workspace_patch)"\s*,\s*"target"\s*:\s*"((?:[^"\\|]|\\.)+)"\s*,\s*"content"\s*:')

LlmCall = Callable[..., Any]


def enabled() -> bool:
    return (os.getenv("JARVIS_CODE_WRITER", "1") or "1").strip().lower() not in ("0", "false", "off", "no")


def _ext(path: str) -> str:
    return os.path.splitext(str(path or "").strip().strip('"'))[1].lower()


def _clean_path(raw: str) -> str:
    path = str(raw or "").strip()
    if path.startswith("*all*"):
        path = path[len("*all*"):].strip()
    try:                                    # a path lifted out of raw JSON text is still escaped
        if "\\" in path:
            path = json.loads(f'"{path}"')
    except Exception:  # noqa: BLE001
        pass
    return path


def find_file_action(reply: str) -> Optional[dict]:
    """The file action this reply carries (or was cut off while carrying), or None.

    -> {"action_type", "path", "target", "truncated", "actions", "index"}
    `actions`/`index` are set when the reply parsed; a truncated reply has neither.
    """
    if not reply or "workspace_" not in reply:
        return None
    try:
        from modules import action_parser
        actions = action_parser.extract_actions(reply)
    except Exception:  # noqa: BLE001
        actions = []
    for i, action in enumerate(actions):
        atype = str(action.get("action_type") or "")
        target = action.get("target")
        if atype in FILE_ACTIONS and isinstance(target, str) and target.strip():
            path = _clean_path(target.split("|", 1)[0])
            if path:
                return {"action_type": atype, "path": path, "target": target,
                        "truncated": False, "actions": actions, "index": i}
    # Nothing parsed: either there is no file action, or the parser refused one
    # because the reply was cut off mid-value. The path is still in the text.
    m = _RAW_PIPE.search(reply) or _RAW_CONTENT_KEY.search(reply)
    if not m:
        return None
    path = _clean_path(m.group(2))
    if not path:
        return None
    return {"action_type": m.group(1), "path": path, "target": "",
            "truncated": True, "actions": None, "index": None}


def read_existing(path: str) -> Optional[str]:
    """Current contents of `path` if it is an existing workspace file, else None."""
    try:
        from modules.workspace_agent import WorkspaceAgent
        resolved = WorkspaceAgent._resolve_within_roots(path)
        if resolved is None or not resolved.is_file():
            return None
        text = resolved.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None
    return text if len(text) <= MAX_EXISTING_CHARS else None


def _append_shaped(target: str) -> bool:
    """A patch whose replacement merely CONTAINS what it replaces is an append."""
    parts = str(target or "").split("|")
    if len(parts) < 3:
        return False
    search, replacement = parts[1].strip(), "|".join(parts[2:])
    return bool(search) and search in replacement and replacement.strip() != search


def should_upgrade(info: dict, existing: Optional[str]) -> Optional[str]:
    """Why this action's content should come from the coding call, or None."""
    ext = _ext(info["path"])
    if ext not in CODE_EXTS:
        return None
    if info["truncated"]:
        return "the reply was cut off before the file was complete"
    if ext in WEB_EXTS:
        return "web page"
    if info["action_type"] == "workspace_write" and existing is not None:
        return "overwriting an existing file"
    if info["action_type"] == "workspace_patch" and existing is not None and _append_shaped(info["target"]):
        return "the patch only appends to what is already there"
    return None


#: file types a spoken reference may resolve to, and how much of one is handed over
REF_EXTS = frozenset({".md", ".markdown", ".txt", ".rst", ".json", ".yaml", ".yml", ".csv",
                      ".html", ".htm", ".css", ".scss", ".js", ".ts", ".py"})
MAX_REF_CHARS = 30_000
MAX_REF_TOTAL = 48_000
MAX_REFS = 3
REF_MIN_SCORE = 0.78


#: How much of each named document the CHAT prompt carries. The coding call gets
#: up to MAX_REF_CHARS of it; this is only what the model chooses the target from.
REF_PREVIEW_CHARS = 12_000


def _preview(text: str) -> str:
    """`text` cut to REF_PREVIEW_CHARS, saying so when it was cut.

    The real SOP is 28,528 chars. Cut silently, the model read 42% of it as
    though it were the whole spec.
    """
    if len(text) <= REF_PREVIEW_CHARS:
        return text
    return (f"{text[:REF_PREVIEW_CHARS]}\n(first {REF_PREVIEW_CHARS} of {len(text)} chars; "
            f"the coding call receives the full document)")


def reference_block(user_text: str) -> str:
    """The documents he named, as a prompt section - or "" when he named none.

    Live, 2026-11-16 00:13. "read SOP underscore HTML ... MD in the work folder and
    update the Nike HTML according to it" was answered "please share the contents
    of SOP_HTML_status_JS.md": the model was never given the file, so it asked for
    it, emitted no action, and everything downstream (the reference pass into the
    coding call) never ran. The file is read BEFORE the model answers, so the model
    has what it needs to pick the target and nothing to ask him for.
    """
    try:
        refs = gather_references(user_text, [], "")
    except Exception:  # noqa: BLE001 - the prompt must build without it
        return ""
    if not refs:
        return ""
    body = "\n".join(f"<<<{n}\n{_preview(t)}\n{n}>>>" for n, t in refs)
    return ("\n\n--- DOCUMENTS HE NAMED (already read for you; never ask him to paste them) ---\n"
            f"{body}\n")


def _resolve_reference(raw: str):
    """The existing workspace file `raw` names (exactly, or as dictated), or None."""
    from modules import spoken_path
    from modules.protected_paths import protected_path_problem
    from modules.workspace_agent import WORKSPACE_ROOTS, WorkspaceAgent

    raw = _clean_path(raw)
    if not raw:
        return None
    path = WorkspaceAgent._resolve_within_roots(raw)
    if path is None or not path.is_file():
        # speech-to-text mangles names ("status" for SCSS): accept a looser match
        # here, still only when ONE file is clearly the best
        path = spoken_path.find(raw, WORKSPACE_ROOTS, min_score=REF_MIN_SCORE)
    if path is None or not path.is_file() or path.suffix.lower() not in REF_EXTS:
        return None
    if protected_path_problem(str(path)) is not None:
        return None
    return path


def gather_references(user_text: str, reply_actions: Optional[list], target_path: str) -> "list[tuple[str, str]]":
    """Documents he told us to follow: `[(file name, text)]`.

    Two sources. (1) `workspace_read` actions in the SAME reply - the brain does
    name the SOP, but a read in a reply is only executed AFTER the write has been
    built, so its contents never reached the coding call. (2) File names in his
    own sentence ("SOP underscore HTML underscore SCSS underscore JS MD"),
    restored from dictation. The file being written is never its own reference.
    """
    from modules import spoken_path

    wanted: list[str] = []
    for action in reply_actions or []:
        if str(action.get("action_type") or "") == "workspace_read" and isinstance(action.get("target"), str):
            head, _, tail = action["target"].rpartition("|")      # optional `path|line_offset`
            wanted.append(head if head and tail.strip().isdigit() else action["target"])
    wanted.extend(spoken_path.names_in(user_text))
    own = os.path.normcase(os.path.abspath(target_path)) if target_path else ""
    own_name = _basename(target_path)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    budget = MAX_REF_TOTAL
    for raw in wanted:
        if len(out) >= MAX_REFS or budget <= 0:
            break
        if _basename(raw) == own_name:
            continue
        try:
            path = _resolve_reference(raw)
            if path is None:
                continue
            key = os.path.normcase(str(path))
            if key in seen or key == own:
                continue
            seen.add(key)
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - a missing reference must not lose the turn
            continue
        text = text[:min(MAX_REF_CHARS, budget)]
        budget -= len(text)
        out.append((path.name, text))
        print(f"[CODE WRITER] reference document: {path} ({len(text):,} chars)", flush=True)
    return out


def build_messages(user_text: str, path: str, existing: Optional[str],
                   references: Optional["list[tuple[str, str]]"] = None) -> list:
    name = os.path.basename(path.replace("\\", "/")) or path
    refs = ""
    if references:
        refs = ("\n\nREFERENCE DOCUMENTS (he told you to follow these; the file must conform to them):\n"
                + "\n".join(f"<<<REFERENCE {n}\n{t}\nREFERENCE>>>" for n, t in references))
    if existing is not None and existing.strip():
        user = (f"FILE: {name}\n\nREQUEST (spoken, so expect filler words and mis-hearings):\n"
                f"{user_text.strip()}{refs}\n\nCURRENT CONTENTS OF {name}:\n"
                f"<<<CURRENT\n{existing}\nCURRENT>>>\n\n"
                f"Return the complete new contents of {name}.")
    else:
        user = (f"FILE: {name} (new file)\n\nREQUEST (spoken, so expect filler words and mis-hearings):\n"
                f"{user_text.strip()}{refs}\n\nReturn the complete contents of {name}.")
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def _unwrap(text: str) -> str:
    text = str(text or "")
    try:
        from modules import reasoning_guard
        text = reasoning_guard.strip_reasoning(text)
    except Exception:  # noqa: BLE001
        pass
    m = _FENCE_WRAP.match(text)
    if m:
        text = m.group(1)
    return text.strip("\r\n") + "\n" if text.strip() else ""


def _problem(content: str, path: str) -> Optional[str]:
    """Why `content` is not acceptable as the contents of `path`, or None."""
    if not content.strip():
        return "empty"
    head = content.lstrip()[:300]
    if '"action_type"' in head or head.startswith('{"actions"'):
        return "an action payload, not a file"
    if "reasoning core is unreachable" in head or "cortex is offline" in head:
        return "every provider failed"
    if _ext(path) in WEB_EXTS:
        low = content.lower()
        if "<html" not in low and "<!doctype" not in low:
            return "not an HTML document"
        if "</html>" not in low:
            return "the HTML document is cut off (no </html>)"
    return None


def _protect_escapes(content: str, path: str) -> str:
    """`ActionEngine._workspace_write` turns every literal backslash-n in a target
    into a real newline (models write "\\n" for line breaks). Inside generated
    source that would break a string literal across lines, so spell those two
    escapes in a form it leaves alone. Same meaning to the language."""
    ext = _ext(path)
    if ext in WEB_EXTS or ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".vue", ".svelte", ".json"):
        return content.replace("\\n", "\\u000a").replace("\\t", "\\u0009")
    if ext == ".py":
        return content.replace("\\n", "\\x0a").replace("\\t", "\\x09")
    return content


#: file name (lower-case) -> the path it was last written to through this module
_recent: "dict[str, str]" = {}


def _basename(path: str) -> str:
    return os.path.basename(str(path or "").replace("\\", "/")).lower()


def _remember(path: str) -> None:
    if _basename(path):
        _recent[_basename(path)] = path


def _same_file_as_before(path: str) -> str:
    """"Update that file" must mean the file he was just given.

    Live, 2026-11-15 13:0x. He had `Documents/nike_shoes.html` written, then said
    "update that file". The reply named it as a bare `nike_shoes.html`, and a
    bare name resolves against the FIRST workspace root that has it - which was
    `F:\\work\\nike_shoes.html`, a 1.3 KB stub from the night before. The update
    was about to be built on, and written to, the wrong file. A bare file name
    that this module wrote somewhere specific a moment ago goes back there.
    """
    if "/" in path or "\\" in path:
        return path
    known = _recent.get(_basename(path))
    if known and known != path:
        print(f"[CODE WRITER] '{path}' is the file written earlier: {known}", flush=True)
        return known
    return _newest_copy(path)


def _newest_copy(path: str) -> str:
    """A bare name that exists in SEVERAL workspace roots means the one touched last.

    `_recent` forgets on every restart. Without it a bare `nike_shoes.html` goes
    to the first root that has it - the night-before stub in `F:\\work` rather
    than the page he had just been given in Documents. Several copies, none
    written this run: the freshest one is the one he is talking about.
    """
    try:
        from modules.workspace_agent import WORKSPACE_ROOTS
        copies = [(root / path) for root in WORKSPACE_ROOTS if (root / path).is_file()]
        if len(copies) < 2:
            return path
        newest = max(copies, key=lambda p: p.stat().st_mtime)
        print(f"[CODE WRITER] '{path}' exists in {len(copies)} workspace roots; "
              f"using the most recently modified: {newest}", flush=True)
        return str(newest)
    except Exception:  # noqa: BLE001
        return path


def generate(user_text: str, path: str, existing: Optional[str] = None,
             llm: Optional[LlmCall] = None,
             references: Optional["list[tuple[str, str]]"] = None) -> Optional[str]:
    """The complete contents for `path`, or None if no usable file came back."""
    if llm is None:
        from modules.llm_router import universal_llm_call as llm
    try:
        raw = llm(messages=build_messages(user_text, path, existing, references), temperature=0.4,
                  max_tokens=MAX_TOKENS, stream=False, json_mode=False,
                  timeout=TIMEOUT_S, complexity="heavy")
    except Exception as exc:  # noqa: BLE001
        print(f"[CODE WRITER] coding call failed: {type(exc).__name__}: {exc}", flush=True)
        return None
    content = _unwrap(raw if isinstance(raw, str) else "")
    problem = _problem(content, path)
    if problem:
        print(f"[CODE WRITER] rejected the generated file: {problem}.", flush=True)
        return None
    return content


def upgrade_reply(reply: str, user_text: str, llm: Optional[LlmCall] = None) -> str:
    """`reply`, with a code/web file action's content replaced by the coding call's.

    Returns `reply` unchanged when there is no such action, when the action does
    not need it, or when the coding call does not produce a usable file.
    """
    if not enabled() or not reply or not (user_text or "").strip():
        return reply
    try:
        info = find_file_action(reply)
        if info is None:
            return reply
        info["path"] = _same_file_as_before(info["path"])
        existing = read_existing(info["path"])
        why = should_upgrade(info, existing)
        if why is None:
            return reply
        references = gather_references(user_text, info["actions"], info["path"])
        print(f"[CODE WRITER] {info['action_type']} -> {info['path']}: dedicated coding call "
              f"(max_tokens={MAX_TOKENS}; {why}; "
              f"{'full-file rewrite of the existing file' if existing is not None else 'new file'}"
              f"{f'; following {len(references)} reference document(s)' if references else ''}).",
              flush=True)
        content = generate(user_text, info["path"], existing, llm=llm, references=references)
        if content is None:
            print("[CODE WRITER] keeping the original reply.", flush=True)
            return reply
        _remember(info["path"])
        lines = content.count("\n")
        print(f"[CODE WRITER] generated {lines} lines / {len(content):,} chars for "
              f"{os.path.basename(info['path'].replace(chr(92), '/'))}.", flush=True)
        action = {"action_type": "workspace_write",
                  "target": f"{info['path']}|{_protect_escapes(content, info['path'])}"}
        if info["actions"] is not None:
            actions = list(info["actions"])
            actions[info["index"]] = action
        else:
            actions = [action]
        return json.dumps({"actions": actions}, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 -- never lose the turn to this module
        print(f"[CODE WRITER] skipped: {type(exc).__name__}: {exc}", flush=True)
        return reply
