import modules.utf8_stdout  # noqa: F401  -- must be first
"""
test_folder_listing.py - "What files are on my Desktop?" lists the Desktop.

WHY THIS EXISTS
---------------
WP-4.8 run 170819 (desk-20261225-170819.log:584, :632, :730), 2026-12-25. The
question failed three times out of three. The model answered it with
`find_file` target "Desktop", a search by file NAME, and he read out one match:
desktop.ini. It had little choice: the prompts offered `list_directory` only as a
verb of `run_terminal_command`, which governance blocks, although the engine has
had a safe `list_directory` action of its own all along.

And on this desk Windows keeps Desktop and Documents inside OneDrive, so a plain
`~/Desktop` is not the folder he sees.

Now every prompt offers `list_directory`, a `find_file` for a bare folder name
lists that folder, and the folder is the one Windows shows.

A temporary home folder with real files. No model, no network, no .env, and no row
in logs/.
"""
import ast
import asyncio
import contextlib
import ctypes
import io
import json
import os
import re
import sys
import tempfile
import traceback
import types
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="jarvis-folders-", ignore_cleanup_errors=True)
os.environ["JARVIS_LOG_DIR"] = _TMP.name
os.environ["JARVIS_LOG_JSONL"] = "false"
_dot = types.ModuleType("dotenv")
_dot.load_dotenv = lambda *a, **k: False
_dot.find_dotenv = lambda *a, **k: ""
_dot.dotenv_values = lambda *a, **k: {}
sys.modules["dotenv"] = _dot

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from modules import config as _config  # noqa: E402

_config.Settings.model_config["env_file"] = None
_config.get_settings.cache_clear()

import action_engine as ae  # noqa: E402
import brain  # noqa: E402
from modules import action_router, agent_tools  # noqa: E402
from modules import terminal_agent as ta  # noqa: E402

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


# ── a desk whose Desktop and Documents live in OneDrive ─────────────────────

HOME = Path(_TMP.name).resolve() / "Users" / "someone"
REAL = {"desktop": HOME / "OneDrive" / "Desktop", "documents": HOME / "OneDrive" / "Documents",
        "downloads": HOME / "Downloads", "pictures": HOME / "Pictures"}
for _name, _dir in REAL.items():
    (_dir / f"a {_name} folder").mkdir(parents=True)
    (_dir / f"{_name} notes.txt").write_text("x", encoding="utf-8")
    (_dir / f"{_name} plan.pdf").write_text("x", encoding="utf-8")
    (_dir / "desktop.ini").write_text("x", encoding="utf-8")
    ctypes.windll.kernel32.SetFileAttributesW(str(_dir / "desktop.ini"), 0x2 | 0x4)   # hidden, system
(HOME / "Desktop").mkdir()
(HOME / "Desktop" / "not the one he sees.txt").write_text("x", encoding="utf-8")
ta._SAFE_CWD = HOME
ta._shell_folder = lambda name: REAL.get(name.lower())


class Engine(ae.ActionEngine):
    """The real engine and terminal agent. The name search and the shell are spies."""

    def __init__(self):
        self.terminal_agent = ta.TerminalAgent()
        self.shell = []

    def _run_terminal_command(self, target):
        self.shell.append(target)
        return "ran"


def run(action, target):
    """execute() -> (result, names the file search was asked for, shell calls)."""
    searched = []

    class Search:
        def find_file(self, query):
            searched.append(query)
            return f"I found 1 file matching '{query}': desktop.ini"
    real, ae.FileAgent = ae.FileAgent, Search
    e = Engine()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            out = asyncio.run(e.execute({"action_type": action, "target": target}))
    finally:
        ae.FileAgent = real
    return out, searched, e.shell


def listing(out):
    """(path, names) of a listing the HUD can show, or (None, the text it was)."""
    try:
        p = json.loads(out)
        assert p["ui_action"] == "render_file_list"
        return Path(p["path"]), [d["name"] for d in p["data"]]
    except Exception:  # noqa: BLE001
        return None, str(out)[:90]


# ── the engine ───────────────────────────────────────────────────────────────

def t_find_file_for_a_folder_lists_it():
    for name in ("Desktop", "Downloads", "Documents"):
        out, searched, shell = run("find_file", name)
        path, names = listing(out)
        want = [f"a {name.lower()} folder", f"{name.lower()} notes.txt", f"{name.lower()} plan.pdf"]
        check(path == REAL[name.lower()] and names == want, f"find_file({name!r}) lists that folder ({names})")
        check(searched == [] and shell == [],
              f"...with no search by name and no terminal command ({searched}, {shell})")
    for said in ("desktop", " My Desktop ", "the Downloads folder", "~/Documents", "~\\Desktop\\",
                 "C:\\Users\\Kaustav\\Desktop", "\"Documents\""):
        path, names = listing(run("find_file", said)[0])
        check(path in REAL.values(), f"find_file({said!r}) is that folder too ({names})")


def t_a_file_name_is_still_searched_for():
    for name in ("resume.pdf", "desktop.ini", "Desktop wallpaper", "downloads report.xlsx",
                 "Desktop\\resume.pdf", "document", "notes"):
        out, searched, shell = run("find_file", name)
        check(searched == [name] and shell == [], f"find_file({name!r}) still searches by name ({searched})")


