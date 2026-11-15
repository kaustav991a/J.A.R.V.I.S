"""test_code_writer.py -- file contents come from the dedicated coding call.

No network: the model is a stub that records what it was asked.

Run: venv\\Scripts\\python.exe test_code_writer.py
"""
import modules.utf8_stdout  # noqa: F401  -- must be first
import json
import os
import sys
import tempfile
from pathlib import Path

from modules import action_parser, code_writer as cw

passed = 0
total = 0


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


PAGE = ("<!DOCTYPE html>\n<html lang=\"en\">\n<head><title>Nike</title><style>nav{position:sticky}</style></head>\n"
        "<body><header><nav>Nike</nav></header><main><section class=\"hero\">Just do it</section></main>"
        "<footer>(c) Nike</footer><script>const io = new IntersectionObserver(() => {});</script></body>\n</html>\n")

# verbatim prefix of the reply the parser refused at 03:33
TRUNCATED = ('{"actions":[{"action_type":"workspace_write","target":"F:/work/nike_shoes.html|<!DOCTYPE html>\\n'
             '<html lang=\\"en\\">\\n<head>\\n<meta charset=\\"UTF-8\\">\\n<title>Nike Shoes Showcase</title>\\n<style>\\n:root{--bg:#111;')


class Llm:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)
        return self.reply(kw) if callable(self.reply) else self.reply


def target_of(reply):
    actions = action_parser.extract_actions(reply)
    return actions[0]["action_type"], actions[0]["target"]


def t_truncated_web_page_is_rescued():
    check("the parser refuses the truncated reply (so the turn used to be lost)",
          action_parser.extract_actions(TRUNCATED) == [])
    info = cw.find_file_action(TRUNCATED)
    check("...but the file it was writing is still identified",
          bool(info) and info["path"] == "F:/work/nike_shoes.html" and info["truncated"], str(info))
    llm = Llm(PAGE)
    out = cw.upgrade_reply(TRUNCATED, "create a HTML file for Nike shoes with animations", llm=llm)
    atype, target = target_of(out)
    check("the rescued reply is a complete workspace_write", atype == "workspace_write"
          and target.startswith("F:/work/nike_shoes.html|<!DOCTYPE html>") and "</html>" in target, out[:200])
    kw = llm.calls[0]
    check("the coding call is high-token and heavy (cloud)",
          kw["max_tokens"] == 8192 and kw["complexity"] == "heavy" and kw["json_mode"] is False, str(
              {k: kw[k] for k in ("max_tokens", "complexity", "json_mode")}))
    system = kw["messages"][0]["content"].lower()
    for word in ("navbar", "hero", "footer", "responsive", "animation", "intersectionobserver",
                 "complete", "never a concatenation"):
        check(f"the coding prompt demands: {word}", word in system)
    check("his own words reach the coding call",
          "Nike shoes with animations" in kw["messages"][1]["content"])


def t_web_page_always_goes_through_the_coding_call():
    tiny = json.dumps({"actions": [{"action_type": "workspace_write",
                                    "target": "landing.html|<html><body><div>1</div><div>2</div><div>3</div></body></html>"}]})
    llm = Llm(PAGE)
    out = cw.upgrade_reply(tiny, "make a Nike page with navbar banner and footer", llm=llm)
    _, target = target_of(out)
    check("a three-box page from the turn's reply is replaced by the generated one",
          len(llm.calls) == 1 and "<footer>" in target and "<div>1</div>" not in target, target[:120])
    off_spec = ('{"actions":[{"action_type":"workspace_patch","target":"nike_showcase.html","content":"<!DOCTYPE html>\\n<html')
    info = cw.find_file_action(off_spec)
    check("the off-spec {target, content} shape is recognised too",
          bool(info) and info["path"] == "nike_showcase.html" and info["action_type"] == "workspace_patch", str(info))


def t_update_is_a_full_replacement_not_an_append():
    root = Path(tempfile.mkdtemp())
    script = root / "script.py"
    script.write_text("print(2+2)\n", encoding="utf-8")
    real = cw.read_existing
    cw.read_existing = lambda p: script.read_text(encoding="utf-8") if p.endswith("script.py") else None
    try:
        # verbatim: what the model emitted for "add a script what will be 3 + 1"
        patch = json.dumps({"actions": [{"action_type": "workspace_patch",
                                         "target": "F:\\work\\script.py|print(2+2)|print(2+2)\nprint(3+1)"}]})
        llm = Llm("print(3+1)\n")
        out = cw.upgrade_reply(patch, "update the file with 3 + 1", llm=llm)
        atype, target = target_of(out)
        check("an append-shaped patch becomes a full-file workspace_write",
              atype == "workspace_write" and target == "F:\\work\\script.py|print(3+1)\n", repr(target))
        user = llm.calls[0]["messages"][1]["content"]
        check("the coding call is given the CURRENT file", "print(2+2)" in user and "CURRENT CONTENTS" in user)
        check("...and told to return the whole new file", "complete new contents" in user)

        over = json.dumps({"actions": [{"action_type": "workspace_write", "target": "script.py|print(9)"}]})
        llm = Llm("print(3+1)\n")
        cw.upgrade_reply(over, "change it to 3 + 1", llm=llm)
        check("overwriting an existing code file is routed through the coding call too", len(llm.calls) == 1)

        rename = json.dumps({"actions": [{"action_type": "workspace_patch",
                                          "target": "script.py|print(2+2)|print(4)"}]})
        llm = Llm("x")
        out = cw.upgrade_reply(rename, "change 2+2 to 4", llm=llm)
        check("a genuine surgical patch is left exactly as the model wrote it",
              out == rename and not llm.calls)
    finally:
        cw.read_existing = real


