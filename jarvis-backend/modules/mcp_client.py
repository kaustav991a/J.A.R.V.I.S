r"""mcp_client.py -- a stdio MCP client, with no SDK and no new dependency.

Roadmap §6.8.3 (Phase 3, reference §6.2), hardened in M4B. The reference builds this on
the `mcp` package. This does not: **this environment is one to leave alone.** It carries
a hard `protobuf==6.33.6` pin that several subsystems depend on, and MCP's stdio transport
is newline-delimited JSON-RPC 2.0, a protocol small enough that a dependency tree to speak
it costs more risk than it removes.

WHAT THIS IS NOT
----------------
Not a full MCP implementation. It speaks `initialize`, `notifications/initialized`,
`tools/list`, `tools/call`, `notifications/cancelled` and `ping`, and reads
`notifications/progress`. Resources, prompts, sampling and every other request from the
server get a plain "not supported".

A SERVER IS A PROGRAM SOMEBODY ELSE WROTE
-----------------------------------------
* **It does not get J.A.R.V.I.S.'s environment.** His holds every key he has. A server gets
  BASELINE, what its entry names in `env_allow`, and what it sets in `env`. It also starts
  in an empty folder of its own: many programs load a `.env` they find where they start.
* **The command is a list, it is on APPROVED, and it never goes through a shell.** `npx`
  is a batch file on Windows, and Windows runs those with cmd.exe whether one asks for a
  shell or not, so no argument may hold a character that means something to it.
* **Every call has a clock and every read has a cap.** The cap counts while reading, so a
  message without an end is given up at MAX_LINE_BYTES and never collected. Writing has a
  thread of its own: a server that does not read must not hold the caller.
* **All of it ends together.** The server runs in a job object (a process group elsewhere),
  so what it started ends with it: after a timeout, a cancelled call, a shutdown, and when
  J.A.R.V.I.S. is killed.
* **What it says about a failure is masked and cut** (`log_redact.redact_foreign`), its own
  credentials and the arguments of the call included. The model knows what it sent.
"""

from __future__ import annotations

import json
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from modules.log_redact import redact_foreign

__all__ = ["StdioMcpClient", "McpError", "McpTimeout", "McpCancelled", "PROTOCOL_VERSION",
           "MAX_LINE_BYTES", "BASELINE", "APPROVED", "resolve_command", "child_env"]

#: The version this client implements. Sent in `initialize`; a server that
#: disagrees is expected to negotiate down, and if it cannot, it should fail
#: loudly here rather than mid-task.
PROTOCOL_VERSION = "2024-11-05"

#: One JSON-RPC message may not exceed this, in either direction.
MAX_LINE_BYTES = 4_000_000
_CHUNK = 65_536
_STDERR_TAIL = 4_096

STARTUP_S = 20.0            # spawn and handshake
LIST_S = 30.0               # tools/list
MAX_CALL_S = 600.0          # whatever the configuration says
#: What a server has to end by itself, once it was told to, before it is ended.
GRACE_S = 0.5

CLIENT_INFO = {"name": "jarvis", "version": "1.0"}

_WINDOWS = os.name == "nt"
#: All a server gets of J.A.R.V.I.S.'s environment unless its entry names more.
BASELINE = (("SYSTEMROOT", "COMSPEC", "WINDIR", "TEMP", "TMP", "PATHEXT", "PATH", "USERPROFILE",
             "LOCALAPPDATA", "APPDATA") if _WINDOWS else ("PATH", "HOME", "TMPDIR"))

#: The programs that may be started. No shell is among them.
APPROVED = frozenset({"npx", "uvx", "node", "python", "python3"})
#: What may stand between them and what they run. Every other option can fetch or run
#: something else ("npx --package", "node --require", "python -c").
_OPTIONS = {"npx": {"-y", "--yes", "-q", "--quiet", "--offline", "--prefer-offline"},
            "uvx": {"-q", "--quiet", "--offline"},
            "node": set(),
            "python": {"-u", "-I", "-E", "-s", "-B"}, "python3": {"-u", "-I", "-E", "-s", "-B"}}
