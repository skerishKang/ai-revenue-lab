"""A test's process without its administrator privileges, as the helper runs in a member's session."""
from __future__ import annotations

import pytest


@pytest.fixture()
def plain_rights():
    """This process without its administrator privileges (backup rights open any folder)."""
    import ctypes
    from ctypes import wintypes

    kernel, security = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p,
                                               wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    token, size, before = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(4096)
    assert security.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token))  # adjust, query
    assert security.AdjustTokenPrivileges(token, True, None, len(before), before, ctypes.byref(size))
    yield
    security.AdjustTokenPrivileges(token, False, before, 0, None, None)
