"""#7065 (c) stage 2 — the helper process that runs in the logged-in user session.

This is the entry point that actually runs as the interactive user. It opens the
local named pipe and hands authenticated requests to the stage-1 contract in
:mod:`claw_connect.user_session_helper`. Nothing about validation is re-implemented
here: ``parse_request``, ``verify_nonce``, ``ReplayGuard`` and ``serve_one`` are the
stage-1 functions, called unchanged.

Three facts shape this module:

* **One request, one process — for commands.** A command request never reuses a
  child. Authenticated attachments run their Job Objects side by side when profile
  admission is available; storage failure falls back to the legacy command lock.
  Since #7065 stage 3 each connection is served on its own thread, because a
  session operation (``shell=session``) is a short question to a program the
  helper already keeps and must be answered while a long command is still running.

* **The pipe is local and narrow.** ``\\\\.\\pipe\\padiem-user-helper-<device_id>``
  with an explicit DACL: SYSTEM and the one user this helper runs as. There is no
  network listener, no port, and nothing reachable from off the machine. The ACL
  is set at creation time rather than afterwards, so the pipe is never briefly
  open to everyone.

* **Frames are length-prefixed.** A pipe is a byte stream, and the agent keeps its
  end open to read the reply, so "read until EOF" would deadlock. Every frame is a
  4-byte big-endian length followed by that many bytes of JSON. The same framing
  is used by the SYSTEM side in :mod:`claw_connect.user_session_delegation`.

The helper is started at user logon by a scheduled task (ONLOGON, ``Limited``
run level) — see :mod:`claw_connect.user_helper_registration`. It is not a
service and it never runs as SYSTEM.
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .user_session_helper import (
    SHELL_SESSION,
    STAGE2_SHELLS,
    build_argv,
    HelperReply,
    ReplayGuard,
    Runner,
    UserHelperError,
    USER_HELPER_BAD_REPLY,
    USER_HELPER_BAD_REQUEST,
    USER_HELPER_REFUSED,
    USER_HELPER_TIMEOUT,
    error_reply,
    parse_request,
    pipe_name,
    run_process,
    serve_one,
    verify_nonce,
    working_directory,
)
from .helper_job_cleanup import schedule_helper_job_cleanup
from .user_command_admission import production_admission
from .user_command_attachment import CommandAttachments
from .helper_child_process import ChildJobError, launch_helper_child
from .swallowed_failure_log import log_swallowed_failure
from .user_session_manager import SessionManager
from .user_helper_peer import (
    PEER_IDENTITY_UNAVAILABLE,
    PEER_REASON_CODES,
    verify_system_pipe_client,
)

_LOG = logging.getLogger(__name__)

#: Frame ceiling. A request is a command line plus a little metadata, and a reply
#: is two Base64 bodies; this bounds a malformed peer without bounding real work.
MAX_FRAME_BYTES = 2 * 1024 * 1024
#: #7106: a peer may connect and then say nothing (an executor restart, a killed
#: client). Without this window the helper sits in ReadFile forever, its single
#: accept slot stays occupied, and every later request queues behind a dead one.
REQUEST_READ_TIMEOUT_SECONDS = 5.0
#: While a stage-2 command runs, the helper sends this heartbeat so the SYSTEM
#: client can tell "still working" from "helper died after accepting". The
#: heartbeat is about liveness, not about how long a command may run.
HEARTBEAT_SECONDS = 5.0
#: How long one accept waits before the loop re-checks its stop condition. A
#: helper that is asked to stop must not sit in a blocking accept forever.
ACCEPT_POLL_SECONDS = 0.5
#: The pipe's own buffer. Large enough for one frame, so a writer never blocks
#: mid-frame on a healthy connection.
PIPE_BUFFER_BYTES = 64 * 1024
#: #7107: one output frame carries at most this much raw stdout/stderr. The
#: 2 MiB frame cap is a chunk size, not a total-output cap.
STREAM_CHUNK_BYTES = 512 * 1024
#: #7065 stage 3: how many connections are served at once. One past this is
#: served by the accept loop itself, so a flood degrades to the old serial
#: behaviour instead of growing threads without bound.
MAX_CONNECTION_THREADS = 8


# ---------------------------------------------------------------------------
# Framing. One length prefix, one JSON body. Shared with the SYSTEM side.
# ---------------------------------------------------------------------------
def encode_frame(payload: dict[str, Any]) -> bytes:
    """Serialise one frame: 4-byte big-endian length, then UTF-8 JSON.

    ``ensure_ascii`` keeps the bytes ASCII, which is the same rule the stage-1
    reply frame follows: a codepage can never destroy an answer that is already
    ASCII on the wire.
    """
    body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    if len(body) > MAX_FRAME_BYTES:
        raise UserHelperError(USER_HELPER_BAD_REQUEST, "the frame is too large to send")
    return struct.pack(">I", len(body)) + body


def read_frame(read_exact: Callable[[int], bytes], *,
               header: bytes | None = None) -> dict[str, Any]:
    """Read one frame using a caller-supplied exact-read.

    ``read_exact`` returns exactly the requested number of bytes or raises. A
    short read is a broken connection, not a short frame: a partial body must
    never be parsed as if it were complete. The server supplies its previously
    read ``header`` only after identifying the peer and reverting to itself.
    """
    if header is None:
        header = read_exact(4)
    if len(header) != 4:
        raise UserHelperError(USER_HELPER_BAD_REPLY, "the frame header was cut short")
    (length,) = struct.unpack(">I", header)
    if length == 0 or length > MAX_FRAME_BYTES:
        raise UserHelperError(USER_HELPER_BAD_REPLY, "the frame length is out of range")
    body = read_exact(length)
    if len(body) != length:
        raise UserHelperError(USER_HELPER_BAD_REPLY, "the frame body was cut short")
    try:
        payload = json.loads(body.decode("utf-8"))
    except Exception as bad:
        raise UserHelperError(USER_HELPER_BAD_REPLY, "the frame is not readable JSON") from bad
    if not isinstance(payload, dict):
        raise UserHelperError(USER_HELPER_BAD_REPLY, "the frame is not an object")
    return payload


# ---------------------------------------------------------------------------
# The connection seam. Tests supply their own; production uses the Windows pipe.
# ---------------------------------------------------------------------------
class Connection(Protocol):
    """One accepted pipe connection."""

    def read_exact(self, size: int) -> bytes: ...
    def write_all(self, data: bytes) -> None: ...
    def close(self) -> None: ...


class Listener(Protocol):
    """A pipe that yields one connection per request."""

    def accept(self, timeout_seconds: float) -> Connection | None: ...
    def close(self) -> None: ...


def verify_system_peer(connection: Connection) -> str | None:
    """Production verifier: missing handles and unavailable APIs fail closed."""
    handle = getattr(connection, "_handle", None)
    if handle is None or _is_invalid_handle(handle):
        return PEER_IDENTITY_UNAVAILABLE
    return verify_system_pipe_client(handle)


# ---------------------------------------------------------------------------
# Windows named pipe, created with an explicit DACL.
# ---------------------------------------------------------------------------
#: ``D:`` a DACL that grants nothing implicitly, then two explicit grants:
#: ``SY`` = LocalSystem (the agent that forwards), ``OW`` = the object owner,
#: which is the user this helper runs as. ``OW`` is used rather than a looked-up
#: SID because the owner of a pipe created by this process is exactly that user,
#: and it cannot drift from the account the task was registered for.
PIPE_SDDL = "D:(A;;GA;;;SY)(A;;GA;;;OW)"

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_PIPE_ACCESS_DUPLEX = 0x00000003
#: The flag that fails a create when any instance of the pipe name already
#: exists. Only the first instance of a listener carries it: later instances
#: of the same listener would fail against the listener's own open instance.
_FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
_PIPE_TYPE_BYTE = 0x00000000
_PIPE_READMODE_BYTE = 0x00000000
_PIPE_WAIT = 0x00000000
#: A listening instance is created non-blocking so that waiting for a client can be bounded (#9308). A blocking
#: ConnectNamedPipe ignores every timeout: an idle helper then never reached its loop again, so it could neither
#: announce readiness to the updater nor hear its request to stop. An accepted connection is switched back to
#: blocking before anyone reads or writes it.
_PIPE_NOWAIT = 0x00000001
_PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
_PIPE_UNLIMITED_INSTANCES = 255
_ERROR_INVALID_PARAMETER = 87
_ERROR_PIPE_CONNECTED = 535
_ERROR_PIPE_LISTENING = 536
_ACCEPT_POLL_INTERVAL_SECONDS = 0.02  # tier-limit-keep: 4 접속 대기 확인 간격(바쁜 대기 방지)
_ERROR_BROKEN_PIPE = 109
_ERROR_NO_DATA = 232
_ERROR_SEM_TIMEOUT = 121


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", ctypes.c_ulong),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", ctypes.c_int),
    ]


def _is_invalid_handle(handle: Any) -> bool:
    try:
        value = handle.value if hasattr(handle, "value") else int(handle)
    except Exception:
        return not handle
    return value in (0, -1, (1 << 64) - 1)


def _kernel32():
    if sys.platform != "win32":
        raise UserHelperError(USER_HELPER_REFUSED, "named pipes exist on Windows only")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        kernel.CreateNamedPipeW.restype = ctypes.c_void_p
        kernel.CreateNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
                                            ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
        kernel.ConnectNamedPipe.restype = ctypes.c_int
        kernel.ConnectNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel.ReadFile.restype = ctypes.c_int
        kernel.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
        kernel.WriteFile.restype = ctypes.c_int
        kernel.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
        kernel.PeekNamedPipe.restype = ctypes.c_int
        kernel.PeekNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong,
                                         ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
        kernel.SetNamedPipeHandleState.restype = ctypes.c_int
        kernel.SetNamedPipeHandleState.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong),
                                                   ctypes.c_void_p, ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.WaitNamedPipeW.restype = ctypes.c_int
        kernel.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong]
        kernel.CreateFileW.restype = ctypes.c_void_p
        kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
                                       ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    except Exception:
        pass
    return kernel


def build_security_attributes(sddl: str = PIPE_SDDL):
    """Build the SECURITY_ATTRIBUTES that carry the pipe's DACL.

    Returns ``(attributes, descriptor)``. The descriptor is returned so the
    caller keeps it alive for as long as the attributes are in use: freeing it
    early would leave the pipe with a dangling security descriptor.
    """
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    try:
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = ctypes.c_int
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p,
        ]
    except Exception:
        pass
    descriptor = ctypes.c_void_p()
    converted = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        ctypes.c_wchar_p(sddl), 1, ctypes.byref(descriptor), None,
    )
    if not converted:
        error = ctypes.get_last_error()
        raise UserHelperError(USER_HELPER_REFUSED, f"the pipe DACL could not be built (winerr={error})")
    attributes = _SecurityAttributes()
    attributes.nLength = ctypes.sizeof(_SecurityAttributes)
    attributes.lpSecurityDescriptor = descriptor
    attributes.bInheritHandle = 0
    return attributes, descriptor


class WindowsPipeConnection:
    """One connected pipe instance."""

    def __init__(self, handle: Any, release: Any = None) -> None:
        self._handle = handle
        self._kernel = _kernel32()
        # The listener that created this instance closes it, so it can keep
        # count of its own open instances (see ``WindowsPipeListener``).
        self._release = release

    def read_exact(self, size: int) -> bytes:
        buffer = ctypes.create_string_buffer(size)
        read = ctypes.c_ulong(0)
        ok = self._kernel.ReadFile(
            self._handle, buffer, size, ctypes.byref(read), None,
        )
        if not ok:
            error = ctypes.get_last_error()
            if error in (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA):
                return b""
            raise UserHelperError(USER_HELPER_BAD_REPLY, f"the pipe read failed (winerr={error})")
        return buffer.raw[: read.value]

    def _available(self) -> int:
        """Bytes already in the pipe, without consuming them."""
        total = ctypes.c_ulong(0)
        ok = self._kernel.PeekNamedPipe(
            self._handle, None, 0, None, ctypes.byref(total), None,
        )
        if not ok:
            error = ctypes.get_last_error()
            if error in (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA):
                return 0
            raise UserHelperError(
                USER_HELPER_BAD_REPLY, f"the pipe peek failed (winerr={error})")
        return total.value

    def read_exact_bounded(self, size: int) -> bytes:
        """Read one frame's bytes, or refuse if the peer stops mid-frame.

        The stage-2 client writes the 4-byte prefix and the body as two writes.
        A client killed between them used to leave the helper blocked in
        ``ReadFile`` for the rest of the body toward a hole that never fills.
        ``PeekNamedPipe`` lets this read the bytes that are already there and
        give up on a peer that stopped, so one half-frame cannot wedge the
        helper's only accept slot.
        """
        deadline = time.monotonic() + REQUEST_READ_TIMEOUT_SECONDS
        collected = bytearray()
        while len(collected) < size:
            available = self._available()
            if available <= 0:
                if time.monotonic() >= deadline:
                    raise UserHelperError(
                        USER_HELPER_TIMEOUT, "the request frame stopped mid-way")
                time.sleep(0.05)
                continue
            chunk = self.read_exact(min(available, size - len(collected)))
            if not chunk:
                raise UserHelperError(
                    USER_HELPER_BAD_REPLY, "the pipe closed before the frame was complete")
            collected.extend(chunk)
        return bytes(collected)

    def wait_readable(self, timeout_seconds: float) -> None:
        """Wait for the first byte of a frame, or refuse after the window.

        ``PeekNamedPipe`` is what makes this bounded without touching the
        blocking ``ReadFile`` below: a peer that connected and sent nothing is
        refused here, and the helper's serial accept loop moves on. A closed
        peer is a refusal with no reply, not a broken pipe that ends the loop.
        """
        deadline = time.monotonic() + float(timeout_seconds)
        while True:
            available = ctypes.c_ulong(0)
            ok = self._kernel.PeekNamedPipe(
                self._handle, None, 0, None, ctypes.byref(available), None,
            )
            if not ok:
                error = ctypes.get_last_error()
                if error in (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA):
                    raise UserHelperError(
                        USER_HELPER_BAD_REPLY, "the pipe closed before a request arrived")
                raise UserHelperError(
                    USER_HELPER_BAD_REPLY, f"the pipe peek failed (winerr={error})")
            if available.value > 0:
                return
            if time.monotonic() >= deadline:
                raise UserHelperError(
                    USER_HELPER_TIMEOUT, "no request frame arrived in time")
            time.sleep(0.05)

    def peer_closed(self) -> bool:
        """Whether the client end is gone, without consuming a byte."""
        total = ctypes.c_ulong(0)
        ok = self._kernel.PeekNamedPipe(
            self._handle, None, 0, None, ctypes.byref(total), None,
        )
        if ok:
            return False
        return ctypes.get_last_error() in (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA)

    def write_all(self, data: bytes) -> None:
        written = ctypes.c_ulong(0)
        ok = self._kernel.WriteFile(
            self._handle, data, len(data), ctypes.byref(written), None,
        )
        if not ok or written.value != len(data):
            error = ctypes.get_last_error()
            raise UserHelperError(USER_HELPER_BAD_REPLY, f"the pipe write failed (winerr={error})")

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle and not _is_invalid_handle(handle):
            if self._release is not None:
                self._release(handle)
            else:
                self._kernel.CloseHandle(handle)


class WindowsPipeListener:
    """The helper's listening pipe: one instance per accepted request.

    A named pipe instance serves one connection, so each accept creates the next
    instance before returning. That is also what keeps the helper serial: there
    is never a second instance waiting while a request is being served.
    """

    def __init__(self, device_id: str, *, sddl: str = PIPE_SDDL) -> None:
        self._name = pipe_name(device_id)
        self._kernel = _kernel32()
        self._attributes, self._descriptor = build_security_attributes(sddl)
        # How many instances of the name this listener holds open right now:
        # the one waiting for a client plus every accepted connection still
        # being served (connections are served on worker threads). The name is
        # only safely ours while that count is above zero.
        self._live = 0
        self._live_lock = threading.Lock()
        self._first_instance = True
        self._handle = self._create_instance()

    def _release_instance(self, handle) -> None:
        """Close one of this listener's instances and count it out.

        Count and close happen under the same lock a create takes, so a create
        never sees "an instance is still open" for a handle that is already
        closed, nor the reverse.
        """
        with self._live_lock:
            self._kernel.CloseHandle(handle)
            self._live -= 1

    def _create_instance(self):
        with self._live_lock:
            return self._create_instance_locked()

    def _create_instance_locked(self):
        # Whenever this listener holds no open instance, the next create is a
        # "first instance" again, not only at start: if every instance was
        # closed (a failed pre-create followed by the last connection ending),
        # another local account could have created the name in the gap, and a
        # create without the flag would then join that account's pipe.
        self._first_instance = self._live == 0
        open_mode = _PIPE_ACCESS_DUPLEX
        if self._first_instance:
            # The first instance claims the name: if anything — another local
            # account's pre-created pipe, a second helper — already owns it,
            # the create fails and the helper refuses to start instead of
            # serving on somebody else's DACL.
            open_mode |= _FILE_FLAG_FIRST_PIPE_INSTANCE
        handle = self._kernel.CreateNamedPipeW(
            ctypes.c_wchar_p("\\\\.\\pipe\\" + self._name),
            open_mode,
            _PIPE_TYPE_BYTE | _PIPE_READMODE_BYTE | _PIPE_NOWAIT | _PIPE_REJECT_REMOTE_CLIENTS,
            _PIPE_UNLIMITED_INSTANCES,
            PIPE_BUFFER_BYTES,
            PIPE_BUFFER_BYTES,
            0,
            ctypes.byref(self._attributes),
        )
        if _is_invalid_handle(handle):
            error = ctypes.get_last_error()
            if self._first_instance:
                raise UserHelperError(
                    USER_HELPER_REFUSED,
                    f"the helper pipe name is already taken; not starting (winerr={error})")
            raise UserHelperError(USER_HELPER_REFUSED, f"the helper pipe could not be created (winerr={error})")
        self._live += 1
        self._first_instance = False
        return handle

    def accept(self, timeout_seconds: float) -> Connection | None:
        """Wait for one connection, or return ``None`` when the wait expired."""
        if self._handle is None or _is_invalid_handle(self._handle):
            self._handle = self._create_instance()
        deadline = time.monotonic() + float(timeout_seconds)
        while True:
            connected = self._kernel.ConnectNamedPipe(self._handle, None)
            if connected:
                break
            error = ctypes.get_last_error()
            if error == _ERROR_PIPE_CONNECTED:
                # A client connected between create and connect: already served.
                break
            if error in (_ERROR_PIPE_LISTENING, _ERROR_SEM_TIMEOUT):
                # Nobody has connected yet: wait a little, and give control back once the window is over.
                if time.monotonic() >= deadline:
                    return None
                time.sleep(_ACCEPT_POLL_INTERVAL_SECONDS)
                continue
            if error == _ERROR_NO_DATA:
                # A client connected and left again before this look (a busy PC makes that gap long). This
                # instance answers the same for ever, so it is replaced; nothing is wrong with the pipe.
                self._replace_instance()
                return None
            self.close()
            raise UserHelperError(USER_HELPER_REFUSED, f"the pipe accept failed (winerr={error})")
        # From here on the connection behaves as it always did: reads and writes block.
        wait_mode = ctypes.c_ulong(_PIPE_WAIT)
        if not self._kernel.SetNamedPipeHandleState(self._handle, ctypes.byref(wait_mode), None, None):
            error = ctypes.get_last_error()
            self.close()
            raise UserHelperError(USER_HELPER_REFUSED, f"the pipe could not be made blocking (winerr={error})")
        connection = WindowsPipeConnection(self._handle, release=self._release_instance)
        # The instance now belongs to the connection; prepare next if possible.
        self._handle = None
        try:
            self._handle = self._create_instance()
        except UserHelperError:
            # Do not fail the already-accepted connection; listener can recreate on next accept.
            self._handle = None
        return connection

    def _replace_instance(self) -> None:
        """A new waiting instance first, then the old one goes: the name is held all the way."""
        used, self._handle = self._handle, None
        try:
            self._handle = self._create_instance()
        finally:
            self._release_instance(used)

    def close(self) -> None:
        """Give up the waiting instance. A later accept opens a new one, first again if none is left."""
        handle, self._handle = self._handle, None
        if handle and not _is_invalid_handle(handle):
            self._release_instance(handle)


# ---------------------------------------------------------------------------
# The serve loop.
# ---------------------------------------------------------------------------
@dataclass
class ServeStats:
    """What one helper run actually did. Counts only, never command text."""

    served: int = 0
    refused: int = 0
    #: The last time the pipe could not take a client; the helper stayed up and opened it again.
    last_error: str = ""
    #: Why the loop ended: "stopped", "update" or "finished". A pipe that fails is not a reason.
    ended: str = ""


class _FrameWriter:
    """One writer for one connection, shared by the serve thread and heartbeat.

    A start frame and a heartbeat go out while ``serve_one`` runs. Two threads
    writing frames interleaved would corrupt the 4-byte prefix, so every frame
    takes this lock; a failed write marks the peer gone and is never retried.
    """

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self._lock = threading.Lock()
        self.gone = threading.Event()

    def send(self, payload: dict[str, Any]) -> bool:
        with self._lock:
            if self.gone.is_set():
                return False
            try:
                self._connection.write_all(encode_frame(payload))
                return True
            except Exception:
                self.gone.set()
                return False


def _heartbeat_frames(writer: _FrameWriter, request_id: str, stop: threading.Event) -> None:
    """Say "still working" until the command ends or the peer disappears."""
    count = 0
    while not stop.wait(HEARTBEAT_SECONDS):
        count += 1
        if not writer.send({
            "request_id": request_id, "status": "running", "heartbeat": count,
        }):
            return


@contextmanager
def _command_turn(connection: Connection, request_id: str, lock: Any):
    """Take this helper's one legacy command turn; say "queued" while waiting for it.

    The SYSTEM client ends a connection that goes quiet (a frame window and a
    first-frame window), and a command that waits behind another one is quiet.
    Until it gets its turn, it sends a ``running`` frame marked ``queued`` right
    away and again every heartbeat. A client that does not know the mark treats the
    frame as a heartbeat. Nothing here limits how long the turn takes. It yields
    False when the client went away first, and then the lock is not held.
    """
    acquire = getattr(lock, "acquire", None)
    if not callable(acquire):
        with lock:
            yield True
        return
    held = bool(acquire(blocking=False))
    if not held:
        writer = _FrameWriter(connection)
        queued = 0
        while not _peer_closed(connection):
            queued += 1
            if not writer.send({"request_id": request_id, "status": "running",
                                "queued": True, "heartbeat": queued}):
                break
            held = bool(acquire(timeout=HEARTBEAT_SECONDS))
            if held:
                break
    try:
        yield held
    finally:
        if held:
            lock.release()


def handle_connection(connection: Connection, *, secret: bytes,
                      guard: ReplayGuard, runner: Runner = run_process,
                      sessions: SessionManager | None = None,
                      command_lock: Any = None,
                      attachments: CommandAttachments | None = None,
                      peer_verifier: Callable[[Connection], str | None] | None = None) -> str:
    """Serve exactly one request on one connection and close it.

    Returns the outcome label for the caller's counter. The request is parsed and
    authenticated by the stage-1 functions; a frame that fails either check
    produces a refusal reply and no process.

    ``sessions`` answers ``shell=session`` requests; without one they are
    refused. ``command_lock`` keeps legacy command requests serial now that
    connections have their own threads; authenticated attachments use their
    per-dispatch admission instead, and a session operation never waits for either.
    ``peer_verifier`` is a code-only test seam; the default always uses the
    connected Windows client's token identity.
    """
    request_id = ""
    try:
        # #7106: a connection that never sends a frame is the stale half-open
        # peer that used to wedge the helper forever. Refuse it with no reply so
        # the next request can be accepted; fakes without the seam keep the old
        # behaviour and are only used by unit tests.
        waiter = getattr(connection, "wait_readable", None)
        if callable(waiter):
            try:
                waiter(REQUEST_READ_TIMEOUT_SECONDS)
            except UserHelperError:
                return "refused"
        bounded = getattr(connection, "read_exact_bounded", None)
        reader = bounded if callable(bounded) else connection.read_exact
        # Windows requires a read before pipe impersonation. Consume only the
        # fixed header; do not interpret even its length until after reversion.
        try:
            header = reader(4)
        except Exception:
            _LOG.warning("peer_header_unavailable")
            return "refused"
        verifier = peer_verifier if peer_verifier is not None else verify_system_peer
        try:
            reason = verifier(connection)
        except Exception:
            reason = PEER_IDENTITY_UNAVAILABLE
        if reason is not None:
            # The allowlist prevents exception details, SIDs, names or payloads
            # entering the helper's log, including from a test verifier.
            code = (reason if isinstance(reason, str) and reason in PEER_REASON_CODES
                    else PEER_IDENTITY_UNAVAILABLE)
            _LOG.warning("%s", code)
            return "refused"
        payload = read_frame(reader, header=header)
        request_id = str(payload.get("request_id", ""))
        has_control = attachments is not None and "job_control" in payload
        control = payload.pop("job_control") if has_control else None
        request = parse_request(payload)
        if not verify_nonce(secret, request):
            reply = error_reply(request.request_id, USER_HELPER_REFUSED,
                                detail="the request nonce did not verify")
            connection.write_all(encode_frame(reply.to_frame()))
            return "refused"
        if has_control:
            return attachments.serve(connection, request, control, secret=secret, guard=guard,
                                     run=_serve_streaming, command_lock=command_lock,
                                     encode=encode_frame, heartbeat=HEARTBEAT_SECONDS)
        accepted = (guard.accept(request.request_id) if attachments is None
                    else attachments.accept_legacy(request.request_id, guard))
        if not accepted:
            reply = error_reply(request.request_id, USER_HELPER_REFUSED,
                                detail="this request id was already served")
            connection.write_all(encode_frame(reply.to_frame()))
            return "refused"
        if request.shell == SHELL_SESSION:
            return _serve_session(connection, request, sessions)
        if command_lock is not None:
            with _command_turn(connection, request.request_id, command_lock) as turn:
                if not turn or _peer_closed(connection):
                    # The client gave up while this command waited its turn.
                    # A command nobody is waiting for is not started at all.
                    return "refused"
                return _serve_command(connection, request, secret=secret, runner=runner)
        return _serve_command(connection, request, secret=secret, runner=runner)
    except UserHelperError as refused:
        # A malformed frame still gets an answer when the request id is known,
        # so the agent is never left waiting on a pipe that will not speak.
        try:
            reply = error_reply(request_id, refused.code, detail=refused.detail)
            connection.write_all(encode_frame(reply.to_frame()))
        except Exception:
            pass
        return "refused"
    finally:
        connection.close()


def _serve_session(connection: Connection, request,
                   sessions: SessionManager | None) -> str:
    """Answer one session operation in one final frame.

    The manager's reply — a header line, then the output — is the frame's
    ``stdout_b64``, and its 0/1 is the frame's ``exit_code``. That is the
    shape the SYSTEM client already relays unchanged, so a session operation
    needs nothing new on that side. A session-level refusal is still a
    ``status: ok`` frame: only a helper that cannot answer at all refuses the
    frame itself.
    """
    started = time.monotonic()
    if sessions is None:
        reply = error_reply(request.request_id, USER_HELPER_REFUSED,
                            detail="sessions are not available on this helper")
    else:
        try:
            answer = sessions.handle_command(
                request.command, request_id=request.request_id, cwd=request.cwd)
        except Exception:  # noqa: BLE001 - one bad operation must not end the helper
            reply = error_reply(request.request_id, USER_HELPER_REFUSED,
                                detail="the session operation failed")
        else:
            reply = HelperReply(
                request_id=request.request_id, status="ok", exit_code=answer.exit_code,
                stdout=answer.to_body(),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
    connection.write_all(encode_frame(reply.to_frame()))
    return "served" if reply.status == "ok" else "refused"


def _serve_command(connection: Connection, request, *, secret: bytes,
                   runner: Runner) -> str:
    """Run one command request: the stage-1 and stage-2 paths, unchanged."""
    if request.shell in STAGE2_SHELLS:
        # #7107: production stage-2 commands stream their output and run
        # without a deadline. Tests that inject a runner keep the one-shot
        # seam below, so their framing contract is unchanged.
        if runner is run_process:
            return _serve_streaming(connection, request)
        # #7106: the SYSTEM client must be able to distinguish "the helper
        # took the request and is working" from "the helper accepted and
        # died". A start frame goes out before the child exists, and a
        # heartbeat every few seconds until it exits; neither limits how
        # long the command itself may run.
        writer = _FrameWriter(connection)
        writer.send({"request_id": request.request_id, "status": "started"})
        stop = threading.Event()
        pulses = threading.Thread(
            target=_heartbeat_frames, args=(writer, request.request_id, stop),
            daemon=True,
        )
        pulses.start()
        try:
            reply = serve_one(request, secret=secret, runner=runner)
        finally:
            stop.set()
            pulses.join(timeout=1)
        writer.send(reply.to_frame())
    else:
        reply = serve_one(request, secret=secret, runner=runner)
        connection.write_all(encode_frame(reply.to_frame()))
    return "served" if reply.status == "ok" else "refused"


def _peer_closed(connection: Connection) -> bool:
    """Whether the SYSTEM peer has already gone away."""
    probe = getattr(connection, "peer_closed", None)
    try:
        return bool(probe()) if callable(probe) else False
    except Exception:
        return True


def _kill_process_tree(process: subprocess.Popen, job=None) -> None:
    """End the command and its children — by job, else by the spawn handle.

    The job ends every process the child started, however PIDs were reused in
    the meantime. Without a job, ``Popen.kill`` is still ``TerminateProcess``
    on the handle taken at creation, so a recycled PID cannot redirect it.
    There is deliberately no ``taskkill /T`` here: it picks children by parent
    PID value, and a reused PID makes that somebody else's process tree.
    """
    if job is not None:
        try:
            if job.terminate_tree():
                return
        except Exception:
            pass
    try:
        process.kill()
    except Exception:
        pass


def _serve_streaming(connection: Connection | None, request, *, attachment=None,
                     on_started: Callable[[], None] | None = None,
                     on_finished: Callable[[str, int | None], None] | None = None) -> str:
    """#7107: run one stage-2 command, stream its output, and never time it out.

    Legacy commands use the connection as their lifetime. An authenticated
    attachment keeps the output and child independently of its pipe readers.
    Its stop event ends the same Windows job that started with the child.
    """
    request_id = request.request_id
    writer = attachment or _FrameWriter(connection)
    stop_child = attachment.stop if attachment is not None else writer.gone
    writer.send({"request_id": request_id, "status": "started"})
    started = time.monotonic()
    try:
        argv = build_argv(request)
        if stop_child.is_set():
            if on_finished is not None:
                on_finished("cancelled", None)
            writer.send({"request_id": request_id, "status": "cancelled", "exit_code": None})
            return "refused"
        process, job = launch_helper_child(
            argv, cwd=working_directory(request.cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0,
        )
    except UserHelperError as refused:
        writer.send(error_reply(request_id, refused.code, detail=refused.detail).to_frame())
        return "refused"
    except ChildJobError:
        writer.send(error_reply(request_id, USER_HELPER_REFUSED,
                                detail="the executable could not start inside its Windows job").to_frame())
        return "refused"
    except OSError:
        writer.send(error_reply(request_id, USER_HELPER_REFUSED,
                                detail="the executable is not on this PC").to_frame())
        return "refused"

    events: queue.Queue = queue.Queue()

    def pump(name: str, stream) -> None:
        try:
            while True:
                chunk = stream.read(STREAM_CHUNK_BYTES)
                if not chunk:
                    return
                events.put((name, chunk))
        finally:
            events.put((name, None))

    for name, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
        threading.Thread(target=pump, args=(name, stream), daemon=True).start()

    stop = threading.Event()
    pulses = None
    if attachment is None:
        pulses = threading.Thread(
            target=_heartbeat_frames, args=(writer, request_id, stop), daemon=True,
        )
        pulses.start()
    pending = 2
    stdout_bytes = stderr_bytes = 0
    cancelled = False
    try:
        if on_started is not None:
            on_started()
        while True:
            if not cancelled and stop_child.is_set():
                # An explicit stop controls a reattachable job. A legacy job
                # uses a failed heartbeat write as its disconnect signal.
                cancelled = True
                _kill_process_tree(process, job)
            if pending == 0:
                # Both streams have ended and nothing more is read: wait for the exit itself, which
                # ends this at once, and look at the stop between waits.
                try:
                    process.wait(timeout=ACCEPT_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    continue
            try:
                name, chunk = events.get(timeout=0.2)
            except queue.Empty:
                if process.poll() is not None and pending == 0:
                    break
                continue
            if chunk is None:
                pending -= 1
                if process.poll() is not None and pending == 0:
                    break
                continue
            if name == "stdout":
                stdout_bytes += len(chunk)
            else:
                stderr_bytes += len(chunk)
            writer.send({
                "request_id": request_id, "status": name,
                "data_b64": base64.b64encode(chunk).decode("ascii"),
            })
        exit_code = process.wait()
    finally:
        if pulses is not None:
            stop.set()
            pulses.join(timeout=1)
        if process.poll() is None:
            _kill_process_tree(process, job)
        if job is not None:
            # Kill-on-close: closing the last job handle ends anything the
            # child left behind, and the child is gone by now.
            job.close()
    final = {
        "request_id": request_id,
        "status": "cancelled" if cancelled else "ok",
        "exit_code": exit_code,
        "stdout_bytes": stdout_bytes,
        "stderr_bytes": stderr_bytes,
        "truncated": False,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }
    if on_finished is not None:
        on_finished("cancelled" if cancelled else "ok", exit_code)
    return "served" if writer.send(final) and not cancelled else "refused"


def serve_pipe(*, device_id: str, secret: bytes, listener: Listener | None = None,
               runner: Runner = run_process, max_requests: int | None = None,
               should_stop: Callable[[], bool] | None = None,
               sessions: SessionManager | None = None,
               peer_verifier: Callable[[Connection], str | None] | None = None,
               update_requested: Callable[[], bool] | None = None,
               still_working: Callable[[], bool] | None = None,
               announce_ready: Callable[[], None] | None = None) -> ServeStats:
    """Accept and serve requests until stopped.

    ``max_requests`` and ``should_stop`` exist so a test can run the real loop
    over a fake listener, and so the shipped helper can be asked to stop without
    being killed. Neither changes how a request is served. ``peer_verifier``
    can be injected only by Python callers, never by the shipped entry point.

    #7065 stage 3: each accepted connection is served on its own thread (up to
    ``MAX_CONNECTION_THREADS``). Attached commands use per-dispatch profile admission
    and run independently; unavailable storage keeps the serial fallback. The loop
    owns the session manager for this run: when the loop ends, every session it kept
    is ended with it. The returned counts cover every connection the loop accepted —
    it waits for the ones still being served.

    A pipe that fails never ends the loop: what runs, here and on the direct path, goes on, and the
    pipe is opened again after a pause that grows while it keeps failing. ``still_working`` says whether
    the direct path is running a job, which an update waits for like one of the pipe's.
    """
    if not isinstance(secret, (bytes, bytearray)) or not secret:
        raise UserHelperError(USER_HELPER_REFUSED, "the helper has no deployment secret")
    own_listener = listener is None
    active = listener or WindowsPipeListener(device_id)
    own_sessions = sessions is None
    session_manager = sessions if sessions is not None else SessionManager()
    guard = ReplayGuard()
    command_lock = threading.Lock()
    admission = production_admission() if listener is None else None
    attachments = CommandAttachments(admission=admission, command_lock=command_lock)
    cleanup_stop = schedule_helper_job_cleanup(admission.directory) if admission is not None else None
    stats = ServeStats()
    slots = threading.BoundedSemaphore(MAX_CONNECTION_THREADS)
    counter_lock = threading.Lock()
    in_flight = [0]
    workers: list[threading.Thread] = []
    pause_for = 0.0
    resume_at = 0.0

    def serve(connection: Connection, threaded: bool) -> None:
        try:
            outcome = handle_connection(
                connection, secret=bytes(secret), guard=guard, runner=runner,
                sessions=session_manager, command_lock=command_lock, attachments=attachments,
                peer_verifier=peer_verifier)
        except Exception:  # noqa: BLE001 - one broken connection must not end the helper
            outcome = "refused"
        with counter_lock:
            if outcome == "served":
                stats.served += 1
            else:
                stats.refused += 1
            in_flight[0] -= 1
        if threaded:
            slots.release()

    def told(ask: Callable[[], Any], stage: str) -> Any:
        """Ask one of the loop's own questions; a question that fails says nothing and ends nothing."""
        try:
            return ask()
        except Exception as failed:  # noqa: BLE001 - see above
            log_swallowed_failure(_LOG, event="user_helper_service", stage=stage, exc=failed)
            return None

    try:
        while True:
            if should_stop is not None and should_stop():
                stats.ended = "stopped"
                break
            with counter_lock:
                # No accept after the idle decision; existing workers and live
                # interactive sessions must be allowed to finish first.
                if (update_requested is not None and told(update_requested, "update_requested")
                        and in_flight[0] == 0 and not attachments.awaiting_delivery()
                        and not (still_working is not None and still_working())
                        and session_manager.close_when_idle()):
                    stats.ended = "update"
                    break
                begun = stats.served + stats.refused + in_flight[0]
            if max_requests is not None and begun >= max_requests:
                stats.ended = "finished"
                break
            pause = resume_at - time.monotonic()
            if pause > 0:
                # The pipe is closed for a moment; a stop and an update are still heard.
                time.sleep(min(pause, ACCEPT_POLL_SECONDS))
                continue
            if announce_ready is not None:
                told(announce_ready, "announce_ready")
            try:
                connection = active.accept(ACCEPT_POLL_SECONDS)
            except Exception as failed:  # noqa: BLE001 - whatever the pipe does, the helper stays
                if isinstance(failed, UserHelperError):
                    stats.last_error = f"{failed.code}: {failed.detail}" if failed.detail else failed.code
                else:
                    stats.last_error = type(failed).__name__
                if not pause_for:
                    _LOG.warning("helper_pipe state=down")
                # One look longer each time it fails again, never longer than a heartbeat.
                pause_for = min(pause_for + ACCEPT_POLL_SECONDS, HEARTBEAT_SECONDS)
                resume_at = time.monotonic() + pause_for
                continue
            if pause_for:
                _LOG.info("helper_pipe state=up")
                pause_for = 0.0
            if connection is None:
                continue
            with counter_lock:
                in_flight[0] += 1
            if slots.acquire(blocking=False):
                worker = threading.Thread(target=serve, args=(connection, True), daemon=True,
                                          name="padiem-helper-connection")
                workers = [item for item in workers if item.is_alive()]
                try:
                    worker.start()
                except RuntimeError as failed:
                    # No thread to be had right now: this one is answered here, like the ones past the last slot.
                    log_swallowed_failure(_LOG, event="user_helper_service", stage="worker_start", exc=failed)
                    slots.release()
                    serve(connection, False)
                else:
                    workers.append(worker)
            else:
                serve(connection, False)
    finally:
        if cleanup_stop is not None:
            cleanup_stop.set()
        for worker in workers:
            worker.join()
        attachments.close()
        if own_sessions:
            session_manager.shutdown()
        if own_listener:
            active.close()
    return stats


