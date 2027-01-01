"""#9124 desktop - the thin layer that calls Windows for the screen steps. No decisions live here.

Everything is asked in real pixels (``physical_pixels``), with this user's own rights and with parts
of Windows itself: user32 and gdi32 for the screen and the input, GDI+ for the JPEG, wtsapi32 for the
lock state. The tests of the other modules put a stand-in with the same methods in its place.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from typing import Any, Iterator

from .helper_desktop_layout import Layout, Monitor

_P = ctypes.c_void_p
_PER_MONITOR_V2, _PER_MONITOR = -4, -3
_COPY = 0x00CC0020 | 0x40000000  # SRCCOPY with layered windows
_HELD_KEYS = (1, 2, 4, 5, 6, 0x10, 0x11, 0x12, 0x5B, 0x5C)  # mouse buttons, Shift, Ctrl, Alt, both Win
_SWAPPED_BUTTONS = 23
_QUERY_LIMITED, _TOKEN_QUERY, _TOKEN_INTEGRITY = 0x1000, 0x8, 25
_WTS_CURRENT_SESSION, _WTS_SESSION_INFO_EX = 0xFFFFFFFF, 25
_WTS_ACTIVE, _WTS_LOCKED = 0, 0
_READ_OBJECTS, _OBJECT_NAME = 0x1, 2
_KEY_EXTENDED, _KEY_UP, _KEY_UNICODE = 0x1, 0x2, 0x4
_MOVE_TO = 0x1 | 0x8000 | 0x4000  # move, absolute, over the whole desktop
_WHEEL = 0x0800
_BUTTONS = {("left", False): 0x2, ("left", True): 0x4, ("right", False): 0x8, ("right", True): 0x10}
_RGB32 = 0x22009
_LONG_VALUE = 4


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


class _BitmapHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _Key(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _Mouse), ("ki", _Key)]


class _Input(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _InputUnion)]


class _SessionInfo(ctypes.Structure):
    """WTSINFOEXW up to the lock flag; its union starts on an eight-byte place."""

    _fields_ = [("Level", wintypes.DWORD), ("_pad", wintypes.DWORD), ("SessionId", wintypes.DWORD),
                ("SessionState", ctypes.c_int), ("SessionFlags", wintypes.LONG)]


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", _P), ("Attributes", wintypes.DWORD)]


class _GdiplusStart(ctypes.Structure):
    _fields_ = [("Version", ctypes.c_uint32), ("Callback", _P), ("NoThread", wintypes.BOOL),
                ("NoCodecs", wintypes.BOOL)]


class _EncoderParameter(ctypes.Structure):
    _fields_ = [("Guid", ctypes.c_byte * 16), ("Count", ctypes.c_uint32), ("Type", ctypes.c_uint32),
                ("Value", _P)]


class _EncoderParameters(ctypes.Structure):
    _fields_ = [("Count", ctypes.c_uint32), ("Parameter", _EncoderParameter * 1)]


def _library(name: str, calls: dict[str, tuple]) -> Any:
    library = ctypes.WinDLL(name, use_last_error=True)
    for call, (result, *arguments) in calls.items():
        function = getattr(library, call)
        function.restype, function.argtypes = result, arguments
    return library


def _need(value: Any) -> Any:
    """The value, or OSError with the number Windows gave (never a title or a text)."""
    if not value:
        raise OSError(ctypes.get_last_error(), "a Windows call failed")
    return value


def _guid(text: str) -> Any:
    guid = (ctypes.c_byte * 16)()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(guid))
    return guid


def _method(pointer: Any, index: int, result: Any, *types: Any) -> Any:
    """One COM method of ``pointer`` by its place in the object's table."""
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(_P))).contents
    call = ctypes.WINFUNCTYPE(result, _P, *types)(table[index])
    return lambda *arguments: call(pointer, *arguments)


