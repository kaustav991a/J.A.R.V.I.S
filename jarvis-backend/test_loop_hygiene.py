"""WP-1.8 harness: loop hygiene (verified bugs).

Pins: stt_route cloud timeout actually returns on time; main.py has no blocking
`.join(` in async bodies, no use-before-local-import shadowing, `global_speak`
keeps its task, and the stream producers honour a stop flag.
"""
import modules.utf8_stdout  # noqa: F401

import ast
import os
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN_PY = os.path.join(HERE, "main.py")
STT_PY = os.path.join(HERE, "modules", "stt_route.py")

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


def group(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        check(f"{fn.__name__} raised", False, "\n" + traceback.format_exc())


# ---------------------------------------------------------------- AST helpers
def _walk_own(node):
    """Yield descendants of a function without entering nested defs/lambdas."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(n))


def _receiver_ok(recv):
    if isinstance(recv, ast.Constant) and isinstance(recv.value, str):
        return True
    if isinstance(recv, ast.Attribute) and recv.attr == "path":
        return True
    if isinstance(recv, ast.Name) and recv.id == "path":
        return True
    return False


def blocking_joins(tree):
    """(func, lineno) for non-str `.join(` calls directly inside async defs."""
    bad = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        for n in _walk_own(fn):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "join" and not _receiver_ok(n.func.value)):
                bad.append((fn.name, n.lineno))
    return bad


def _bound_names(imp):
    out = []
    for a in imp.names:
        if isinstance(imp, ast.Import):
            out.append((a.asname or a.name).split(".")[0])
        else:
            out.append(a.asname or a.name)
    return out


def shadowed_imports(tree):
    """(func, name, use_line, import_line): name used before an in-function import of it."""
    bad = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        own = list(_walk_own(fn))
        imports = {}
        for n in own:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for nm in _bound_names(n):
                    imports[nm] = min(imports.get(nm, 10 ** 9), n.lineno)
        for n in own:
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                il = imports.get(n.id)
                if il is not None and n.lineno < il:
                    bad.append((fn.name, n.id, n.lineno, il))
    return bad


def _find_func(tree, name):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            yield n


# ---------------------------------------------------------------- stt groups
try:
    import speech_recognition as sr
    from modules import stt_route
    _IMPORT_ERR = ""
except Exception as _e:  # noqa: BLE001
    sr = None
    stt_route = None
    _IMPORT_ERR = f"{type(_e).__name__}: {_e}"

RELEASE = threading.Event()


class _Audio:
    sample_rate = 16000

    def get_raw_data(self):
        return b""


class _Rec:
    operation_timeout = None

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.calls = 0

    def recognize_google(self, audio, language="en-US"):
        self.calls += 1
        return self.behaviour()


def g_import():
    check("stt_route imports (speech_recognition present)", stt_route is not None, _IMPORT_ERR)


def g_stt_timeout():
    if stt_route is None:
        check("stt timeout (needs import)", False, _IMPORT_ERR)
        return
    orig = stt_route._local_transcribe
    stt_route._local_transcribe = lambda audio: "local text"
    try:
        rec = _Rec(lambda: (RELEASE.wait(), "late")[1])
        t0 = time.monotonic()
        res = stt_route.transcribe(rec, _Audio(), cloud_timeout=1)
        dt = time.monotonic() - t0
        check("timeout returns local fallback", res == ("local text", "local"), repr(res))
        check("timeout returns in < 1.5 s (no wait on hung call)", dt < 1.5, f"{dt:.2f}s")
        check("operation_timeout set on recognizer", rec.operation_timeout == 1,
              repr(rec.operation_timeout))
    finally:
        stt_route._local_transcribe = orig
        RELEASE.set()


def g_stt_branches():
    if stt_route is None:
        check("stt branches (needs import)", False, _IMPORT_ERR)
        return
    orig = stt_route._local_transcribe
    local_calls = []

    def fake_local(audio):
        local_calls.append(1)
        return "local text"

    stt_route._local_transcribe = fake_local
    try:
        def unknown():
            raise sr.UnknownValueError()

        def reqerr():
            raise sr.RequestError("down")

        r = stt_route.transcribe(_Rec(unknown), _Audio(), cloud_timeout=2)
        check("UnknownValueError -> ('', 'cloud')", r == ("", "cloud"), repr(r))
        check("UnknownValueError does not call local", not local_calls)

        r = stt_route.transcribe(_Rec(reqerr), _Audio(), cloud_timeout=2)
        check("RequestError -> local", r == ("local text", "local") and len(local_calls) == 1, repr(r))

        local_calls.clear()
        r = stt_route.transcribe(_Rec(lambda: "  hello  "), _Audio(), cloud_timeout=2)
        check("success returns stripped text, cloud", r == ("hello", "cloud") and not local_calls, repr(r))
    finally:
        stt_route._local_transcribe = orig


# ---------------------------------------------------------------- AST groups
def _load_main():
    with open(MAIN_PY, encoding="utf-8") as f:
        return ast.parse(f.read())


def g_joins():
    bad = blocking_joins(_load_main())
    check("main.py: no blocking .join( in async bodies", not bad, repr(bad))
    neg = ast.parse(
        "import threading\n"
        "async def f():\n"
        "    t = threading.Thread()\n"
        "    t.join(timeout=3.0)\n"
    )
    check("negative control: t.join(timeout=3.0) is caught", len(blocking_joins(neg)) == 1)
    ok = ast.parse(
        "import os\n"
        "async def f(x):\n"
        "    a = ' '.join(x)\n"
        "    b = os.path.join('a', 'b')\n"
        "    def inner(t):\n"
        "        t.join()\n"
        "    return await asyncio.to_thread(t.join, 3.0)\n"
    )
    check("control: str/os.path joins and nested sync def pass", not blocking_joins(ok))


def g_shadow():
    tree = _load_main()
    bad = shadowed_imports(tree)
    check("main.py: no use-before-local-import in any function", not bad, repr(bad))
    lifespans = list(_find_func(tree, "lifespan"))
    has_imp = any(
        isinstance(n, ast.Import) and any(a.name == "threading" for a in n.names)
        for fn in lifespans for n in ast.walk(fn)
    )
    check("lifespan has no `import threading`", bool(lifespans) and not has_imp)
    neg = ast.parse(
        "async def lifespan():\n"
        "    threading.Thread()\n"
        "    import threading\n"
        "    threading.Thread()\n"
    )
    check("negative control: shadowing snippet is caught", len(shadowed_imports(neg)) >= 1)


def g_bg_tasks():
    tree = _load_main()
    gs = list(_find_func(tree, "global_speak"))
    uses = any(isinstance(n, ast.Name) and n.id == "_BG_TASKS"
               for fn in gs for n in ast.walk(fn))
    check("global_speak references _BG_TASKS", bool(gs) and uses)
    module_assigned = False
    for n in tree.body:
        targets = []
        if isinstance(n, ast.Assign):
            targets = n.targets
        elif isinstance(n, ast.AnnAssign):
            targets = [n.target]
        if any(isinstance(t, ast.Name) and t.id == "_BG_TASKS" for t in targets):
            module_assigned = True
    check("_BG_TASKS assigned at module level", module_assigned)


def g_producers():
    tree = _load_main()
    for fname in ("_stream_synthesize_speak", "_stream_deep_memory_speak"):
        fns = list(_find_func(tree, fname))
        check(f"{fname} exists", len(fns) == 1)
        if not fns:
            continue
        fn = fns[0]
        prods = [n for n in ast.walk(fn)
                 if isinstance(n, ast.FunctionDef) and n.name == "_producer"]
        is_set = bool(prods) and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "is_set" for n in ast.walk(prods[0]))
        check(f"{fname}: _producer checks stop.is_set()", is_set)
        ev = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "Event" for n in ast.walk(fn))
        check(f"{fname}: creates a threading.Event", ev)
        to_thread_join = any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "to_thread" and n.args
            and isinstance(n.args[0], ast.Attribute) and n.args[0].attr == "join"
            for n in ast.walk(fn))
        check(f"{fname}: asyncio.to_thread wraps t.join", to_thread_join)


def g_stt_source():
    with open(STT_PY, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    pool = any(isinstance(n, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "_POOL" for t in n.targets)
               for n in tree.body)
    check("stt_route: _POOL at module level", pool)
    check('stt_route: thread_name_prefix="stt"', 'thread_name_prefix="stt"' in src)
    check("stt_route: .cancel() present", ".cancel()" in src)
    check("stt_route: no `with concurrent.futures.ThreadPoolExecutor`",
          "with concurrent.futures.ThreadPoolExecutor" not in src)


if __name__ == "__main__":
    for g in (g_import, g_stt_timeout, g_stt_branches, g_joins, g_shadow,
              g_bg_tasks, g_producers, g_stt_source):
        group(g)
    RELEASE.set()
    print(f"{passed}/{total} passed.")
    sys.exit(0 if passed == total else 1)