def refuse_a_second_helper(device_id: str) -> None:
    """Refuse when the pipe name is held already, before anything of this helper takes work."""
    if sys.platform == "win32":
        WindowsPipeListener(device_id).close()


def load_secret(path: str | None = None) -> bytes:
    """Read the PC's deployment secret for HMAC keying.

    The secret is read from the file the installer wrote, and its value is never
    printed, logged or returned to a caller that would show it. A missing or
    empty secret is a refusal: the helper will not run unauthenticated.
    """
    source = path or os.environ.get("PADIEM_USER_HELPER_SECRET_FILE", "")
    if not source:
        raise UserHelperError(USER_HELPER_REFUSED, "no deployment secret file is configured")
    try:
        with open(source, "rb") as handle:
            secret = handle.read().strip()
    except OSError as missing:
        raise UserHelperError(USER_HELPER_REFUSED, "the deployment secret file is unreadable") from missing
    if not secret:
        raise UserHelperError(USER_HELPER_REFUSED, "the deployment secret is empty")
    return secret


def main(argv: list[str] | None = None, *, note: Callable[[str, Any], Any] | None = None) -> int:
    """Run the helper. ``note`` is told one word for why it ended and its exit code, whatever happened."""
    reason, code = ["unknown"], None
    try:
        code = _run(argv, reason)
        return code
    except SystemExit as ended:
        reason[0], code = "arguments", ended.code
        raise
    except BaseException as failed:
        reason[0], code = "error_" + type(failed).__name__.lower(), 1
        raise
    finally:
        if note is not None and reason[0]:
            note(reason[0], code)