class DesktopWindows:
    """The Windows calls of the screen steps, each one plain question or one plain deed."""

    def __init__(self) -> None:
        dword, integer, truth = wintypes.DWORD, ctypes.c_int, wintypes.BOOL
        self._monitor_call = ctypes.WINFUNCTYPE(truth, _P, _P, _P, wintypes.LPARAM)
        self._user = _library("user32", {
            "EnumDisplayMonitors": (truth, _P, _P, self._monitor_call, wintypes.LPARAM),
            "GetMonitorInfoW": (truth, _P, _P),
            "GetDC": (_P, _P), "ReleaseDC": (integer, _P, _P),
            "OpenInputDesktop": (_P, dword, truth, dword), "CloseDesktop": (truth, _P),
            "GetUserObjectInformationW": (truth, _P, integer, _P, dword, _P),
            "WindowFromPoint": (_P, wintypes.POINT), "GetForegroundWindow": (_P,),
            "GetWindowRect": (truth, _P, _P),
            "GetWindowThreadProcessId": (dword, _P, _P),
            "GetAsyncKeyState": (ctypes.c_short, integer), "GetSystemMetrics": (integer, integer),
            "GetCursorPos": (truth, _P), "MapVirtualKeyW": (wintypes.UINT, wintypes.UINT, wintypes.UINT),
            "SendInput": (wintypes.UINT, wintypes.UINT, _P, integer),
        })
        self._gdi = _library("gdi32", {
            "CreateCompatibleDC": (_P, _P), "DeleteDC": (truth, _P),
            "CreateDIBSection": (_P, _P, _P, wintypes.UINT, _P, _P, dword),
            "SelectObject": (_P, _P, _P), "DeleteObject": (truth, _P), "GdiFlush": (truth,),
            "BitBlt": (truth, _P, integer, integer, integer, integer, _P, integer, integer, dword),
        })
        self._kernel = _library("kernel32", {
            "OpenProcess": (_P, dword, truth, dword), "GetCurrentProcess": (_P,), "CloseHandle": (truth, _P),
            "GlobalLock": (_P, _P), "GlobalUnlock": (truth, _P),
        })
        self._security = _library("advapi32", {
            "OpenProcessToken": (truth, _P, dword, _P),
            "GetTokenInformation": (truth, _P, integer, _P, dword, _P),
            "GetSidSubAuthorityCount": (ctypes.POINTER(ctypes.c_ubyte), _P),
            "GetSidSubAuthority": (ctypes.POINTER(dword), _P, dword),
        })
        self._sessions = _library("wtsapi32", {
            "WTSQuerySessionInformationW": (truth, _P, dword, integer, _P, _P),
            "WTSFreeMemory": (None, _P),
        })

    # -- how this thread measures ------------------------------------------------------------
    @contextmanager
    def physical_pixels(self) -> Iterator[None]:
        """Real pixels for this thread, whatever the scales are and whatever the process declared."""
        switch = getattr(self._user, "SetThreadDpiAwarenessContext", None)
        if switch is None:
            raise OSError("this Windows cannot measure in real pixels")
        switch.restype, switch.argtypes = _P, [_P]
        before = switch(_PER_MONITOR_V2) or _need(switch(_PER_MONITOR))
        try:
            yield
        finally:
            switch(before)

    # -- what is on the screen ------------------------------------------------------------------
    def screen_state(self) -> str | None:
        """None when this user's own desktop is in front and unlocked, else the reason word."""
        found, size = _P(), wintypes.DWORD()
        if self._sessions.WTSQuerySessionInformationW(
                None, _WTS_CURRENT_SESSION, _WTS_SESSION_INFO_EX, ctypes.byref(found), ctypes.byref(size)):
            try:
                info = ctypes.cast(found, ctypes.POINTER(_SessionInfo)).contents
                if info.SessionState != _WTS_ACTIVE:
                    return "session_not_active"
                if info.SessionFlags == _WTS_LOCKED:
                    return "screen_locked"
            finally:
                self._sessions.WTSFreeMemory(found)
        desktop = self._user.OpenInputDesktop(0, False, _READ_OBJECTS)
        if not desktop:
            return "secure_desktop"  # the administrator prompt or the Ctrl+Alt+Del screen
        try:
            name = ctypes.create_unicode_buffer(256)
            _need(self._user.GetUserObjectInformationW(
                desktop, _OBJECT_NAME, name, ctypes.sizeof(name), None))
        finally:
            self._user.CloseDesktop(desktop)
        return None if name.value.lower() == "default" else "other_desktop"

    def layout(self) -> Layout:
        scale = _library("shcore", {
            "GetDpiForMonitor": (ctypes.c_long, _P, ctypes.c_int, _P, _P)}).GetDpiForMonitor
        handles: list[int] = []

        def seen(monitor: int, *_: Any) -> bool:
            handles.append(monitor)
            return True

        _need(self._user.EnumDisplayMonitors(None, None, self._monitor_call(seen), 0))
        monitors = []
        for handle in handles:
            info, across, down = _MonitorInfo(), wintypes.UINT(), wintypes.UINT()
            info.cbSize = ctypes.sizeof(info)
            _need(self._user.GetMonitorInfoW(handle, ctypes.byref(info)))
            _need(scale(handle, 0, ctypes.byref(across), ctypes.byref(down)) == 0)
            place = info.rcMonitor
            monitors.append(Monitor(place.left, place.top, place.right, place.bottom, across.value,
                                    bool(info.dwFlags & 1)))
        return Layout(tuple(monitors))

    def foreground_monitor(self, layout: Layout) -> Monitor | None:
        """Return the monitor with the largest overlap with the foreground window."""
        window = self._user.GetForegroundWindow()
        if not window:
            return None
        rectangle = wintypes.RECT()
        if not self._user.GetWindowRect(window, ctypes.byref(rectangle)):
            return None
        def overlap(monitor: Monitor) -> int:
            width = max(0, min(rectangle.right, monitor.right) - max(rectangle.left, monitor.left))
            height = max(0, min(rectangle.bottom, monitor.bottom) - max(rectangle.top, monitor.top))
            return width * height
        best = max(layout.monitors, key=overlap)
        return best if overlap(best) else None

    def grab(self, layout: Layout) -> bytes:
        """The desktop's pixels, four bytes each (blue, green, red, nothing), top row first."""
        header = _BitmapHeader(biSize=ctypes.sizeof(_BitmapHeader), biWidth=layout.width,
                               biHeight=-layout.height, biPlanes=1, biBitCount=32)
        screen = _need(self._user.GetDC(None))
        memory = bitmap = before = None
        try:
            memory = _need(self._gdi.CreateCompatibleDC(screen))
            bits = _P()
            bitmap = _need(self._gdi.CreateDIBSection(
                screen, ctypes.byref(header), 0, ctypes.byref(bits), None, 0))
            before = _need(self._gdi.SelectObject(memory, bitmap))
            for m in layout.monitors:
                _need(self._gdi.BitBlt(memory, m.left - layout.left, m.top - layout.top, m.right - m.left,
                                       m.bottom - m.top, screen, m.left, m.top, _COPY))
            self._gdi.GdiFlush()
            return ctypes.string_at(bits, layout.width * layout.height * 4)
        finally:
            if before:
                self._gdi.SelectObject(memory, before)
            if bitmap:
                self._gdi.DeleteObject(bitmap)
            if memory:
                self._gdi.DeleteDC(memory)
            self._user.ReleaseDC(None, screen)

    def jpeg(self, pixels: bytes, width: int, height: int, quality: int) -> bytes:
        """One JPEG of those pixels, made in memory by GDI+."""
        if len(pixels) != width * height * 4:
            raise OSError("the pixels do not fill the picture")
        plus, ole = ctypes.WinDLL("gdiplus"), ctypes.oledll.ole32
        plus.GdiplusShutdown.argtypes, plus.GdiplusShutdown.restype = [ctypes.c_size_t], None
        plus.GdipCreateBitmapFromScan0.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                   ctypes.c_char_p, _P]
        plus.GdipSaveImageToStream.argtypes = [_P, _P, _P, _P]
        plus.GdipDisposeImage.argtypes = [_P]
        session, start = ctypes.c_size_t(), _GdiplusStart(1, None, False, False)
        _need(plus.GdiplusStartup(ctypes.byref(session), ctypes.byref(start), None) == 0)
        picture, stream = _P(), _P()
        try:
            _need(plus.GdipCreateBitmapFromScan0(width, height, width * 4, _RGB32, pixels,
                                                 ctypes.byref(picture)) == 0)
            ole.CreateStreamOnHGlobal(None, True, ctypes.byref(stream))
            level = ctypes.c_uint32(quality)
            how = _EncoderParameters(1)
            how.Parameter[0] = _EncoderParameter(_guid("{1D5BE4B5-FA4A-452D-9CDD-5DB35105E7EB}"), 1,
                                                 _LONG_VALUE, ctypes.addressof(level))
            _need(plus.GdipSaveImageToStream(picture, stream,
                                             ctypes.byref(_guid("{557CF401-1A04-11D3-9A73-0000F81EF32E}")),
                                             ctypes.byref(how)) == 0)
            end = ctypes.c_uint64()
            _method(stream, 5, ctypes.HRESULT, ctypes.c_int64, wintypes.DWORD, _P)(0, 2, ctypes.byref(end))
            memory = _P()
            ole.GetHGlobalFromStream(stream, ctypes.byref(memory))
            place = _need(self._kernel.GlobalLock(memory))
            try:
                return ctypes.string_at(place, end.value)
            finally:
                self._kernel.GlobalUnlock(memory)
        finally:
            if stream:
                _method(stream, 2, ctypes.c_ulong)()
            if picture:
                plus.GdipDisposeImage(picture)
            plus.GdiplusShutdown(session)

    # -- who would receive the input ------------------------------------------------------------
    def window_at(self, x: int, y: int) -> int | None:
        return self._user.WindowFromPoint(wintypes.POINT(x, y))

    def foreground(self) -> int | None:
        return self._user.GetForegroundWindow()

    def _integrity(self, process: Any) -> int | None:
        """The process's integrity level, or None when this user may not even ask."""
        token = _P()
        if not self._security.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            size, room = wintypes.DWORD(), ctypes.create_string_buffer(256)
            _need(self._security.GetTokenInformation(token, _TOKEN_INTEGRITY, room, ctypes.sizeof(room),
                                                     ctypes.byref(size)))
            sid = ctypes.cast(room, ctypes.POINTER(_SidAndAttributes)).contents.Sid
            last = self._security.GetSidSubAuthorityCount(sid).contents.value - 1
            return self._security.GetSidSubAuthority(sid, last).contents.value
        finally:
            self._kernel.CloseHandle(token)

    def higher_rights(self, window: int) -> bool:
        """Whether that window's program outranks this one; one that may not be asked does."""
        number = wintypes.DWORD()
        _need(self._user.GetWindowThreadProcessId(window, ctypes.byref(number)))
        process = self._kernel.OpenProcess(_QUERY_LIMITED, False, number)
        if not process:
            return True
        try:
            theirs = self._integrity(process)
        finally:
            self._kernel.CloseHandle(process)
        mine = self._integrity(self._kernel.GetCurrentProcess())
        return theirs is None or mine is None or theirs > mine

    # -- the pointer and the keys -----------------------------------------------------------------
    def anything_held(self) -> bool:
        return any(self._user.GetAsyncKeyState(code) & 0x8000 for code in _HELD_KEYS)

    def buttons_swapped(self) -> bool:
        return bool(self._user.GetSystemMetrics(_SWAPPED_BUTTONS))

    def pointer(self) -> tuple[int, int]:
        point = wintypes.POINT()
        _need(self._user.GetCursorPos(ctypes.byref(point)))
        return point.x, point.y

    def _record(self, event: tuple) -> _Input:
        kind, what, up, *rest = event
        if kind == "move":
            return _Input(type=0, mi=_Mouse(dx=what[0], dy=what[1], dwFlags=_MOVE_TO))
        if kind == "button":
            return _Input(type=0, mi=_Mouse(dwFlags=_BUTTONS[what, up]))
        if kind == "wheel":
            return _Input(type=0, mi=_Mouse(mouseData=what, dwFlags=_WHEEL))
        flags = _KEY_UP if up else 0
        if kind == "char":
            return _Input(type=1, ki=_Key(wScan=what, dwFlags=flags | _KEY_UNICODE))
        return _Input(type=1, ki=_Key(wVk=what, wScan=self._user.MapVirtualKeyW(what, 0),
                                      dwFlags=flags | (_KEY_EXTENDED if rest[0] else 0)))

    def send(self, events: list[tuple]) -> int:
        """Hand the events to Windows in one call; how many of them it took."""
        records = (_Input * len(events))(*(self._record(event) for event in events))
        return self._user.SendInput(len(events), records, ctypes.sizeof(_Input))
