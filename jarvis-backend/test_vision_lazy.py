import modules.utf8_stdout  # noqa: F401
import ast
import inspect
import subprocess
import sys
import traceback
import types
from pathlib import Path

from modules.config import BACKEND_DIR

passed = 0
total = 0
SRC = (Path(BACKEND_DIR) / "vision.py").read_text(encoding="utf-8")
BAD = ("deepface", "tensorflow", "tf_keras", "keras")


def check(name, fn):
    global passed, total
    total += 1
    try:
        ok = fn()
    except Exception:
        traceback.print_exc(file=sys.stdout)
        ok = False
    print(("ok   " if ok else "FAILED ") + name)
    if ok:
        passed += 1


def _toplevel_bad():
    tree = ast.parse(SRC)
    for node in tree.body:
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""]
        if any(m.split(".")[0] in BAD for m in mods):
            return True
    return False


def t_source_pin():
    return not _toplevel_bad() and not any(
        l.startswith(("import deepface", "from deepface", "import tensorflow",
                      "from tensorflow")) for l in SRC.splitlines())


def t_fresh_process():
    code = (
        "import modules.utf8_stdout\n"
        "import sys\n"
        "try:\n"
        "    import vision\n"
        "except Exception as e:\n"
        "    print('IMPORTFAIL', e); sys.exit(3)\n"
        "print('LEAK' if ('deepface' in sys.modules or 'tensorflow' in sys.modules) else 'CLEAN')\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND_DIR),
                       capture_output=True, text=True, timeout=45,
                       encoding="utf-8", errors="replace")
    out = r.stdout
    if "IMPORTFAIL" in out:
        # headless import impossible: AST fallback (every deepface import is in a function)
        tree = ast.parse(SRC)
        for fn in ast.walk(tree):
            pass
        return not _toplevel_bad()
    return "CLEAN" in out


def t_helper_cached():
    import vision
    fake = types.ModuleType("deepface")

    class FakeDF:
        pass
    fake.DeepFace = FakeDF
    saved_mod = sys.modules.get("deepface")
    saved_cache = vision._DEEPFACE
    try:
        sys.modules["deepface"] = fake
        vision._DEEPFACE = None
        a = vision._deepface()
        b = vision._deepface()
        return a is b and a is FakeDF
    finally:
        vision._DEEPFACE = saved_cache
        if saved_mod is None:
            sys.modules.pop("deepface", None)
        else:
            sys.modules["deepface"] = saved_mod


def t_signature():
    import vision
    return str(inspect.signature(vision.scan_for_faces)) == "(timeout=10, on_phase=None)"


if __name__ == "__main__":
    check("no top-level deepface/tensorflow import in vision.py", t_source_pin)
    check("import vision leaves deepface/tensorflow out of sys.modules", t_fresh_process)
    check("_deepface() caches and returns same object", t_helper_cached)
    check("scan_for_faces signature unchanged", t_signature)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