def _run(argv: list[str] | None, reason: list[str]) -> int:
    """``python -m claw_connect.user_helper_service --device-id <id>``

    Exit codes are the only thing printed: the helper writes no command text and
    no secret to its own console, because that console is the user's session.
    ``reason`` leaves with one word for why it ended, or empty for a one-shot mode.
    """
    import argparse  # noqa: PLC0415 - keeps the module import cheap for tests

    parser = argparse.ArgumentParser(prog="claw_connect.user_helper_service")
    parser.add_argument("--device-id", default=None)
    parser.add_argument("--secret-file", default=None)
    parser.add_argument("--max-requests", type=int, default=None)
    # #9124 A2: the two one-shot direct-handoff modes run without the pipe.
    parser.add_argument("--direct-handoff-key", action="store_true")
    parser.add_argument("--direct-handoff-apply", default=None)
    parser.add_argument("--ttl", type=int, default=None)
    parser.add_argument("--result-name", default=None)
    args = parser.parse_args(argv)
    if args.direct_handoff_key or args.direct_handoff_apply is not None:
        from .helper_direct_handoff import run_cli

        reason[0] = ""
        return run_cli(args)
    if not args.device_id:
        parser.error("--device-id is required")
    from .user_helper_update_signal import announce_ready, update_requested

    if update_requested():
        # Windows started this helper while the updater holds the program: leave at once, start nothing.
        reason[0] = "update"
        return 0
    # Its task starts the helper below a program the user started; its shells would inherit that.
    from .helper_process_priority import run_at_normal_priority

    run_at_normal_priority()
    direct = sessions = None
    told_to_end = False
    try:
        reason[0] = "secret_unusable"
        secret = load_secret(args.secret_file)
        reason[0] = "pipe_name_taken"
        refuse_a_second_helper(args.device_id)
        reason[0] = "start_refused"
        # One store for both ways in: a session the pipe opened is the direct path's as well.
        sessions = SessionManager()
        # The protected install handoff and normal direct settings share one startup slot.
        from .helper_install_startup import watch_helper_path

        direct = watch_helper_path(device_id=args.device_id, secret_file=args.secret_file, secret=secret,
                                   sessions=sessions)
        from .user_helper_update_notice import windows_notice
        from .user_helper_share_candidates import share_candidate_refresh

        # #7978: the existing 30-second notice tick also refreshes this user's
        # share candidates; the read runs on its own daemon thread so a slow
        # PowerShell never blocks the helper's pipe.
        notice = (windows_notice(also=share_candidate_refresh(background=True))
                  if sys.platform == "win32" else lambda: None)

        def ready_and_notice():
            announce_ready()
            try:
                notice()
            except Exception:
                pass

        reason[0] = "pipe_unavailable"
        stats = serve_pipe(device_id=args.device_id, secret=secret,
                           max_requests=args.max_requests, update_requested=update_requested,
                           still_working=getattr(direct, "working", None),
                           announce_ready=ready_and_notice, sessions=sessions)
        reason[0] = getattr(stats, "ended", "") or "finished"
        told_to_end = True
    except UserHelperError as refused:
        told_to_end = True
        detail = f" {refused.detail}" if refused.detail else ""
        print(f"refused:{refused.code}{detail}", file=sys.stderr)
        return 2
    finally:
        if direct is not None and told_to_end:
            # A helper that breaks tells nobody that its jobs were stopped: nobody asked for that. They end
            # with this process, and the server says "not known" once their lease is over.
            direct.stop()
        # After both ways are over, so neither opens or uses a session while they end.
        if sessions is not None:
            sessions.shutdown()
    print(f"served={stats.served} refused={stats.refused}")
    return 0


if __name__ == "__main__":  # pragma: no cover - entry point
    from claw_connect.helper_exit_note import keep_exit_note

    raise SystemExit(main(note=keep_exit_note))