def t_things_that_are_left_alone():
    llm = Llm(PAGE)
    for reply, why in (
            ("A black hole is a region of spacetime, Sir.", "plain prose"),
            (json.dumps({"actions": [{"action_type": "native_app_launcher", "target": "Notepad"}]}), "not a file action"),
            (json.dumps({"actions": [{"action_type": "workspace_write", "target": "notes.txt|buy milk"}]}), "not a code file"),
            (json.dumps({"actions": [{"action_type": "workspace_write", "target": "new_tool.py|print('hi')"}]}),
             "a new script the turn already wrote in full")):
        check(f"left alone: {why}", cw.upgrade_reply(reply, "do it", llm=llm) == reply)
    check("...and none of them cost a coding call", not llm.calls, str(len(llm.calls)))


def t_fail_safe():
    tiny = json.dumps({"actions": [{"action_type": "workspace_write", "target": "a.html|<html><body>x</body></html>"}]})

    def boom(kw):
        raise TimeoutError("provider timed out")

    for reply, why in ((boom, "the coding call raising"),
                       ("", "an empty answer"),
                       ('{"actions":[{"action_type":"web_search","target":"x"}]}', "an action payload instead of a file"),
                       ("<!DOCTYPE html><html><body>cut off here", "an HTML document with no </html>"),
                       ("My reasoning core is unreachable at the moment, Sir — every AI provider is offline.",
                        "every provider being down")):
        out = cw.upgrade_reply(tiny, "make a page", llm=Llm(reply))
        check(f"fail-safe on {why}: the original reply survives", out == tiny, out[:80])
    fenced = "```html\n" + PAGE + "```"
    _, target = target_of(cw.upgrade_reply(tiny, "make a page", llm=Llm(fenced)))
    check("a fenced answer is unwrapped, not written with its fence", "```" not in target and "</html>" in target)

    saved = os.environ.get("JARVIS_CODE_WRITER")
    os.environ["JARVIS_CODE_WRITER"] = "0"
    try:
        llm = Llm(PAGE)
        check("JARVIS_CODE_WRITER=0 switches it off",
              cw.upgrade_reply(tiny, "make a page", llm=llm) == tiny and not llm.calls)
    finally:
        if saved is None:
            os.environ.pop("JARVIS_CODE_WRITER", None)
        else:
            os.environ["JARVIS_CODE_WRITER"] = saved


def t_survives_the_write_path():
    """ActionEngine._workspace_write turns a literal backslash-n into a newline.
    A JS string escape in the generated page must come out meaning the same."""
    page = PAGE.replace("const io", 'const msg = "a\\nb"; const io')
    tiny = json.dumps({"actions": [{"action_type": "workspace_write", "target": "a.html|x"}]})
    _, target = target_of(cw.upgrade_reply(tiny, "make a page", llm=Llm(page)))
    written = target.split("|", 1)[1].replace("\\n", "\n").replace("\\t", "\t")   # what the engine does
    check("a JS newline escape is not turned into a raw line break inside the string",
          'const msg = "a\\u000ab";' in written, written[written.find("const msg"):][:40])
    check("the page's own line structure is intact", written.count("\n") == page.count("\n"))


def t_update_that_file_means_the_file_just_written():
    """Live 2026-11-15: created Documents/nike_shoes.html, then 'update that file'
    came back as a bare nike_shoes.html and resolved to an old stub in F:/work."""
    cw._recent.clear()
    seen = []
    real = cw.read_existing
    cw.read_existing = lambda p: (seen.append(p) or None)
    try:
        first = json.dumps({"actions": [{"action_type": "workspace_write",
                                         "target": "Documents/nike_shoes.html|<html></html>"}]})
        cw.upgrade_reply(first, "create a Nike page", llm=Llm(PAGE))
        bare = json.dumps({"actions": [{"action_type": "workspace_write",
                                        "target": "nike_shoes.html|<html></html>"}]})
        out = cw.upgrade_reply(bare, "update that file to add testimonials", llm=Llm(PAGE))
        _, target = target_of(out)
        check("a bare file name goes back to where it was just written",
              target.startswith("Documents/nike_shoes.html|"), target[:60])
        check("...and THAT file is the one read as the current contents",
              seen[-1] == "Documents/nike_shoes.html", str(seen))
        other = json.dumps({"actions": [{"action_type": "workspace_write",
                                         "target": "F:/work/nike_shoes.html|<html></html>"}]})
        _, target = target_of(cw.upgrade_reply(other, "write it in f work", llm=Llm(PAGE)))
        check("an explicit path is never redirected", target.startswith("F:/work/nike_shoes.html|"), target[:60])
    finally:
        cw.read_existing = real
        cw._recent.clear()


def t_wired_into_every_reply_path():
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "brain.py"), encoding="utf-8").read()
    check("brain.py routes replies through the code writer on all three paths "
          "(process_command, process_stream, process_command_stream)",
          src.count("_code_writer.upgrade_reply(") == 3, str(src.count("_code_writer.upgrade_reply(")))
    check("...using the brain's own model call, so a stubbed model stubs it too",
          src.count("user_text, llm=universal_llm_call)") == 3)


if __name__ == "__main__":
    print("code writer harness")
    for fn in (t_truncated_web_page_is_rescued, t_web_page_always_goes_through_the_coding_call,
               t_update_is_a_full_replacement_not_an_append, t_things_that_are_left_alone,
               t_fail_safe, t_survives_the_write_path,
               t_update_that_file_means_the_file_just_written, t_wired_into_every_reply_path):
        fn()
    print("-" * 60)
    print(f"{passed} passed, {total - passed} failed")
    sys.exit(0 if passed == total else 1)
