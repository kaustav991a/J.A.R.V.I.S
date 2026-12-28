"""Harness: the four fixes after the 2026-11-15 desk session.

1. The lock overlay's panic keys must work with ANOTHER window holding keyboard
   focus. tk bindings cannot: the terminal kept focus behind the overlay and
   swallowed Ctrl+Alt+Shift+U and the admin code ("UUUU...adminoverride" appeared
   in the terminal), so he had to Alt+F4 the terminal. GetAsyncKeyState reads the
   physical keyboard, so the overlay polls it.
2. A dictated file name ("SOP underscore HTML underscore SCSS underscore JS MD")
   must reach the file, and the file's contents must reach the coding call.
3. "can you see me" must take ONE frame from the shared bus - no continuous
   ambient vision needed.

No network, no camera, no Windows keyboard: everything is injected or stubbed.
"""
import modules.utf8_stdout  # noqa: F401  -- must be first

import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_checks = 0
_fails: list[str] = []


def check(cond, label):
    global _checks
    _checks += 1
    if not cond:
        _fails.append(label)
        print(f"FAIL  {label}")


# ── 1 · global hardware bailout ────────────────────────────────────────────

def _keys(*down):
    held = set(down)
    return lambda vk: 0x8000 if vk in held else 0


def test_chord_closes_the_overlay_without_focus():
    import lock_overlay as lo
    b = lo.HardwareBailout(_keys(lo.VK_CONTROL, lo.VK_MENU, lo.VK_SHIFT, lo.VK_U))
    check(b.poll() == "chord", "Ctrl+Alt+Shift+U read from the physical keyboard closes it")


def test_a_partial_chord_does_not():
    import lock_overlay as lo
    for missing in (lo.VK_CONTROL, lo.VK_MENU, lo.VK_SHIFT, lo.VK_U):
        down = [v for v in (lo.VK_CONTROL, lo.VK_MENU, lo.VK_SHIFT, lo.VK_U) if v != missing]
        check(lo.HardwareBailout(_keys(*down)).poll() is None,
              f"three of four keys (no {missing:#x}) is not the chord")


def test_esc_hold_needs_the_full_hold_and_resets_on_release():
    import lock_overlay as lo
    now = {"t": 100.0}
    held = {"esc": True}
    b = lo.HardwareBailout(lambda vk: 0x8000 if (vk == lo.VK_ESCAPE and held["esc"]) else 0,
                           hold_s=1.5, clock=lambda: now["t"])
    check(b.poll() is None, "Esc just pressed: not yet")
    now["t"] += 1.0
    check(b.poll() is None, "Esc held 1.0 s of 1.5 s: not yet")
    held["esc"] = False
    now["t"] += 0.1
    check(b.poll() is None, "released")
    held["esc"] = True
    now["t"] += 1.0
    check(b.poll() is None, "pressed again: the hold timer started over")
    now["t"] += 1.5
    check(b.poll() == "esc-hold", "held 1.5 s continuously: closes")


def test_a_broken_state_source_never_closes_or_crashes():
    import lock_overlay as lo

    def boom(_vk):
        raise OSError("no keyboard")
    check(lo.HardwareBailout(boom).poll() is None, "an unreadable keyboard is not a bailout")


def test_the_overlay_actually_polls_and_takes_the_foreground():
    src = (HERE / "lock_overlay.py").read_text(encoding="utf-8")
    check("GetAsyncKeyState" in src, "it reads the physical key state")
    check("threading.Thread(target=watch_bailout" in src,
          "the poll starts with the overlay, on its own thread (test_lockdown_exits pins why)")
    check("SetForegroundWindow" in src and "AttachThreadInput" in src,
          "it takes OS keyboard focus, so blind-typed keys land on it and not a terminal")
    check("Esc" in src and "hold Esc" in src, "the Esc exit is named on the screen")


# ── 2 · spoken file names reach files, and files reach the coding call ──────

SPOKEN = ("read SOP underscore HTML underscore SCSS underscore JS MD in the work folder "
          "and update the Nike HTML according to it")
SOP = "# SOP\nRules: BEM class names. One <section> per block. Tokens in :root.\n"


