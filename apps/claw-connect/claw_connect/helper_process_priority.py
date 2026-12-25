"""Run the helper at the priority of a program its user started.

The scheduled task that starts the helper names no priority, and the scheduler's default starts
a task one step below normal for the processor and low for disk reads and for memory. Every
shell the helper starts inherits all three. While some processor is idle nobody notices. On a
PC whose processors are all busy, a helper below normal waits for whatever is at normal: there
one short command took 17 to 82 seconds from the take to the final report, and 1 to 2 seconds at
normal under the same load (measured on a twelve-processor PC, 2026-12-25).

Only what is below normal is raised, and only to normal: a helper that was started higher is
left where it is. Raising to normal needs no privilege. A step that cannot be done is left as it
was, and the helper runs as before.
"""
from __future__ import annotations

import ctypes
import logging
import sys

_LOG = logging.getLogger(__name__)

_NORMAL_CLASS = 0x00000020
_LOWER_CLASSES = (0x00000040, 0x00004000)   # idle, below normal
_IO_PRIORITY, _IO_NORMAL = 33, 2            # ProcessIoPriority, IoPriorityNormal
_MEMORY_PRIORITY, _MEMORY_NORMAL = 0, 5     # ProcessMemoryPriority, MEMORY_PRIORITY_NORMAL


def run_at_normal_priority() -> dict[str, tuple[int, int]]:
    """Raise what is below normal to normal. What changed, as ``{name: (before, after)}``."""
    changed: dict[str, tuple[int, int]] = {}
    if sys.platform != "win32":
        return changed
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")
        from ctypes import wintypes

        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
        kernel32.GetPriorityClass.restype = wintypes.DWORD
        kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        for call in (kernel32.GetProcessInformation, kernel32.SetProcessInformation):
            call.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        ntdll.NtQueryInformationProcess.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
        ntdll.NtSetInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
        process = kernel32.GetCurrentProcess()
        size = ctypes.sizeof(wintypes.ULONG)

        before = kernel32.GetPriorityClass(process)
        if before in _LOWER_CLASSES and kernel32.SetPriorityClass(process, _NORMAL_CLASS):
            changed["class"] = (before, _NORMAL_CLASS)
        reads, normal = wintypes.ULONG(_IO_NORMAL), wintypes.ULONG(_IO_NORMAL)
        if (ntdll.NtQueryInformationProcess(process, _IO_PRIORITY, ctypes.byref(reads), size, None) == 0
                and reads.value < _IO_NORMAL
                and ntdll.NtSetInformationProcess(process, _IO_PRIORITY, ctypes.byref(normal), size) == 0):
            changed["io"] = (reads.value, _IO_NORMAL)
        memory, normal = wintypes.ULONG(_MEMORY_NORMAL), wintypes.ULONG(_MEMORY_NORMAL)
        if (kernel32.GetProcessInformation(process, _MEMORY_PRIORITY, ctypes.byref(memory), size)
                and memory.value < _MEMORY_NORMAL
                and kernel32.SetProcessInformation(process, _MEMORY_PRIORITY, ctypes.byref(normal), size)):
            changed["memory"] = (memory.value, _MEMORY_NORMAL)
    except (OSError, AttributeError) as failed:
        _LOG.info("helper_priority state=as_started reason=%s", type(failed).__name__)
        return changed
    if changed:
        _LOG.info("helper_priority raised=%s", ",".join(sorted(changed)))
    return changed
