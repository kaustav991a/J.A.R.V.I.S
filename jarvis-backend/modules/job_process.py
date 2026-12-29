"""job_process.py -- a program that belongs to a Windows job object from its first moment (M4B.1).

`subprocess.Popen` starts a process and `AssignProcessToJobObject` puts it in a job: two
steps. Who is killed between them leaves a process that nobody ends. One was found: started
asleep, so that it could do nothing before it was in the job, never woken, and still there
an hour and three quarters later. So here Windows does both in one step (CreateProcess with
PROC_THREAD_ATTRIBUTE_JOB_LIST, Windows 10). The job ends all that is in it when its last
handle goes, and the only handle is ours.

Windows only: import it where that is known.
"""
from __future__ import annotations

import ctypes
import msvcrt
import subprocess
from ctypes import wintypes
from typing import Any, Mapping, Optional, Sequence

import pywintypes
import win32api
import win32con
import win32event
import win32job
import win32pipe
import win32process

__all__ = ["JobProcess", "new_job"]

_JOB_LIST, _HANDLE_LIST = 0x2000D, 0x20002              # PROC_THREAD_ATTRIBUTE_...
_EXTENDED_STARTUPINFO, _UNICODE_ENVIRONMENT = 0x80000, 0x400


class _StartupInfo(ctypes.Structure):                   # STARTUPINFOEXW
    _fields_ = [("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
                ("title", wintypes.LPWSTR), ("numbers", wintypes.DWORD * 7), ("flags", wintypes.DWORD),
                ("show", wintypes.WORD), ("reserved2_size", wintypes.WORD), ("reserved2", ctypes.c_void_p),
                ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE),
                ("attributes", ctypes.c_void_p)]


class _ProcessInfo(ctypes.Structure):                   # PROCESS_INFORMATION
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE),
                ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.InitializeProcThreadAttributeList.argtypes = [
    ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
_kernel32.UpdateProcThreadAttribute.argtypes = [
    ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
_kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
_kernel32.DeleteProcThreadAttributeList.restype = None
_kernel32.CreateProcessW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
    ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_ProcessInfo)]


def _ok(result: int) -> None:
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())


def new_job() -> Any:
    """A job object that ends whatever is in it when this handle is closed, or lost."""
    job = win32job.CreateJobObject(None, "")
    limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
    return job


class JobProcess:
    """`argv`, running inside `job`, with a pipe on each of its three ends. As much of
    `subprocess.Popen` as an owner needs: pid, stdin, stdout, stderr, poll() and wait()."""

    def __init__(self, argv: Sequence[str], env: Mapping[str, str], cwd: str, job: Any) -> None:
        line = subprocess.list2cmdline(argv)
        block = "".join(f"{name}={value}\0" for name, value in sorted(env.items(), key=lambda e: e[0].upper()))
        if "\0" in line or block.count("\0") != len(env):
            raise ValueError("embedded null character")
        pipes = [win32pipe.CreatePipe(None, 0) for _ in range(3)]               # (to read from, to write to)
        theirs = [pipes[0][0], pipes[1][1], pipes[2][1]]
        ours = [pipes[0][1], pipes[1][0], pipes[2][0]]
        for handle in theirs:
            win32api.SetHandleInformation(handle, win32con.HANDLE_FLAG_INHERIT, win32con.HANDLE_FLAG_INHERIT)

        size = ctypes.c_size_t()
        _kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))     # says how much it needs
        attributes = ctypes.create_string_buffer(size.value)
        _ok(_kernel32.InitializeProcThreadAttributeList(attributes, 2, 0, ctypes.byref(size)))
        try:
            jobs = (wintypes.HANDLE * 1)(int(job))
            inherited = (wintypes.HANDLE * 3)(*map(int, theirs))        # these and no other handle of ours
            for which, what in ((_JOB_LIST, jobs), (_HANDLE_LIST, inherited)):
                _ok(_kernel32.UpdateProcThreadAttribute(attributes, 0, which, what, ctypes.sizeof(what), None, None))
            start = _StartupInfo(cb=ctypes.sizeof(_StartupInfo), flags=win32con.STARTF_USESTDHANDLES,
                                 stdin=int(theirs[0]), stdout=int(theirs[1]), stderr=int(theirs[2]),
                                 attributes=ctypes.addressof(attributes))
            born = _ProcessInfo()
            _ok(_kernel32.CreateProcessW(
                None, ctypes.create_unicode_buffer(line), None, None, True,
                subprocess.CREATE_NO_WINDOW | _EXTENDED_STARTUPINFO | _UNICODE_ENVIRONMENT,
                ctypes.create_unicode_buffer(block), cwd, ctypes.byref(start), ctypes.byref(born)))
        finally:
            _kernel32.DeleteProcThreadAttributeList(attributes)
        self._process = pywintypes.HANDLE(born.process)
        pywintypes.HANDLE(born.thread).Close()
        self.pid = born.pid
        for handle in theirs:
            handle.Close()                              # or its end of a pipe would never be the last one
        self.stdin, self.stdout, self.stderr = (
            open(msvcrt.open_osfhandle(handle.Detach(), 0), mode, buffering=0)
            for handle, mode in zip(ours, ("wb", "rb", "rb")))

    def poll(self) -> Optional[int]:
        """Its exit code, or None while it runs."""
        if win32event.WaitForSingleObject(self._process, 0) != win32event.WAIT_OBJECT_0:
            return None
        return win32process.GetExitCodeProcess(self._process)

    def wait(self, timeout: float) -> int:
        if win32event.WaitForSingleObject(self._process, max(0, int(timeout * 1000))) != win32event.WAIT_OBJECT_0:
            raise subprocess.TimeoutExpired(f"process {self.pid}", timeout)
        return win32process.GetExitCodeProcess(self._process)