def _workspace():
    """A temp tree standing in for F:\\work and Documents; roots patched in."""
    from modules import workspace_agent as wa
    tmp = Path(tempfile.mkdtemp(prefix="jarvis_desk_"))
    work, docs = tmp / "work", tmp / "Documents"
    work.mkdir()
    docs.mkdir()
    (work / "SOP_HTML_SCSS_JS.md").write_text(SOP, encoding="utf-8")
    (work / "nike_shoes.html").write_text("<html>stub</html>", encoding="utf-8")
    (docs / "nike_shoes.html").write_text("<html><body>the real page</body></html>", encoding="utf-8")
    old = list(wa.WORKSPACE_ROOTS)
    wa.WORKSPACE_ROOTS[:] = [work.resolve(), docs.resolve()]
    return wa, work.resolve(), docs.resolve(), old


def test_dictation_becomes_a_file_name():
    from modules import spoken_path as sp
    check(sp.names_in(SPOKEN) == ["SOP_HTML_SCSS_JS.md"], str(sp.names_in(SPOKEN)))
    check(sp.names_in("make it up-to-date and version 3.5 please") == [],
          "hyphenated words and version numbers are not file names")
    check(sp.names_in("open notes.md") == ["notes.md"], "an explicit extension is a file name")


def test_garbled_dictation_still_names_the_file():
    """The two transcripts from the 2026-11-16 desk run, verbatim."""
    from modules import spoken_path as sp
    a = sp.names_in("yeah read SOP underscore HTML underscore status underscore JS MD in the work "
                    "folder and update the Nike HTML according to it")
    check(a == ["SOP_HTML_status_JS.md"], str(a))
    b = sp.names_in("read SOP underscore HTML CSS JS MD and rewrite the Nike HTML according to it")
    check([x.lower() for x in b] == ["sop_html_css_js.md"],
          f"dropped underscores are restored from the file-type words ({b})")


def test_a_mangled_name_still_reaches_the_real_file_and_the_prompt():
    wa, work, docs, old = _workspace()
    try:
        from modules import code_writer as cw
        for said in ("yeah read SOP underscore HTML underscore status underscore JS MD in the work folder "
                     "and update the Nike HTML according to it",
                     "read SOP underscore HTML CSS JS MD and rewrite the Nike HTML according to it"):
            block = cw.reference_block(said)
            check("BEM class names" in block and "never ask him to paste" in block,
                  f"the SOP is read into the prompt BEFORE the model answers ({said[:30]!r})")
        check(cw.reference_block("update the nike page with a bigger hero") == "",
              "no document named, nothing injected")
    finally:
        wa.WORKSPACE_ROOTS[:] = old


# desk-20261116-000001.log:461, verbatim.
SAID_461 = "read SOP underscore HTML CSS JS MD and rewrite the Nike HTML according to it"
REAL_SOP_CHARS = 28_528        # F:\work\SOP_HTML_SCSS_JS.md, measured 2026-12-19


def test_a_long_reference_says_it_was_cut_and_by_how_much():
    """The real SOP is 28,528 chars and the prompt preview held 12,000 of them with
    no mark: the model picked the target file from 42% of the spec and could not
    know there was more."""
    wa, work, docs, old = _workspace()
    try:
        from modules import code_writer as cw
        body = SOP + "".join(f"Rule {i}: keep the grid at 12 columns.\n" for i in range(2000))
        body = (body[:REAL_SOP_CHARS - 20] + "\nTAIL-RULE-LAST-ONE\n")[:REAL_SOP_CHARS]
        check(len(body) == REAL_SOP_CHARS, f"fixture is the real size ({len(body)})")
        (work / "SOP_HTML_SCSS_JS.md").write_text(body, encoding="utf-8")
        block = cw.reference_block(SAID_461)
        n = getattr(cw, "REF_PREVIEW_CHARS", 12_000)
        check("BEM class names" in block, "the head of the SOP is in the prompt")
        check(f"first {n} of {REAL_SOP_CHARS} chars" in block,
              f"the cut is stated with both counts (first {n} of {REAL_SOP_CHARS})")
        check("the coding call receives the full document" in block,
              "...and says where the rest goes")
        check(len(block) < REAL_SOP_CHARS, "the preview is still a preview, not the whole file")
        (work / "SOP_HTML_SCSS_JS.md").write_text(SOP, encoding="utf-8")
        short = cw.reference_block(SAID_461)
        check("BEM class names" in short and "chars; the coding call" not in short,
              "a document that fits is not marked as cut")
    finally:
        wa.WORKSPACE_ROOTS[:] = old


