"""Shared job-bound launch for helper children using ordinary subprocess pipes."""
from __future__ import annotations

import ctypes
import subprocess
import sys

_CREATE_SUSPENDED = 0x00000004  # tier-limit-keep: 1 Win32 process creation flag
_REAP_TIMEOUT_SECONDS = 5  # tier-limit-keep: 1 bound the wait after a failed launch


class ChildJobError(OSError):
    """Windows could not safely start a child inside its Job Object."""


_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000  # tier-limit-keep: 1 Win32 kill-on-close limit flag
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9  # tier-limit-keep: 1 Win32 job information class


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JobBasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JobExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class WindowsKillOnCloseJob:
    """Own one Windows process tree and end it when the last Job handle closes."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("job objects exist on Windows only")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel.SetInformationJobObject.restype = ctypes.c_int
        kernel.SetInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        kernel.AssignProcessToJobObject.restype = ctypes.c_int
        kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel.TerminateJobObject.restype = ctypes.c_int
        kernel.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.CloseHandle.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self._kernel = kernel
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), "the job object could not be created")
        self._handle: int | None = handle
        limits = _JobExtendedLimit()
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(
                handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, "the job limit could not be set")

    def assign(self, process_handle: int) -> bool:
        if self._handle is None:
            return False
        return bool(self._kernel.AssignProcessToJobObject(self._handle, int(process_handle)))

    def release(self) -> bool:
        """Clear kill-on-close: the members keep running once the last handle closes (#105).

        What the console wrapper does for a command that ran to completion
        (``dispatch_job_release_ps``): a browser a finished step opened stays open.
        """
        if self._handle is None:
            return False
        limits = _JobExtendedLimit()
        return bool(self._kernel.SetInformationJobObject(
            self._handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(limits), ctypes.sizeof(limits)))

    def terminate_tree(self) -> bool:
        if self._handle is None:
            return False
        return bool(self._kernel.TerminateJobObject(self._handle, 1))

    def close(self) -> None:
        if self._handle is not None:
            handle, self._handle = self._handle, None
            if not self._kernel.CloseHandle(handle):
                raise OSError(ctypes.get_last_error(), "the child job handle could not be closed")


_THREAD_SNAPSHOT = 0x00000004  # tier-limit-keep: 1 TH32CS_SNAPTHREAD
_THREAD_RESUME_AND_QUERY = 0x0802  # tier-limit-keep: 1 THREAD_SUSPEND_RESUME | THREAD_QUERY_LIMITED_INFORMATION
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_INITIAL_SUSPEND_COUNT = 1  # tier-limit-keep: 1 the count set by CREATE_SUSPENDED


class _ThreadEntry(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("usage", ctypes.c_uint32),
                ("tid", ctypes.c_uint32), ("pid", ctypes.c_uint32),
                ("base_priority", ctypes.c_int32), ("delta_priority", ctypes.c_int32),
                ("flags", ctypes.c_uint32)]


def _resume_suspended_child(process: subprocess.Popen) -> None:
    # CPython retains hProcess, but closes hThread in Popen. Before user code
    # runs, the suspended child has only its primary thread. Retain hProcess
    # and confirm the owner again on the opened thread handle before resuming.
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = ctypes.c_void_p
    dword = ctypes.c_uint32
    signatures = {
        "CreateToolhelp32Snapshot": (handle, [dword, dword]),
        "Thread32First": (ctypes.c_int, [handle, ctypes.POINTER(_ThreadEntry)]),
        "Thread32Next": (ctypes.c_int, [handle, ctypes.POINTER(_ThreadEntry)]),
        "OpenThread": (handle, [dword, ctypes.c_int, dword]),
        "GetProcessIdOfThread": (dword, [handle]),
        "ResumeThread": (dword, [handle]),
        "CloseHandle": (ctypes.c_int, [handle]),
    }
    for name, (restype, argtypes) in signatures.items():
        function = getattr(api, name)
        function.restype = restype
        function.argtypes = argtypes
    snapshot = api.CreateToolhelp32Snapshot(_THREAD_SNAPSHOT, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        raise ChildJobError("the suspended child thread could not be found")
    try:
        entry = _ThreadEntry()
        entry.size = ctypes.sizeof(entry)
        more = api.Thread32First(snapshot, ctypes.byref(entry))
        while more:
            if entry.pid == process.pid:
                thread = api.OpenThread(_THREAD_RESUME_AND_QUERY, False, entry.tid)
                if not thread:
                    break
                try:
                    if (api.GetProcessIdOfThread(thread) != process.pid
                            or api.ResumeThread(thread) != _INITIAL_SUSPEND_COUNT):
                        raise ChildJobError("the child could not resume inside its job")
                    return
                finally:
                    api.CloseHandle(thread)
            entry.size = ctypes.sizeof(entry)
            more = api.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        api.CloseHandle(snapshot)
    raise ChildJobError("the suspended child thread could not be found")


def _close_failed_launch(job, process=None) -> Exception | None:
    resources = (job,) if process is None else (job, process.stdin, process.stdout, process.stderr)
    failure = None
    for resource in resources:
        if resource is None:
            continue
        try:
            resource.close()
        except (OSError, ValueError) as exc:
            if failure is None:
                failure = exc
    return failure


def launch_helper_child(argv, **options) -> tuple[subprocess.Popen, WindowsKillOnCloseJob | None]:
    """Preserve the caller's pipes and flags; never run a Windows child unbound."""
    if sys.platform != "win32":
        return subprocess.Popen(argv, **options), None  # noqa: S603 - validated argv from caller
    try:
        job = WindowsKillOnCloseJob()
    except OSError as exc:
        raise ChildJobError("the child job could not be created") from exc
    try:
        options["creationflags"] = options.get("creationflags", 0) | _CREATE_SUSPENDED
        # Look up Popen at call time so the packaged helper still hides its windows.
        process = subprocess.Popen(argv, **options)  # noqa: S603 - validated argv from caller
    except BaseException:
        _close_failed_launch(job)
        raise
    assigned = False
    try:
        handle = getattr(process, "_handle", None)
        if handle is None or not job.assign(int(handle)):
            raise ChildJobError("the child could not be assigned to its job")
        assigned = True
        _resume_suspended_child(process)
    except BaseException as exc:
        cleanup = None
        try:
            # An empty job cannot reap an unassigned child. Use the exact
            # process handle retained by Popen, never a recycled PID.
            if not assigned or not job.terminate_tree():
                process.kill()
            process.wait(timeout=_REAP_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as failure:
            cleanup = failure
        close_error = _close_failed_launch(job, process)
        if cleanup is not None or close_error is not None:
            raise ChildJobError("the failed child job could not be cleaned up") from (cleanup or close_error)
        if isinstance(exc, OSError):
            raise ChildJobError("the child could not start inside its job") from exc
        raise
    return process, job