_SHELL = re.compile(r"[&|<>^%!;$`\"\x00-\x1f]")
_PINNED = re.compile(r"(?:@[\w.-]+/)?\w[\w.-]*(?:@|==)\d+\.\d+\.\d+(?:[-+.][\w.+-]+)?", re.ASCII)
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


class McpError(RuntimeError):
    """The server answered, and the answer was an error."""


class McpTimeout(McpError):
    """The server did not answer in time. Deliberately a subclass: to a caller
    'no answer' and 'an error answer' both mean the tool did not run."""


class McpCancelled(McpError):
    """Nobody waits for the answer any more. The server was told, and ended."""


# ---------------------------------------------------------------------------
# What is started, and with what
# ---------------------------------------------------------------------------
def _find(program: str) -> str | None:
    """The full path of `program` on PATH. Folder by folder, because `shutil.which` alone
    looks in the current folder first on Windows, where anybody may have left an npx.cmd."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if os.path.isabs(folder):
            hit = shutil.which(os.path.join(folder, program))
            if hit and (not _WINDOWS or hit.lower().endswith((".exe", ".cmd"))):
                return hit
    return None


def resolve_command(command: Any) -> list[str]:
    """The command with a full path in front, or McpError that says what is wrong with it."""
    if not isinstance(command, (list, tuple)) or not command:
        raise McpError("the command must be a non-empty list")
    argv = [str(part) for part in command]
    for i, part in enumerate(argv):
        if _SHELL.search(part):
            raise McpError(f"part {i + 1} of the command has a character that means something to a shell")
    program, rest = argv[0], argv[1:]
    name = re.sub(r"\.(exe|cmd)$", "", re.split(r"[\\/]", program)[-1].lower())
    if name not in APPROVED:
        raise McpError(f"{name[:40]!r} is not an approved program ({', '.join(sorted(APPROVED))})")
    if not re.search(r"[\\/]", program):
        path = _find(program)
        if path is None:
            raise McpError(f"{name!r} is not installed, or not on the PATH")
    elif not os.path.isabs(program) or program.startswith(("\\\\", "//")) or not os.path.isfile(program):
        raise McpError(f"the path of {name!r} must be a full one, on this machine, and exist")
    else:
        path = program

    what = 0
    while what < len(rest) and rest[what] in _OPTIONS[name]:
        what += 1
    target = rest[what] if what < len(rest) else ""
    if name in ("npx", "uvx"):
        if not _PINNED.fullmatch(target):
            raise McpError(f"{name!r} needs a package with an exact version, name@1.2.3, before anything else")
    elif name != "node" and target == "-m":
        if not re.fullmatch(r"[A-Za-z_][\w.]*", rest[what + 1] if what + 1 < len(rest) else ""):
            raise McpError("-m needs the name of a module")
    elif not os.path.isabs(target) or not os.path.isfile(target):
        raise McpError(f"{name!r} needs the full path of a script that exists, before anything else")
    return [path, *rest]


def child_env(env: dict | None = None, allow: Iterable[str] = ()) -> dict[str, str]:
    """BASELINE, then the variables named in `allow`, then `env`. Nothing else of ours."""
    same = str.upper if _WINDOWS else str
    out = {n: os.environ[n] for n in BASELINE if n in os.environ}
    for name in allow or ():
        name = str(name)
        if not _ENV_NAME.fullmatch(name):
            raise McpError("env_allow must be a list of variable names")
        if name in os.environ:
            out[same(name)] = os.environ[name]
    for name, value in (env or {}).items():
        if not _ENV_NAME.fullmatch(str(name)):
            raise McpError("env has a name that is no variable name")
        out[same(str(name))] = str(value)
    return out


def _texts(value: Any, out: list[str]) -> list[str]:
    """Every string in a call's arguments."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        for item in value:
            _texts(item, out)
    elif isinstance(value, str) and value.strip():
        out.append(value)
    return out