def test_the_prompt_builder_carries_the_named_document():
    """The wiring, not the helper: what the model is actually sent for the :461
    sentence has the document in it."""
    wa, work, docs, old = _workspace()
    try:
        import brain
        prompt = brain.build_dynamic_prompt(
            {"module": "CODER", "emotion": "CASUAL", "brevity_mode": False},
            "KAUSTAV", "", "", "12:00 AM", "night", "CLEARED. Normal operations.",
            "", "", "", include_actions=False, user_text=SAID_461)
        check("DOCUMENTS HE NAMED" in prompt, "the named-document block is in the system prompt")
        check("BEM class names" in prompt, "...with the SOP's text in it")
        plain = brain.build_dynamic_prompt(
            {"module": "CODER", "emotion": "CASUAL", "brevity_mode": False},
            "KAUSTAV", "", "", "12:00 AM", "night", "CLEARED. Normal operations.",
            "", "", "", include_actions=False, user_text="update the nike page with a bigger hero")
        check("DOCUMENTS HE NAMED" not in plain, "no document named, no block")
    finally:
        wa.WORKSPACE_ROOTS[:] = old


def test_workspace_read_finds_the_dictated_file():
    wa, work, docs, old = _workspace()
    try:
        agent = wa.WorkspaceAgent()
        out = agent.read_file("Downloads/SOP_HTML_scss_JS")           # what actually reached it, 03:44
        check("BEM class names" in out, "the exact lookup misses, the spoken one finds the SOP")
        out = agent.read_file("work/SOP_HTML_scss_JS_MD.yono")        # ...and at 13:02
        check("BEM class names" in out, "'MD' folded in and a '.yono' extension still resolve")
        check(agent.read_file("work/does_not_exist_anywhere.md").startswith("File not found"),
              "a file that is not there is still reported as not found")
    finally:
        wa.WORKSPACE_ROOTS[:] = old


def test_the_sop_reaches_the_coding_call():
    wa, work, docs, old = _workspace()
    try:
        from modules import code_writer as cw
        cw._recent.clear()
        seen = {}

        def llm(**kw):
            seen["messages"] = kw["messages"]
            return "<!DOCTYPE html><html><body>sop-conformant</body></html>"

        nike = str(docs / "nike_shoes.html")
        reply = json.dumps({"actions": [
            {"action_type": "workspace_read", "target": "SOP_HTML_SCSS_JS.md"},
            {"action_type": "workspace_write", "target": f"{nike}|<html></html>"}]})
        out = cw.upgrade_reply(reply, SPOKEN, llm=llm)
        user = seen["messages"][1]["content"]
        check("BEM class names" in user, "the SOP text is in the coding call")
        check("REFERENCE DOCUMENTS" in user and "SOP_HTML_SCSS_JS.md" in user, "and it is labelled as a reference")
        check("the real page" in user, "the page being updated is handed over as CURRENT")
        actions = json.loads(out)["actions"]
        check(actions[-1]["action_type"] == "workspace_write" and actions[-1]["target"].startswith(nike + "|"),
              "the rewrite is written to the file he named")
        check("sop-conformant" in actions[-1]["target"], "with the generated contents")

        # no workspace_read in the reply: his own sentence is enough
        seen.clear()
        reply2 = json.dumps({"actions": [{"action_type": "workspace_write", "target": f"{nike}|<html></html>"}]})
        cw.upgrade_reply(reply2, SPOKEN, llm=llm)
        check("BEM class names" in seen["messages"][1]["content"],
              "a dictated name in the sentence alone pulls the SOP in")

        # a request with no document in it adds nothing
        seen.clear()
        cw.upgrade_reply(reply2, "update the nike page with a bigger hero", llm=llm)
        check("REFERENCE DOCUMENTS" not in seen["messages"][1]["content"],
              "no reference section when nothing was referenced")
    finally:
        wa.WORKSPACE_ROOTS[:] = old


def test_the_file_being_written_is_never_its_own_reference():
    wa, work, docs, old = _workspace()
    try:
        from modules import code_writer as cw
        refs = cw.gather_references("update nike_shoes.html", [], str(docs / "nike_shoes.html"))
        check(refs == [], f"nike_shoes.html is the target, not a reference ({refs})")
    finally:
        wa.WORKSPACE_ROOTS[:] = old


def test_a_bare_name_in_two_roots_means_the_newest():
    wa, work, docs, old = _workspace()
    try:
        from modules import code_writer as cw
        cw._recent.clear()
        os.utime(work / "nike_shoes.html", (time.time() - 3600,) * 2)
        os.utime(docs / "nike_shoes.html", (time.time(),) * 2)
        got = cw._same_file_as_before("nike_shoes.html")
        check(Path(got) == docs / "nike_shoes.html",
              f"bare 'nike_shoes.html' goes to the Documents copy, not the stub ({got})")
        check(cw._same_file_as_before("SOP_HTML_SCSS_JS.md") == "SOP_HTML_SCSS_JS.md",
              "a name in only one root is left alone")
    finally:
        wa.WORKSPACE_ROOTS[:] = old