def t_list_directory_finds_the_folder_he_sees():
    path, names = listing(run("list_directory", "Desktop")[0])
    check(path == REAL["desktop"], f"list_directory('Desktop') is the OneDrive one Windows shows ({path})")
    path, names = listing(run("list_directory", "Desktop/a desktop folder")[0])
    check(path == REAL["desktop"] / "a desktop folder" and names == [], f"...and so is a folder in it ({path})")
    path, _ = listing(run("list_directory", str(REAL["downloads"]))[0])
    check(path == REAL["downloads"], f"a full path is taken as it is ({path})")
    for out in ("C:\\Windows", "..\\.."):
        got = run("list_directory", out)[0]
        check("Access denied" in got, f"a folder outside his home is still refused ({out}: {got[:40]!r})")


def t_a_folder_windows_moved_out_of_reach_is_refused():
    real = ta._shell_folder
    ta._shell_folder = lambda name: Path("C:/Windows")
    try:
        got = run("find_file", "Desktop")[0]
    finally:
        ta._shell_folder = real
    check("Access denied" in got, f"a Desktop outside his home is refused, not listed ({got[:60]!r})")


def t_what_the_listing_says():
    out = run("find_file", "Desktop")[0]
    check("desktop.ini" not in out, "a hidden system file is not read out as one of his")
    check(re.search(r'"total": "1 folder, 2 files"', out[:200]) is not None,
          f"the count comes first, before the spoken summary cuts the data off ({out[:120]!r})")


# ── the prompts ──────────────────────────────────────────────────────────────

ASK = "What files are on my Desktop?"


def _lines(text, action):
    return [ln for ln in text.splitlines() if f'"{action}"' in ln.split(":")[0] or f'| "{action}":' in ln]


def t_every_prompt_offers_it():
    router = "\n".join(a[2] for a in action_router.ACTIONS)
    for name, text in (("the full catalogue", brain.ACTION_CATALOGUE),
                       ("the keyword catalogue, PC_OP", brain.build_action_catalogue("PC_OP", ASK)),
                       ("the keyword catalogue, GENERAL", brain.build_action_catalogue("GENERAL", ASK)),
                       ("the router's table", router)):
        own = _lines(text, "list_directory")
        check(own and all("Desktop" in ln for ln in own), f"{name}: list_directory is an action, with folders")
        shell = _lines(text, "run_terminal_command")
        check(not any("list_directory" in ln for ln in shell),
              f"{name}: the blocked run_terminal_command no longer offers to list")
        check(_lines(text, "find_file"), f"{name}: find_file is still there")
    row = next((a for a in action_router.ACTIONS if a[0] == "list_directory"), None)
    check(row is not None and row[1] == "core" and "what files are on my desktop" in row[3],
          "the router retrieves it by what he says")
    planner = (HERE / "modules" / "planner.py").read_text(encoding="utf-8")
    check("- list_directory:" in planner, "the planner may use it as a step")


def t_governance_lets_it_run():
    tiers = json.loads((HERE / "governance.json").read_text(encoding="utf-8"))
    flat = json.dumps(tiers)
    check('"find_file": "AUTO"' in flat and '"list_directory": "AUTO"' in flat, "both are AUTO")
    check('"run_terminal_command": "BLOCK"' in flat, "the terminal command stays blocked")


# ── the other doors ──────────────────────────────────────────────────────────

def _speech_fn():
    tree = ast.parse((HERE / "main.py").read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_sanitize_for_speech")
    ns = {"_unevidenced": lambda r: False, "_strip_metadata": lambda s: s}
    exec("from __future__ import annotations\n" + ast.unparse(node), ns)
    return ns["_sanitize_for_speech"]


def t_on_the_phone_it_is_text():
    say = _speech_fn()
    out = run("find_file", "Downloads")[0]
    text = say("find_file", out) or out
    check("{" not in text and "downloads plan.pdf" in text and "1 folder, 2 files" in text,
          f"a listing goes to the phone as lines of text, not as JSON ({text[:80]!r})")
    many = json.dumps({"ui_action": "render_file_list", "path": "C:\\x", "total": "0 folders, 900 files",
                       "data": [{"name": f"f{i}.txt", "type": "file", "size": 1, "modified": i}
                                for i in range(900)]})
    text = say("list_directory", many) or many
    check(len(text) < 1500 and "f899.txt" in text and "f0.txt" not in text and "870 more" in text,
          f"a long one is cut to the newest 30 ({len(text)} characters)")
    other = ("I found 1 file matching 'x'", "{not json", '{"ui_action": "render_file_list"}', "", None)
    check(all(ta.listing_as_text(o) is None for o in other), "any other result is left to the rules below it")


def t_the_agent_reads_it():
    reg = agent_tools.build_default_registry(lambda a: "AUTO")
    fmt = reg.get("find_file").format_output
    text = fmt(run("find_file", "Desktop")[0]) if fmt else ""
    check(text.startswith("Contents of") and "desktop plan.pdf" in text,
          f"the agent's find_file turns a listing into lines, like list_directory ({text[:60]!r})")
    check(fmt is not None and fmt("I found 1 file") == "I found 1 file", "...and leaves a search result alone")


if __name__ == "__main__":
    for fn in [v for k, v in list(globals().items()) if k.startswith("t_") and callable(v)]:
        try:
            fn()
        except Exception:  # noqa: BLE001
            _checks += 1
            _fails.append(fn.__name__)
            print(f"FAIL  {fn.__name__} raised")
            traceback.print_exc(file=sys.stdout)
    print(f"{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