# ---------------------------------------------------------------------------
# A process and all it starts
# ---------------------------------------------------------------------------
class _Tree:
    """The server, and whatever it starts, as one thing that can be ended."""

    def __init__(self, argv: list[str], env: dict, cwd: str) -> None:
        pipes = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     cwd=cwd, env=env, bufsize=0, shell=False)
        self._job: Any = None
        self._killed = False
        self._lock = threading.Lock()
        if not _WINDOWS:
            self.proc = subprocess.Popen(argv, start_new_session=True, **pipes)
            return
        # It is born asleep (4 = CREATE_SUSPENDED) and put in the job before it can start
        # anything of its own. Windows ends a job when its last handle goes, so also when
        # J.A.R.V.I.S. is killed.
        self.proc = subprocess.Popen(argv, creationflags=subprocess.CREATE_NO_WINDOW | 4, **pipes)
        try:
            import psutil
            import win32job
            job = win32job.CreateJobObject(None, "")
            limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
            win32job.AssignProcessToJobObject(job, int(self.proc._handle))
            self._job = job
            psutil.Process(self.proc.pid).resume()
        except BaseException as exc:            # not under control: it does not run at all
            self.kill()
            raise OSError(f"it could not be put in a job object ({type(exc).__name__})") from exc

    def kill(self) -> None:
        """End every process of it, now. As often as one likes, from any thread; only the first
        time does anything, because later its number can be somebody else's."""
        with self._lock:
            if self._killed:
                return
            self._killed = True
            job, self._job = self._job, None
            try:
                if not _WINDOWS:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                elif job is not None:
                    import win32job
                    win32job.TerminateJobObject(job, 1)
                    job.Close()
                elif self.proc.poll() is None:
                    self.proc.kill()
            except Exception:  # noqa: BLE001 -- it has ended by itself
                pass