# ── 3 · one-shot look ──────────────────────────────────────────────────────

def test_look_is_a_governed_advertised_action():
    from governance_manager import GovernanceManager
    from action_engine import ActionEngine
    check(hasattr(ActionEngine, "_look"), "there is a look action")
    check(GovernanceManager().is_known("look"), "governance knows it (unknown = BLOCK)")
    rules = json.loads((HERE / "governance.json").read_text(encoding="utf-8"))["rules"]
    check(rules.get("look") == "AUTO", "AUTO: he asked for it by voice, a prompt he cannot see is a closed door")
    src = (HERE / "brain.py").read_text(encoding="utf-8")
    check(src.count('- "look":') >= 2, "the model's action list(s) name it")
    main_src = (HERE / "main.py").read_text(encoding="utf-8")
    check(main_src.count('"look"') >= 2, "its result is synthesised into speech on both paths")


def test_look_is_decided_without_a_model():
    """Live 2026-11-16: 'can you see me' went to the model as chat -> 'Yes, I can see
    the live image', and 'what am I holding' -> 'unable to identify' x4. Neither took
    a frame."""
    from modules import fast_path
    for said in ("can you see me", "yeah what am I holding", "what am I holding",
                 "Jarvis, do you see me", "look at this", "what's in my hand",
                 "yeah yeah what am I holding", "what do you see"):
        check(fast_path.look_intent(said), f"{said!r} is a look")
    for said in ("what's on my screen", "can you see the error in this code",
                 "why can you see me", "how do I look at a file", "what am I supposed to do today",
                 "look at the calendar for tomorrow", "read my email",
                 "what is this website about", "open the camera"):
        check(not fast_path.look_intent(said), f"{said!r} is NOT a look")
    # 2026-12-19: the phrasing that was still a sentence, and its file/log twins.
    for said in ("tell me what you see", "Jarvis, tell me what you see",
                 "describe what you see"):
        check(fast_path.look_intent(said), f"{said!r} is a look")
    for said in ("tell me what you see in the logs", "what do you see in the logs",
                 "what do you see in this file", "tell me what you see in the terminal output",
                 "what do you see in this traceback"):
        check(not fast_path.look_intent(said), f"{said!r} is NOT a look")

    import brain
    wm_before = list(brain.memory.get_working_memory())
    try:
        out = brain.process_command("can you see me")
        acts = json.loads(out)["actions"]
        check(acts and acts[0]["action_type"] == "look", f"process_command forces the look action ({out[:80]})")
        evs = list(brain.process_command_stream("what am I holding", cancel=__import__("threading").Event()))
        check(evs[0][0] == "action" and json.loads(evs[0][1])["actions"][0]["action_type"] == "look",
              f"the streamed voice door does too ({evs[:1]})")
    finally:
        brain.memory.clear_working_memory() if hasattr(brain.memory, "clear_working_memory") else None


def test_look_uses_one_frame_from_the_bus():
    import threading
    import numpy as np
    from modules import frame_bus, camera_owner, llm_router
    from action_engine import ActionEngine

    asked = {}

    def fake_vision(prompt, img_b64, **kw):
        asked["prompt"], asked["b64"] = prompt, img_b64
        return "A man at a desk holding a red mug."

    real_vision, real_ensure = llm_router.universal_vision_call, camera_owner.ensure
    llm_router.universal_vision_call = fake_vision
    camera_owner.ensure = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not open a camera"))
    try:
        frame_bus.clear()
        frame_bus.publish(np.zeros((480, 640, 3), dtype=np.uint8), source="test-cam")
        # M2A: that one is older than the question. The camera's next picture is used.
        threading.Timer(0.2, lambda: frame_bus.publish(
            np.zeros((480, 640, 3), dtype=np.uint8), source="test-cam")).start()
        out = ActionEngine._look(None, "what am I holding")
        check("red mug" in out and out.startswith("CAMERA VIEW"), out)
        check("what am I holding" in asked["prompt"], "his question is in the vision prompt")
        check(len(asked["b64"]) > 100, "an actual encoded frame was sent")
    finally:
        llm_router.universal_vision_call, camera_owner.ensure = real_vision, real_ensure
        frame_bus.clear()


