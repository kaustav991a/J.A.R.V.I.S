import modules.utf8_stdout  # noqa: F401
import inspect
import io
import subprocess
import sys
import tokenize
import traceback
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


def _code_without_comments() -> str:
    """vision.py source with COMMENT tokens removed (docstrings/strings kept)."""
    keep = []
    for tok in tokenize.generate_tokens(io.StringIO(SRC).readline):
        if tok.type != tokenize.COMMENT:
            keep.append(tok.string)
    return "\n".join(keep).lower()


def t_source_pin():
    code = _code_without_comments()
    return not any(b in code for b in BAD) and "_deepface" not in code


def t_history_comment():
    low = SRC.lower()
    return "onnx" in low and "2026-11-14" in low and "sign-off" in low


def t_fresh_process():
    code = (
        "import modules.utf8_stdout\n"
        "import sys\n"
        "try:\n"
        "    import vision\n"
        "except Exception as e:\n"
        "    print('IMPORTFAIL', e); sys.exit(3)\n"
        "bad = [m for m in ('deepface', 'tensorflow', 'tf_keras', 'keras',\n"
        "                   'numpy', 'onnxruntime', 'modules.face_gate')\n"
        "       if m in sys.modules]\n"
        "print('LEAK ' + ','.join(bad) if bad else 'CLEAN')\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND_DIR),
                       capture_output=True, text=True, timeout=45,
                       encoding="utf-8", errors="replace")
    out = r.stdout
    if "IMPORTFAIL" in out:
        print(out)
        return False
    # numpy may arrive via cv2 itself; only the heavy face stacks are pinned hard
    leak = [l for l in out.splitlines() if l.startswith("LEAK")]
    if leak:
        names = leak[0][5:].split(",")
        return not any(n in ("deepface", "tensorflow", "tf_keras", "keras",
                             "modules.face_gate") for n in names)
    return "CLEAN" in out


def t_signature():
    import vision
    return str(inspect.signature(vision.scan_for_faces)) == "(timeout=10, on_phase=None)"


def t_no_disk_write_in_scan():
    import vision
    body = inspect.getsource(vision.scan_for_faces)
    code = _code_without_comments()
    return not any(s in body for s in ("tempfile", "imwrite", "temp_face", ".jpg"))\
        and "tempfile" not in code and "imwrite" not in code


def t_helper_gone():
    import vision
    return not hasattr(vision, "_deepface") and not hasattr(vision, "_DEEPFACE")


if __name__ == "__main__":
    check("no deepface/tensorflow reference in vision.py (comments excluded)", t_source_pin)
    check("HISTORY comment records the 2026-11-14 ONNX move + sign-off", t_history_comment)
    check("import vision leaves deepface/tensorflow/face_gate out of sys.modules", t_fresh_process)
    check("scan_for_faces signature unchanged", t_signature)
    check("no tempfile/imwrite in the scan path or module", t_no_disk_write_in_scan)
    check("_deepface helper removed", t_helper_gone)
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
