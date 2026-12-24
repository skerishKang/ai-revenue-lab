"""#9124 files level 4 - one file or folder into the signed-in user's own Recycle Bin, or not at all.

Windows deletes for good when it is asked to recycle something the bin cannot hold (a drive without
a bin, an entry too large for it, a bin that is switched off). So the shell's own delete is asked
through IFileOperation with a listener: just before the entry goes, the shell says whether it will be
recycled, and any other answer stops the operation with the entry still in its place.

No window is ever shown. The right used is this user's own. Nothing here is ever retried another way.
"""
from __future__ import annotations

import ctypes
import os
import sys
from typing import Any

_S_OK, _E_ABORT, _E_NOINTERFACE = 0, -2147467260, -2147467262
_RECYCLED = 0x80  # TSF_DELETE_RECYCLE_IF_POSSIBLE: "this entry goes to the Recycle Bin"
#: No window of any kind; recycle on delete; stop at the first failure.
_FLAGS = 0x4 | 0x10 | 0x200 | 0x400 | 0x40 | 0x80000 | 0x100000
_DELETE, _SHARE_ALL, _OPEN_EXISTING, _BACKUP_SEMANTICS, _OPEN_LINK = 0x10000, 0x7, 3, 0x02000000, 0x00200000


class RecycleUnavailable(OSError):
    """The entry cannot go to the Recycle Bin; it was left where it is."""


def _guid(text: str) -> Any:
    guid = (ctypes.c_byte * 16)()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(guid))
    return guid


def _method(pointer: Any, index: int, *types: Any):
    """One COM method by its place in the object's table; a failing result raises OSError."""
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    call = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[index])
    return lambda *arguments: call(pointer, *arguments)


def _release(pointer: Any) -> None:
    if pointer:
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(pointer)


class _Listener:
    """IFileOperationProgressSink: refuses every deletion that is not a recycling, notes the one that was."""

    def __init__(self) -> None:
        self.refused = False
        self.recycled = False
        pointer, number, text = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p
        #: The interface's methods in their order, after the three every object has.
        shapes = [(), (number,), (number, pointer, text), (number, pointer, text, number, pointer),
                  (number, pointer, pointer, text), (number, pointer, pointer, text, number, pointer),
                  (number, pointer, pointer, text), (number, pointer, pointer, text, number, pointer),
                  (number, pointer), (number, pointer, number, pointer), (number, pointer, text),
                  (number, pointer, text, text, number, number, pointer), (number, number), (), (), ()]
        actions = {8: self._before, 9: self._after}
        kept = [ctypes.WINFUNCTYPE(ctypes.c_long, pointer, pointer, ctypes.POINTER(pointer))(self._query),
                ctypes.WINFUNCTYPE(ctypes.c_ulong, pointer)(lambda _this: 1),
                ctypes.WINFUNCTYPE(ctypes.c_ulong, pointer)(lambda _this: 1)]
        for place, shape in enumerate(shapes):
            kept.append(ctypes.WINFUNCTYPE(ctypes.c_long, pointer, *shape)(
                actions.get(place, lambda *_arguments: _S_OK)))
        self._kept = kept
        self._table = (pointer * len(kept))(*(ctypes.cast(call, pointer).value for call in kept))
        self._object = pointer(ctypes.addressof(self._table))
        self.pointer = pointer(ctypes.addressof(self._object))
        self._known = {bytes(_guid("{00000000-0000-0000-C000-000000000046}")),
                       bytes(_guid("{04B0F1A7-9490-44BC-96E1-4296A31252E2}"))}

    def _query(self, this, wanted, out):
        if ctypes.string_at(wanted, 16) in self._known:
            out[0] = this
            return _S_OK
        out[0] = None
        return _E_NOINTERFACE

    def _before(self, _this, flags, _item):
        if flags & _RECYCLED:
            return _S_OK
        self.refused = True
        return _E_ABORT

    def _after(self, _this, _flags, _item, result, created):
        if not result & 0x80000000 and created:
            self.recycled = True
        return _S_OK


def _may_delete(path: str) -> None:
    """OSError with Windows' own word when this user may not delete the entry or it is in use."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                   ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(path, _DELETE, _SHARE_ALL, None, _OPEN_EXISTING,
                                _BACKUP_SEMANTICS | _OPEN_LINK, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.CloseHandle(handle)


def recycle(path: str) -> None:
    """Put one entry into this user's Recycle Bin. Raises, with the entry in place, when that cannot be."""
    if sys.platform != "win32":
        raise RecycleUnavailable("no Recycle Bin on this system")
    path = os.path.abspath(path)
    _may_delete(path)
    ole = ctypes.oledll.ole32
    started = ctypes.windll.ole32.CoInitializeEx(None, 0x2 | 0x4) >= 0
    operation, item = ctypes.c_void_p(), ctypes.c_void_p()
    listener = _Listener()
    try:
        ole.CoCreateInstance(ctypes.byref(_guid("{3AD05575-8857-4850-9277-11B85BDB8E09}")), None, 0x17,
                             ctypes.byref(_guid("{947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8}")), ctypes.byref(operation))
        ctypes.oledll.shell32.SHCreateItemFromParsingName(
            ctypes.c_wchar_p(path), None, ctypes.byref(_guid("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")),
            ctypes.byref(item))
        _method(operation, 5, ctypes.c_uint32)(_FLAGS)
        _method(operation, 18, ctypes.c_void_p, ctypes.c_void_p)(item, listener.pointer)
        try:
            _method(operation, 21)()
        except OSError:
            if not listener.refused:
                raise
    finally:
        _release(item)
        _release(operation)
        if started:
            ctypes.windll.ole32.CoUninitialize()
    if listener.refused:
        raise RecycleUnavailable("the entry would be deleted for good")
    if not listener.recycled or os.path.lexists(path):
        raise OSError("the entry was not recycled")