def test_look_says_so_when_there_is_no_camera():
    from modules import frame_bus, camera_owner
    from action_engine import ActionEngine

    real_ensure, real_err = camera_owner.ensure, camera_owner.last_error
    camera_owner.ensure = lambda *a, **k: False
    camera_owner.last_error = lambda: "no device present"
    try:
        frame_bus.clear()
        out = ActionEngine._look(None, "can you see me")
        check(out.startswith("LOOK FAILED") and "no device present" in out,
              "no camera -> an honest failure the model must relay, never a description")
    finally:
        camera_owner.ensure, camera_owner.last_error = real_ensure, real_err


# ── 5 · "close Chrome" must reach close_app, not the HUD browser panel ───────
# Live desk run 2026-12-20 (desk-20261220-130850.log:388-494): three of four
# "close Chrome" turns became close_browser, which only hides the HUD's own
# browser panel, and JARVIS said "Browser widget closed." while Chrome stayed
# open. The catalogue described close_browser as just target="browser", and
# the one JSON example in the prompt used it.

def _close_lines(text, action):
    return [ln for ln in text.splitlines() if f'"{action}"' in ln]


def test_close_browser_is_described_as_the_hud_panel_only():
    """Every catalogue the model can be sent: the RAG router's table, the
    keyword fallback for a PC_OP turn, and the full catalogue. Read as text
    only - no Chroma, no embedder, nothing leaves the machine."""
    import brain
    from modules import action_router
    router = "\n".join(a[2] for a in action_router.ACTIONS)
    fallback = brain.build_action_catalogue("PC_OP", "close Chrome")
    for name, text in (("action_router.ACTIONS", router),
                       ("the keyword catalogue for 'close Chrome'", fallback),
                       ("ACTION_CATALOGUE", brain.ACTION_CATALOGUE)):
        lines = [ln for ln in _close_lines(text, "close_browser")
                 if not ln.lstrip().startswith("- Example:")]
        check(lines, f"{name}: close_browser is still listed")
        check(all("HUD" in ln and "never Chrome" in ln for ln in lines),
              f"{name}: every close_browser line says HUD panel, never Chrome: {lines}")
        apps = _close_lines(text, "close_app")
        check(apps and all("Chrome" in ln for ln in apps),
              f"{name}: close_app says desktop browsers belong there: {apps}")
    example = [ln for ln in brain.BASE_CORE.splitlines() if ln.lstrip().startswith("- Example:")]
    check(example and not any("close_browser" in ln for ln in example),
          f"the MODE 2 JSON example no longer teaches close_browser: {example}")


class _FakeCollection:
    """Stands in for the persisted Chroma collection the live prompt is read
    from. Holds one document per id, like the real one."""

    def __init__(self, docs):
        self.docs = dict(docs)
        self.rebuilt = False

    def count(self):
        return len(self.docs)

    def get(self, include=None):
        ids = list(self.docs)
        return {"ids": ids, "documents": [self.docs[i] for i in ids]}

    def delete(self, ids):
        for i in ids:
            self.docs.pop(i, None)

    def upsert(self, ids, documents, metadatas):
        self.rebuilt = True
        self.docs.update(zip(ids, documents))


def test_a_reworded_action_reaches_the_persisted_router_index():
    """The live prompt is built from the Chroma index on disk, which was only
    rebuilt when the NUMBER of actions changed. So the reworded close_browser
    line above never reached the model: same count, old text. On 130850 the
    prompt still said target="browser" and nothing else."""
    from modules import action_router as ar
    current = {a[0]: f"{a[0]}. {a[2]} triggers: {a[3]}" for a in ar.ACTIONS}
    stale = dict(current)
    stale["open_calculator"] = "open_calculator. the old wording triggers: x"
    saved = ar._index_ready
    try:
        ar._index_ready = False
        col = _FakeCollection(stale)
        ar._index(col)
        check(col.rebuilt and col.docs == current,
              "same action count, changed wording -> the index is rebuilt")
        ar._index_ready = False
        col = _FakeCollection(current)
        ar._index(col)
        check(not col.rebuilt, "an index already in step is left alone")
    finally:
        ar._index_ready = saved


if __name__ == "__main__":
    tests = sorted(((n, f) for n, f in globals().items()
                    if n.startswith("test_") and callable(f)),
                   key=lambda nf: nf[1].__code__.co_firstlineno)
    for name, fn in tests:
        try:
            fn()
        except Exception:
            _fails.append(name)
            print(f"FAIL  {name} raised")
            traceback.print_exc()
    print(f"\n{_checks - len(_fails)}/{_checks} passed.")
    sys.exit(1 if _fails else 0)
