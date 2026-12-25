"""test_speech_sanitizer.py -- code and markup are never read aloud.

Run: venv\\Scripts\\python.exe test_speech_sanitizer.py
"""
import modules.utf8_stdout  # noqa: F401  -- must be first
import sys

from modules import speech_sanitizer as ss

passed = 0
total = 0
C = ss.CONFIRMATION


def check(name, cond, detail=""):
    global passed, total
    total += 1
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")


NIKE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Nike Shoes Showcase</title>
<style>
:root{--bg:#111;--text:#eee;--accent:#ff3a3a;}
body{margin:0;font-family:system-ui}
</style>
</head>
<body>
<nav><a href="#">Home</a></nav>
<div class="gallery"><img src="a.jpg" alt="x"></div>
<script>document.querySelectorAll('a').forEach(a => { a.onclick = () => 1; });</script>
</body>
</html>"""


def has_markup(s):
    return any(t in s for t in ("<", ">", "{", "}", "```", "DOCTYPE", "action_type"))


def t_prose_is_untouched():
    for s in ("Good evening, Sir.",
              "The temperature is 31 degrees; humidity is high.",
              "Five is less than seven, Sir, and 3 < 5 as well.",
              "I love this <3",
              "A black hole is a region of spacetime where gravity is so strong that "
              "nothing, not even light, can escape it."):
        check(f"prose unchanged: {s[:40]!r}", ss.sanitize_spoken(s) == s, ss.sanitize_spoken(s))
    check("empty stays empty", ss.sanitize_spoken("") == "")


def t_a_list_with_semicolons_is_prose():
    """WP-4.8 run 222558: he was asked for the files on the Desktop, and said that he
    had generated the code (desk-20261225-222558.log:1013)."""
    for s in ("You have twelve items on your Desktop, Sir: a.lnk; b.lnk; c.lnk; d.lnk; e.lnk.",
              "On your Desktop, Sir: Chrome.lnk; Report (1).docx; photo(2).png; notes - copy.txt; "
              "My Folder; budget_2026.xlsx; and desktop.ini.",
              "New folder(1); New folder(2); New folder(3); New folder(4); New folder(5).",
              "Your files, Sir:\na.lnk;\nb.lnk;\nc.lnk;\nd.lnk;\ne.lnk.",
              "Mousumi at nine; the bank at eleven; lunch at one; the dentist at four; and the gym at six.",
              "The sky was clear; the sea was calm; the wind had dropped; the crew slept; nobody spoke."):
        check(f"whole line: {s[:44]!r}", ss.sanitize_spoken(s) == s, ss.sanitize_spoken(s))
        check(f"streamed:   {s[:44]!r}", ss.StreamSanitizer().feed(s) == s, ss.StreamSanitizer().feed(s))
        check(f"not code:   {s[:44]!r}", not ss.looks_like_code(s))


def t_code_without_a_fence_is_still_code():
    for name, code in (
            ("javascript", "const a = 1; let b = 2; run(a); run(b); console.log(a + b);"),
            ("statements", "x = 1; y = 2; z = x + y; total = z; done = 1;"),
            ("calls", "init(); load(); draw(); run(); stop();"),
            ("prints", 'print("a"); print("b"); print("c"); print("d");'),
            ("css rules", "body { margin: 0; color: red; }\nh1 { color: blue; font-size: 2em; }"),
            ("css lines", "margin: 0;\npadding: 4px;\ncolor: red;\nborder: none;\n"),
            ("sql", "SELECT a FROM b; DELETE FROM c; DROP TABLE d; COMMIT;"),
            ("java", "public void run() {\n  int a = 1;\n  int b = 2;\n  go(a, b);\n}\n")):
        said = ss.sanitize_spoken(code)
        check(f"{name}: only the confirmation is spoken", said == C, said)
        check(f"{name}: streamed too", ss.StreamSanitizer().feed(code) == C, ss.StreamSanitizer().feed(code))
    said = ss.sanitize_spoken("Here is the loop, Sir.\nfor (let i = 0; i < 3; i++) {\n  go(i);\n  stop();\n}")
    check("prose before bare code survives", said == f"Here is the loop, Sir. {C}", said)


def t_fenced_block():
    # verbatim shape of the 03:50 turn
    said = ss.sanitize_spoken(
        "Here's the HTML, Sir:\n\n```html\n" + NIKE + "\n```\n\n"
        "Ready to save it, Sir — just let me know the desired location.")
    check("fenced html: no markup left", not has_markup(said), said)
    check("fenced html: trailing prose kept", "Ready to save it" in said, said)
    check("fenced html: confirmation added", said.endswith(C), said)
    said = ss.sanitize_spoken("```python\nprint(2+2)\n```")
    check("only a fence -> just the confirmation", said == C, said)
    said = ss.sanitize_spoken("Here you go:\n```js\nconst a = 1;\nfunction f() { return a; }")
    check("unterminated fence runs to the end", said == C, said)


def t_raw_html():
    check("whole document -> confirmation", ss.sanitize_spoken(NIKE) == C, ss.sanitize_spoken(NIKE))
    said = ss.sanitize_spoken("Done. <style>body{margin:0}</style> <script>alert(1)</script>")
    check("style/script blocks removed", said == f"Done. {C}", said)
    said = ss.sanitize_spoken("<div class=\"a\"><p>Hello</p><p>World</p></div>")
    check("div block removed", said == C, said)
    said = ss.sanitize_spoken("<h1>You Know Never</h1><img src=\"x.png\" alt=\"Nike\"><p>Stay Ahead</p>")
    check("more than 3 tags -> no markup spoken", not has_markup(said) and C in said, said)
    said = ss.sanitize_spoken("Use the <b>bold</b> tag, Sir.")
    check("a stray tag is dropped, its words kept",
          "<" not in said and "bold" in said and said.startswith("Use the"), said)


def t_action_payload():
    # verbatim prefix of what was spoken at 03:33
    payload = ('{"actions":[{"action_type":"workspace_write","target":"F:/work/nike_shoes.html|'
               '<!DOCTYPE html>\\n<html lang=\\"en\\">\\n<head>\\n<meta charset=\\"UTF-8\\">\\n<meta name')
    check("truncated action json -> confirmation", ss.sanitize_spoken(payload) == C,
          ss.sanitize_spoken(payload))
    said = ss.sanitize_spoken('On it, Sir. {"actions":[{"action_type":"web_search","target":"x"}]}')
    check("prose before a payload survives", said == f"On it, Sir. {C}", said)


def t_code_braces():
    code = "function add(a, b) { return a + b; }\nconst x = add(2, 2);\nconsole.log(x);"
    check("bare code -> confirmation", ss.sanitize_spoken(code) == C, ss.sanitize_spoken(code))
    css = ".nav { display:flex; } .hero { height:100vh; } footer { padding:1rem; }"
    check("bare css -> confirmation", ss.sanitize_spoken(css) == C, ss.sanitize_spoken(css))
    check("looks_like_code agrees", ss.looks_like_code(code) and ss.looks_like_code(NIKE)
          and not ss.looks_like_code("Good evening, Sir."))


def t_stream():
    st = ss.StreamSanitizer()
    parts = ["Here's the HTML, Sir:", "```html <!DOCTYPE html> <html lang=\"en\">",
             "<head> <style> body { margin: 0; }", "</style> </head> <body> <nav>Home</nav>",
             "</body> </html> ```", "Ready to save it, Sir."]
    out = [st.feed(p) for p in parts]
    spoken = " ".join(o for o in out if o)
    check("stream: no markup spoken", not has_markup(spoken), spoken)
    check("stream: confirmation said exactly once", spoken.count(C) == 1, spoken)
    check("stream: prose after the fence resumes", out[-1] == "Ready to save it, Sir.", out)

    st = ss.StreamSanitizer()
    out = [st.feed(p) for p in ['{"actions":[{"action_type":"workspace_write","target":"a.html|<!DOCTYPE html>',
                                '<html> <body> Hello.', 'World. </body> </html>"}]}']]
    spoken = " ".join(o for o in out if o)
    check("stream: an action payload is one confirmation", spoken == C, spoken)

    st = ss.StreamSanitizer()
    out = [st.feed(p) for p in ["A black hole bends light.", "Nothing escapes it, Sir."]]
    check("stream: prose passes through untouched",
          out == ["A black hole bends light.", "Nothing escapes it, Sir."], out)


if __name__ == "__main__":
    print("speech sanitizer harness")
    for fn in (t_prose_is_untouched, t_a_list_with_semicolons_is_prose,
               t_code_without_a_fence_is_still_code, t_fenced_block, t_raw_html, t_action_payload,
               t_code_braces, t_stream):
        fn()
    print("-" * 60)
    print(f"{passed} passed, {total - passed} failed")
    sys.exit(0 if passed == total else 1)