@dataclass
class StdioMcpClient:
    """One MCP server subprocess, and the few messages we speak to it."""

    name: str
    command: list
    env: dict | None = None
    cwd: str | None = None
    #: Seconds any single request may take.
    default_timeout: float = 30.0
    #: The handshake is separate and shorter: a server that cannot say hello in
    #: this long is not going to serve a tool call in 30.
    startup_timeout: float = STARTUP_S
    #: Names of J.A.R.V.I.S.'s own variables that this server may have.
    env_allow: tuple = ()

    _tree: Any = field(default=None, init=False)
    _threads: list = field(default_factory=list, init=False)
    _outbox: Any = field(default=None, init=False)
    _home: str | None = field(default=None, init=False)
    _next_id: int = field(default=0, init=False)
    _lock: Any = field(default_factory=threading.Lock, init=False)
    _waiting: dict = field(default_factory=dict, init=False)     # request id -> where its answer goes
    _progress: dict = field(default_factory=dict, init=False)    # request id -> who wants to know
    _over: str | None = field(default=None, init=False)          # why nothing more will come
    _said: bytes = field(default=b"", init=False)                # the end of its stderr
    _secrets: tuple = field(default=(), init=False)
    _noisy: bool = field(default=False, init=False)

    # -- lifecycle ---------------------------------------------------------- #

    def start(self) -> None:
        """Spawn the server and complete the handshake. Blocking: never on the event loop."""
        ends = time.monotonic() + self.startup_timeout
        try:
            argv = resolve_command(self.command)
            env = child_env(self.env, self.env_allow)
            ours = {n.upper() for n in BASELINE}
            self._secrets = tuple(v for n, v in env.items() if n.upper() not in ours)
            cwd = self._folder()
        except McpError as exc:
            raise McpError(f"server '{self.name}': {exc}") from None
        try:
            self._tree = _Tree(argv, env, cwd)
        except (OSError, ValueError) as exc:
            self._drop_folder()
            raise McpError(f"server '{self.name}' would not start: {self._clean(exc)}") from None

        self._over, self._said, self._outbox = None, b"", queue.SimpleQueue()
        self._threads = [threading.Thread(target=run, args=(self._tree,), daemon=True, name=f"mcp-{self.name}-{end}")
                         for run, end in ((self._read, "out"), (self._read_stderr, "err"), (self._write, "in"))]
        for thread in self._threads:
            thread.start()
        self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        }, timeout=max(0.1, ends - time.monotonic()))
        # A notification: no id, no reply expected. Servers that follow the spec
        # will not serve tools until they have seen it.
        self.notify("notifications/initialized", {})

    def _folder(self) -> str:
        """Where it starts: the folder its entry names, or an empty one of its own."""
        if not self.cwd:
            self._home = tempfile.mkdtemp(prefix="jarvis-mcp-")
            return self._home
        folder = Path(self.cwd)
        if not folder.is_absolute() or not folder.is_dir():
            raise McpError("cwd must be the full path of a folder that exists")
        if any((up / ".env").exists() for up in (folder, *folder.parents)):
            raise McpError("cwd has a .env file in it or above it, which many programs load by themselves")
        return str(folder)

    def _drop_folder(self) -> None:
        home, self._home = self._home, None
        if home:
            shutil.rmtree(home, ignore_errors=True)

    def close(self) -> None:
        """Its input is closed, it has GRACE_S to end by itself, and then all of it is ended.
        Never blocks for more than about two seconds."""
        with self._lock:
            tree, self._tree = self._tree, None
        if tree is None:
            return
        self._outbox.put(None)                  # after what is still in there
        try:
            tree.proc.wait(timeout=GRACE_S)
        except subprocess.TimeoutExpired:
            pass
        tree.kill()                             # also when it has ended: not so what it started
        try:
            tree.proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            pass
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(0.3)
        for pipe, thread in zip((tree.proc.stdout, tree.proc.stderr, tree.proc.stdin), self._threads):
            if not thread.is_alive():           # closing it under a thread that is inside it can hang
                try:
                    pipe.close()
                except OSError:
                    pass
        self._ended("it was shut down")
        self._drop_folder()

    @property
    def alive(self) -> bool:
        tree = self._tree
        return tree is not None and self._over is None and tree.proc.poll() is None

    @property
    def stderr_tail(self) -> str:
        """The end of what the server said on stderr, masked. "Why did that server refuse"
        cannot be answered from an empty log."""
        return self._clean(self._said.decode("utf-8", "replace"))

    def _clean(self, text: Any, *secrets: str) -> str:
        return redact_foreign(text, *secrets, *self._secrets)

    # -- the wire, each end on its own thread -------------------------------- #

    def _ended(self, why: str) -> None:
        """Nothing more will come from it. Whoever waits is told."""
        with self._lock:
            self._over = self._over or why
            waiting, self._waiting = list(self._waiting.values()), {}
        for slot in waiting:
            slot.put({"__over__": self._over})

    def _read(self, tree: _Tree) -> None:
        """Pieces, not lines: a line has no end until it has one."""
        line, why = bytearray(), "it exited"
        try:
            while piece := tree.proc.stdout.read(_CHUNK):
                *whole, rest = piece.split(b"\n")
                for part in whole:
                    if len(line) + len(part) > MAX_LINE_BYTES:
                        raise OverflowError
                    self._take(bytes(line) + part)
                    line.clear()
                if len(line) + len(rest) > MAX_LINE_BYTES:
                    raise OverflowError
                line += rest
        except OverflowError:
            why = f"it sent a message over the {MAX_LINE_BYTES}-byte limit"
        except (OSError, ValueError):
            pass
        tree.kill()
        time.sleep(0.05)                        # its last words arrive on the other pipe
        self._ended(why)

    def _take(self, raw: bytes) -> None:
        """One message. An answer goes to who asked; nothing else is kept."""
        raw = raw.strip()
        if not raw:
            return
        try:
            message = json.loads(raw)
        except (ValueError, RecursionError):
            # Servers print banners to stdout more often than they should. Not fatal, said
            # once, and not copied: it can be anything.
            if not self._noisy:
                self._noisy = True
                print(f"[MCP:{self.name}] {len(raw)} bytes on stdout that are not JSON, skipped", flush=True)
            return
        if not isinstance(message, dict):
            return
        method, rid = message.get("method"), message.get("id")
        if method == "notifications/progress":
            self._report(message.get("params"))
        elif method is not None and rid is not None:            # it asks us something
            answer = {"result": {}} if method == "ping" else {
                "error": {"code": -32601, "message": "not supported by this client"}}
            if self._outbox.qsize() < 100:                      # else it asks and does not read
                self._outbox.put({"jsonrpc": "2.0", "id": rid, **answer})
        elif method is None and isinstance(rid, (int, str)):
            with self._lock:
                slot = self._waiting.pop(rid, None)
            if slot is not None:                                # else: nobody waits for it any more
                slot.put(message)

    def _report(self, params: Any) -> None:
        """How far a call is: a percentage, or None for "still busy". Its words stay here."""
        params = params if isinstance(params, dict) else {}
        token = params.get("progressToken")
        tell = self._progress.get(token) if isinstance(token, (int, str)) else None
        if tell is None:
            return
        done, total = params.get("progress"), params.get("total")
        percent = None
        if all(isinstance(n, (int, float)) and not isinstance(n, bool) and abs(n) < 1e300 and math.isfinite(n)
               for n in (done, total)) and total > 0:
            percent = min(100.0, max(0.0, 100.0 * done / total))
        try:
            tell(percent)
        except Exception:  # noqa: BLE001 -- nobody watching is no reason to stop reading
            pass

    def _read_stderr(self, tree: _Tree) -> None:
        """Always read: a full stderr pipe stops the server, and nothing says why."""
        try:
            while piece := tree.proc.stderr.read(_CHUNK):
                self._said = (self._said + piece)[-_STDERR_TAIL:]
        except (OSError, ValueError):
            pass

    def _write(self, tree: _Tree) -> None:
        try:
            while (message := self._outbox.get()) is not None:
                data = memoryview(json.dumps(message).encode("utf-8") + b"\n")
                while data:
                    data = data[tree.proc.stdin.write(data) or 0:]
        except (OSError, ValueError):
            pass
        finally:
            try:
                tree.proc.stdin.close()
            except OSError:
                pass

    # -- asking -------------------------------------------------------------- #

    def notify(self, method: str, params: dict | None = None) -> None:
        self._outbox.put({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: dict | None = None, timeout: float | None = None, *,
                stops: Iterable[threading.Event] = (), progress: Callable[[Any], Any] | None = None) -> Any:
        """One JSON-RPC round trip. Raises McpTimeout, McpCancelled (one of `stops` was set) or
        McpError. After the first two the server is gone: what it was doing cannot be known."""
        limit = min(timeout or self.default_timeout, MAX_CALL_S)
        ends, params, slot = time.monotonic() + limit, dict(params or {}), queue.SimpleQueue()
        mask = _texts(params.get("arguments"), [])
        mask.sort(key=len, reverse=True)
        with self._lock:
            if self._tree is None or self._over is not None:
                raise McpError(f"server '{self.name}' is not running")
            self._next_id += 1
            rid = self._next_id
            self._waiting[rid] = slot
            if progress is not None:
                self._progress[rid] = progress
                params["_meta"] = {"progressToken": rid}
        try:
            message = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
            if len(json.dumps(message)) > MAX_LINE_BYTES:
                raise McpError(f"the call is over the {MAX_LINE_BYTES}-byte limit")
            self._outbox.put(message)
            return self._answer(rid, method, slot, ends, limit, tuple(stops), mask)
        finally:
            with self._lock:
                self._waiting.pop(rid, None)
                self._progress.pop(rid, None)

    def _answer(self, rid: int, method: str, slot: Any, ends: float, limit: float,
                stops: tuple, mask: list) -> Any:
        while True:
            if any(stop.is_set() for stop in stops):
                self._give_up(rid, method, "cancelled")
                raise McpCancelled(f"server '{self.name}': '{method}' was cancelled")
            left = ends - time.monotonic()
            if left <= 0:
                self._give_up(rid, method, "timed out")
                raise McpTimeout(f"server '{self.name}' did not answer '{method}' within {round(limit, 1):g}s, and was ended")
            try:
                message = slot.get(timeout=min(left, 0.1))
                break
            except queue.Empty:
                tree = self._tree
                if tree is not None and tree.proc.poll() is not None:
                    tree.kill()         # what it started may hold the pipe open for ever
        if "__over__" in message:
            said = self._clean(self._said.decode("utf-8", "replace"), *mask)
            raise McpError(f"server '{self.name}' is gone during '{method}': {message['__over__']}"
                           + (f". It said: {said}" if said else ""))
        if "error" in message:
            error = message["error"] if isinstance(message["error"], dict) else {}
            raise McpError(f"server '{self.name}' refused '{method}': "
                           f"{self._clean(error.get('message') or 'no reason given', *mask)}")
        return message.get("result")

    def _give_up(self, rid: int, method: str, why: str) -> None:
        if method != "initialize":              # the one request the protocol does not let us cancel
            self.notify("notifications/cancelled", {"requestId": rid, "reason": why})
        self.close()

    # -- the two calls a bridge needs --------------------------------------- #

    def list_tools(self) -> list:
        """Every tool the server advertises, as raw dicts."""
        result = self.request("tools/list", timeout=LIST_S)
        tools = result.get("tools") if isinstance(result, dict) else None
        return [t for t in tools if isinstance(t, dict)] if isinstance(tools, list) else []

    def call_tool(self, tool: str, arguments: dict | None = None, timeout: float | None = None, *,
                  stops: Iterable[threading.Event] = (),
                  progress: Callable[[Any], Any] | None = None) -> tuple[str, bool]:
        """Run one tool. Returns `(text, is_error)`; never raises for a tool-level
        failure, because a failing tool is something the MODEL must read."""
        try:
            result = self.request("tools/call", {"name": tool, "arguments": arguments or {}},
                                  timeout, stops=stops, progress=progress)
        except McpError as exc:
            return str(exc), True
        text = flatten_content(result)
        if isinstance(result, dict) and result.get("isError"):
            return self._clean(text, *sorted(_texts(arguments, []), key=len, reverse=True)), True
        return text, False


def flatten_content(result: Any) -> str:
    """Turn an MCP content array into text a model can read.

    Non-text blocks are DESCRIBED, not dropped and not dumped: an image block
    inlined as base64 would swallow the transcript, and dropping it silently
    would tell the model the server returned nothing.
    """
    if not isinstance(result, dict):
        return "(empty result)"
    blocks = result.get("content")
    if not isinstance(blocks, list):
        return "(empty result)"
    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text", "")))
        elif kind == "image":
            parts.append(f"[image: {block.get('mimeType', 'unknown type')}, "
                         f"{len(str(block.get('data') or ''))} base64 chars — "
                         f"you cannot see it]")
        elif kind == "resource":
            resource = block.get("resource")
            uri = resource.get("uri", "?") if isinstance(resource, dict) else "?"
            parts.append(f"[resource: {uri}]")
        else:
            parts.append(json.dumps(block, default=str)[:2000])
    return "\n".join(p for p in parts if p) or "(empty result)"
