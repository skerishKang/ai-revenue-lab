"""#4139 trial — MeshCentral private-read executor for the canonical TXT lane.

The trial PC reaches MeshCentral only through the dedicated private Cloudflare
tunnel (Claw Worker → Workers VPC Service → COM1 QUIC tunnel → local ssh -L →
the Oracle MeshCentral on 127.0.0.1:4443). There is no public inbound port and
no second PC protocol: the one real file read is performed by the OFFICIAL
MeshCentral client (``meshctrl.js download``) over that private path.

This module is the *executor half* between the canonical admitted command and
the canonical producer :mod:`kagent.local_agent_verified_text_result`. It hands
the *bytes actually read* to the existing bounded builder — nothing here mints
a credential, opens a route, or invents a second TXT upload path.

    OFFICIAL_MESHCTRL_CLIENT=1 · PUBLIC_INBOUND_PORT=0
    SECOND_PC_PROTOCOL=0 · SECOND_TXT_UPLOAD_PATH=0
    TRUNCATION_AS_COMPLETENESS=0 · PASSWORD_IN_MODULE_STATE=0

The canonical order (§4139 resident contract) is preserved by the call shape:

    declare pending (readable before the ACK) → real READ (bytes preserved)
      → [successful ACK: the command plane, not this module] → deliver

:meth:`MeshCentralVerifiedTextReader.execute_verified_read` performs the
declare + read and returns the preserved :class:`VerifiedTextResult`; the
caller delivers it after the canonical ACK. :meth:`deliver` and
:meth:`replay` re-send the *same* bytes — nothing here re-executes a task,
re-reads a file or answers a refused read with content.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from typing import Any, Callable, Protocol
from uuid import uuid4

from .contracts import ContractError
from .local_agent_verified_text_result import (
    MAX_VERIFIED_TEXT_RESULT_BYTES,
    SINGLE_RECORD,
    ContinuedTextResult,
    LocalAgentTextResultPublisher,
    VerifiedTextResult,
    VerifiedTextResultRefused,
    build_verified_text_result,
)
from .node_ref import NODE_REF_RE

#: #4139 wire envelope for one file body: the same 6 MB the Claw request
#: route already accepts for one user message. The former 768-byte trial cap
#: could not read a normal document.
MAX_READ_ENVELOPE_BYTES = 6_000_000

#: A Windows path is ordinary text, Korean included. The ceiling is the
#: documented extended-length path maximum of 32,767 characters (Microsoft,
#: "Maximum Path Length Limitation"); the former 512-character bound was a
#: trial number that rejected a legal long path on the PC this lane reads.
_MAX_FILE_PATH_CHARS = 32_767
#: How much of the official client's stderr is kept for a refusal. The child is
#: the only party that knows why MeshCentral refused a download, and its text
#: used to be discarded whole; the tail is bounded so one chatty client cannot
#: grow a log line or an exception without limit.
_CHILD_STDERR_TAIL_BYTES = 2_048
#: How much of that tail may ride in a refusal message; the executor bounds the
#: line again before it is printed.
_CHILD_STDERR_IN_MESSAGE_CHARS = 240

# The official MeshCtrl CLI remains unchanged. Inject the password via stdin
# inside a Node bootstrap, so the operating system argv never contains it.
_PASSWORD_MARKER = "__PADIEM_MESHCTRL_PASSWORD_FROM_STDIN__"
#: MeshCtrl prints a device reply with ``console.log`` and then calls
#: ``process.exit`` in the same tick. Node documents stdout/stderr writes as
#: possibly asynchronous over a pipe, and ``process.exit`` "will force the
#: process to exit as quickly as possible even if there are still asynchronous
#: operations pending", so the tail of a large transcript dies in the pipe
#: buffer. The bootstrap therefore installs a flush barrier: the exit happens
#: only after both streams report the queued writes complete. It caps nothing
#: and truncates nothing; it waits for the bytes MeshCtrl already printed.
_MESHCTRL_FLUSH_BARRIER = (
    "const realExit=process.exit.bind(process);"
    "let exiting=false;"
    "const finish=()=>{if(exiting)return;exiting=true;realExit(process.exitCode|0);};"
    "const drained=(stream,next)=>{stream.on('error',next);"
    "try{stream.write('',next);}catch(_){next();}};"
    "process.exit=function(code){"
    "if(code!==undefined){process.exitCode=code;}"
    "if(exiting)return;"
    "drained(process.stdout,()=>drained(process.stderr,finish));"
    "};"
)
_MESHCTRL_STDIN_BOOTSTRAP = (
    _MESHCTRL_FLUSH_BARRIER
    + "const fs=require('node:fs');"
    "const marker='__PADIEM_MESHCTRL_PASSWORD_FROM_STDIN__';"
    "const i=process.argv.indexOf(marker);"
    "if(i<0)process.exit(2);"
    "let secret=fs.readFileSync(0,'utf8');"
    "secret=secret.replace(/\\r?\\n$/,'');"
    "if(!secret)process.exit(3);"
    "process.argv[i]=secret;"
    "require(process.argv[1]);"
)

#: The same flush barrier for a login that carries the server login-key file:
#: the client reads the key from that file, so nothing is substituted on argv.
_MESHCTRL_LOGINKEY_BOOTSTRAP = (
    _MESHCTRL_FLUSH_BARRIER
    + "require(process.argv[1]);"
)

#: The same credential hand-off for a client that keeps using standard input after
#: the password — ``meshctrl shell`` pipes the terminal in from there. Reading the
#: secret one byte at a time and stopping at its newline leaves the rest of the
#: stream, unread, for the client itself; ``readFileSync(0)`` would take it all.
_MESHCTRL_STDIN_LINE_BOOTSTRAP = (
    _MESHCTRL_FLUSH_BARRIER
    + "const fs=require('node:fs');"
    "const marker='__PADIEM_MESHCTRL_PASSWORD_FROM_STDIN__';"
    "const i=process.argv.indexOf(marker);"
    "if(i<0)process.exit(2);"
    "let secret='';const buf=Buffer.alloc(1);let done=false;"
    "while(!done){let n=0;try{n=fs.readSync(0,buf,0,1,null);}catch(_){break;}"
    "if(n===0)break;if(buf[0]===10)break;secret+=buf.toString('utf8');}"
    "secret=secret.replace(/\\r$/,'');"
    "if(!secret)process.exit(3);"
    "process.argv[i]=secret;"
    "require(process.argv[1]);"
)



class MeshCentralReadRefused(ValueError):
    """Bounded refusal of one private read. Never carries content or secrets."""


class MeshCentralDownloadFailed(MeshCentralReadRefused):
    """The client reported success without staging the requested download."""


class MeshCentralReadRequestRefused(MeshCentralReadRefused):
    """This host refused the request before the official client ran.

    Kept apart from the generic refusal so the executor can report a refused
    request (node_ref, file_path, a bound) as the local validation event it is,
    instead of the same marker a PC-side download failure leaves. Until
    2026-11-05 both arrived as ``read_failed``, and a report read that one body
    as a missing file or a path-rule violation.
    """


class MeshCentralReadTimeout(MeshCentralReadRefused):
    """The transfer stopped making progress, not a size ceiling."""


class MeshCentralReadTooLarge(MeshCentralReadRefused):
    """The staged read exceeded the caller's bound and was refused whole.

    Separate from the generic refusal so the executor can report the existing
    ``PADIEM_PC_FILE_ERROR:too_large`` marker instead of collapsing every
    failure into one empty outcome.
    """


#: The download monitor observes the target file while the official client
#: runs. This is detection-then-abort, not a strict transport cap: the client
#: has no size-limit option and writes the target as data arrives, so a small
#: amount beyond the bound may be written before the child is stopped. The
#: bytes handed back are still read with ``max_bytes + 1`` and refused whole.
_DOWNLOAD_MONITOR_SECONDS = 0.02


def _safe_ref(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or NODE_REF_RE.fullmatch(value) is None:
        raise MeshCentralReadRequestRefused(
            f"{field_name} must be a bounded safe reference")
    return value


def _windows_file_path(value: Any) -> str:
    """The path asserted by the admitted plan, never chosen by this module.

    Windows paths contain ``\\`` and ``:``, so the safe-ref alphabet does not
    apply; the bound is length plus "no control characters".
    """

    if not isinstance(value, str) or not value.strip():
        raise MeshCentralReadRequestRefused("file_path must be non-empty text")
    if len(value) > _MAX_FILE_PATH_CHARS:
        raise MeshCentralReadRequestRefused("file_path exceeds the bounded length")
    if any(ord(character) < 32 for character in value):
        raise MeshCentralReadRequestRefused("file_path carries a control character")
    return value


@dataclass(frozen=True, slots=True)
class MeshCentralFileReadRequest:
    """One read of one file on one MeshCentral node, over the private path."""

    node_ref: str
    file_path: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "node_ref", _safe_ref(self.node_ref, "node_ref"))
        object.__setattr__(self, "file_path", _windows_file_path(self.file_path))


class CommandResultLike(Protocol):
    returncode: int


class _ChildStderrTail:
    """Drain one child's standard error in the background, keep its last bytes.

    The official client reports a refusal on stderr and exits. The pipe must be
    drained while the child runs or a full buffer blocks it, so this always
    reads and only the tail is retained for the refusal message.
    """

    def __init__(self, stream: Any, limit: int = _CHILD_STDERR_TAIL_BYTES) -> None:
        self._stream = stream
        self._limit = limit
        self._buffer = bytearray()
        self._thread: Any = None

    def start(self) -> None:
        if self._stream is None:
            return
        import threading

        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        try:
            while True:
                chunk = self._stream.read(256)
                if not chunk:
                    break
                if isinstance(chunk, (bytes, bytearray)):
                    encoded = bytes(chunk)
                else:
                    encoded = str(chunk).encode("utf-8", "replace")
                self._buffer.extend(encoded)
                if len(self._buffer) > self._limit:
                    del self._buffer[: len(self._buffer) - self._limit]
        except Exception:
            pass

    def text(self, timeout: float = 2.0) -> str:
        thread = self._thread
        if thread is not None:
            try:
                thread.join(timeout)
            except Exception:
                pass
        tail = bytes(self._buffer).decode("utf-8", "replace")
        return " ".join(tail.split())[-_CHILD_STDERR_IN_MESSAGE_CHARS:]


def _stderr_note(detail: Any) -> str:
    """A bounded one-line suffix naming the child's own reason, if it had one."""
    text = " ".join(str(detail or "").split())[-_CHILD_STDERR_IN_MESSAGE_CHARS:]
    return f": {text}" if text else ""


#: ops issue 102: how much of the client's own last words a download refusal carries. The executor
#: traces a refusal as its class name and the first 160 characters of its message, so the
#: client's latest lines have to fit after the fixed words in front of them.
_CHILD_WORDS_IN_REFUSAL = 96
#: Query values a client error may echo from the relay or login URL.
_SECRET_VALUE = re.compile(r"(?i)\b(auth|rauth|key|token|cookie|pass|password)=[^&\s'\"]+")


@dataclass(frozen=True, slots=True)
class _ChildReport:
    """How one official client ended: its exit code and the tail of what it printed."""

    exit_code: int | None
    words: str


def _child_words(*texts: Any, secrets: tuple[str, ...] = ()) -> str:
    """The client's printed tail on one line, with the credential and relay cookies removed.

    ``meshctrl.js`` reports with ``console.log``, so its reasons ("Connection Closed.",
    "Download canceled.", a server result line) are on standard output; standard error
    is kept too for a client that writes there.
    """
    joined = " ".join(" ".join(str(text or "").split()) for text in texts if text)
    for secret in secrets:
        if secret:
            joined = joined.replace(secret, "<redacted>")
    return _SECRET_VALUE.sub(lambda found: found.group(1) + "=<redacted>", joined).strip()


def _child_note(report: _ChildReport | None) -> str:
    """``" (exit N): <last words>"`` for a refusal, empty when nothing was observed."""
    if report is None:
        return ""
    note = "" if report.exit_code is None else f" (exit {report.exit_code})"
    words = report.words[-_CHILD_WORDS_IN_REFUSAL:]
    return note + (f": {words}" if words else "")


class MeshCentralFileReadPort(Protocol):
    def read_bytes(
        self, *, node_ref: str, file_path: str, timeout_seconds: int,
        max_bytes: int | None = MAX_READ_ENVELOPE_BYTES,
    ) -> bytes: ...


class MeshCentralCliFileReadPort:
    """The concrete private read over the official ``meshctrl.js`` client.

    ``command_runner`` is injected, so the process boundary is explicit and
    testable: it receives argv and a one-use ``input`` string and must return
    an object exposing ``returncode`` (a ``subprocess.run`` result fits).
    The password comes from ``password_provider`` at invocation time, travels
    over the child process's stdin, and is placed into the official MeshCtrl
    argument parser by a Node bootstrap inside the child. The OS command line
    carries only a public marker, never the password.

    ``popen_factory`` is optional. When supplied, ``read_bytes`` starts the
    same official client through it and watches the target file while the
    child runs, stopping the child as soon as the observed size exceeds the
    caller's bound. That is detection-then-abort, not a strict transport cap
    (``meshctrl.js download`` has no size-limit option and writes the target
    as data arrives); the returned bytes are still bounded by ``max_bytes``.
    Callers without a factory keep the historical ``command_runner`` path.
    """

    def __init__(
        self,
        *,
        command_runner: Callable[..., CommandResultLike],
        meshctrl_js: str,
        login_user: str,
        password_provider: Callable[[], str],
        url: str = "wss://127.0.0.1:4443",
        work_dir: str | None = None,
        popen_factory: Callable[..., Any] | None = None,
        login_key_file: str | None = None,
    ) -> None:
        if not callable(command_runner):
            raise ContractError("meshcentral read requires an injected command runner")
        if popen_factory is not None and not callable(popen_factory):
            raise ContractError("the download monitor must be callable")
        if not isinstance(meshctrl_js, str) or not meshctrl_js.strip():
            raise ContractError("the official meshctrl.js path is required")
        self._meshctrl_js = meshctrl_js
        self._login_user = _safe_ref(login_user, "login_user")
        if not callable(password_provider):
            raise ContractError("the login password must be provided at call time")
        if login_key_file is not None and (
            not isinstance(login_key_file, str) or not login_key_file.strip()
        ):
            raise ContractError("the MeshCentral login-key file must be a path")
        self._password_provider = password_provider
        self._login_key_file = login_key_file
        if not isinstance(url, str) or not url.startswith("wss://") or "@" in url:
            raise ContractError("the private tunnel URL must be a wss:// endpoint")
        self._url = url
        self._work_dir = work_dir or tempfile.gettempdir()
        self._command_runner = command_runner
        self._popen_factory = popen_factory

    @staticmethod
    def _stop_child(process: Any) -> None:
        """Stop and reap one download child; never leave it running."""
        try:
            if process.poll() is not None:
                return
        except Exception:
            pass
        try:
            process.terminate()
        except Exception:
            pass
        try:
            process.wait(timeout=5)
            return
        except Exception:
            pass
        try:
            process.kill()
        except Exception:
            pass
        try:
            process.wait(timeout=5)
        except Exception:
            pass

    def _run_monitored_download(
        self, *, argv: list[str], password: str, target: str,
        max_bytes: int | None, timeout_seconds: int,
    ) -> _ChildReport:
        """Run the official download while observing the staged target size.

        Detection-then-abort, not a strict transport cap: the child is stopped
        once the file is observed above ``max_bytes``. The caller still reads
        at most ``max_bytes + 1`` bytes and refuses an oversize file whole, so
        an accepted read can never exceed the bound.
        """
        import subprocess
        import time

        process = self._popen_factory(
            argv,
            stdin=subprocess.PIPE,
            # ops issue 102: the official client prints its reasons on standard output
            # ("Connection Closed.", "Download canceled."); both streams are
            # drained into bounded tails instead of a black hole.
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        tail = _ChildStderrTail(getattr(process, "stderr", None))
        tail.start()
        said = _ChildStderrTail(getattr(process, "stdout", None))
        said.start()

        def words() -> str:
            return _child_words(said.text(), tail.text(), secrets=(password,))

        try:
            stdin = getattr(process, "stdin", None)
            if stdin is None:
                raise MeshCentralReadRefused(
                    "the official meshcentral client has no stdin channel"
                )
            try:
                stdin.write(password + "\n")
                stdin.close()
            except (OSError, ValueError) as exc:
                raise MeshCentralReadRefused(
                    "the official meshcentral client refused the credential channel"
                ) from exc
            deadline = time.monotonic() + timeout_seconds
            last_size = 0
            while True:
                if process.poll() is not None:
                    break
                try:
                    observed = os.path.getsize(target)
                except OSError:
                    observed = 0
                if observed > last_size:
                    # A steadily progressing download has no total-time wall.
                    # Time out only after a full interval without new bytes.
                    last_size = observed
                    deadline = time.monotonic() + timeout_seconds
                if max_bytes is not None and observed > max_bytes:
                    raise MeshCentralReadTooLarge(
                        "the read exceeds the bounded size and is refused, "
                        "never truncated"
                    )
                if time.monotonic() >= deadline:
                    raise MeshCentralReadTimeout(
                        "the official meshcentral client made no transfer progress"
                        + _child_note(_ChildReport(None, words()))
                    )
                time.sleep(_DOWNLOAD_MONITOR_SECONDS)
            report = _ChildReport(getattr(process, "returncode", None), words())
            if report.exit_code != 0:
                raise MeshCentralReadRefused(
                    "the official meshcentral client refused the private read"
                    + _child_note(report)
                )
            return report
        finally:
            # Always stop the child on every exit path, including the oversize
            # and timeout refusals above.
            self._stop_child(process)

    def read_bytes(
        self,
        *,
        node_ref: str,
        file_path: str,
        timeout_seconds: int = 60,
        #: #4139: the read lane no longer carries a trial-era byte cap. The
        #: caller passes the wire envelope; an oversize read is refused whole
        #: (never truncated) so the caller can report it explicitly.
        #: 2026-11-29: ``None`` means the caller named no bound at all (the
        #: administrator lane). The download is still streamed to a temporary
        #: file by the official client; only this side's size gate is skipped,
        #: so a real disk/memory refusal surfaces as itself.
        max_bytes: int | None = MAX_READ_ENVELOPE_BYTES,
    ) -> bytes:
        request = MeshCentralFileReadRequest(node_ref=node_ref, file_path=file_path)
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int):
            raise MeshCentralReadRequestRefused("timeout_seconds must be an integer")
        if max_bytes is not None and (
                isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1):
            raise MeshCentralReadRequestRefused(
                "max_bytes must be a positive integer or None")
        target = os.path.join(
            self._work_dir, f"padiem-mesh-read-{os.getpid()}-{uuid4().hex}.bin"
        )
        key_file = getattr(self, "_login_key_file", None)
        use_key = isinstance(key_file, str) and bool(key_file.strip())
        argv = [
            "node", "-e", _MESHCTRL_LOGINKEY_BOOTSTRAP if use_key else _MESHCTRL_STDIN_BOOTSTRAP,
            self._meshctrl_js, "download",
            "--url", self._url,
            "--loginuser", self._login_user,
        ]
        if use_key:
            argv.extend(["--loginkeyfile", key_file.strip()])
        else:
            argv.extend(["--loginpass", _PASSWORD_MARKER])
        argv.extend([
            "--id", request.node_ref,
            "--file", request.file_path,
            "--target", target,
        ])
        try:
            report: _ChildReport | None = None
            secret = ""
            if use_key:
                if self._popen_factory is not None:
                    report = self._run_monitored_download(
                        argv=argv, password="", target=target,
                        max_bytes=max_bytes, timeout_seconds=timeout_seconds,
                    )
                    completed = None
                else:
                    completed = self._command_runner(
                        argv, input=None,
                        timeout=timeout_seconds,
                    )
            else:
                password = self._password_provider()
                if (not isinstance(password, str) or not password
                        or "\n" in password or "\r" in password):
                    raise MeshCentralReadRefused(
                        "the protected MeshCentral operator credential is invalid"
                    )
                secret = password
                # The official CLI parses the credential only inside the child;
                # neither the OS command line nor command logs contain it.
                if self._popen_factory is not None:
                    report = self._run_monitored_download(
                        argv=argv, password=password, target=target,
                        max_bytes=max_bytes, timeout_seconds=timeout_seconds,
                    )
                    completed = None
                else:
                    completed = self._command_runner(
                        argv, input=password + "\n",
                        timeout=timeout_seconds,
                    )
            if completed is not None:
                report = _ChildReport(getattr(completed, "returncode", None), _child_words(
                    getattr(completed, "stdout", None), getattr(completed, "stderr", None),
                    secrets=(secret,)))
                if report.exit_code != 0:
                    raise MeshCentralReadRefused(
                        "the official meshcentral client refused the private read"
                        + _child_note(report)
                    )
            try:
                if max_bytes is not None and os.path.getsize(target) > max_bytes:
                    raise MeshCentralReadTooLarge(
                        "the read exceeds the bounded size and is refused, "
                        "never truncated"
                    )
                with open(target, "rb") as staged:
                    raw = staged.read() if max_bytes is None else staged.read(max_bytes + 1)
            except FileNotFoundError:
                # ops issue 102: the client ended without the file. Its exit code and last words
                # say why (a session it closed, a canceled download, a server result).
                raise MeshCentralDownloadFailed(
                    "the official meshcentral client wrote no staged read"
                    + _child_note(report)
                ) from None
        finally:
            try:
                os.remove(target)
            except OSError:
                pass
        if max_bytes is not None and len(raw) > max_bytes:
            raise MeshCentralReadTooLarge(
                "the read exceeds the bounded size and is refused, never truncated"
            )
        return raw


class MeshCentralVerifiedTextReader:
    """declare → real private read → preserved canonical result → deliver.

    The ACK sits between :meth:`execute_verified_read` and :meth:`deliver` and
    belongs to the canonical command plane; this class never issues it.
    """

    def __init__(
        self,
        *,
        publisher: LocalAgentTextResultPublisher,
        port: MeshCentralFileReadPort,
    ) -> None:
        if not isinstance(publisher, LocalAgentTextResultPublisher):
            raise ContractError("the canonical verified text publisher is required")
        if not callable(getattr(port, "read_bytes", None)):
            raise ContractError("a private MeshCentral file read port is required")
        self._publisher = publisher
        self._port = port

    def declare_pending(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        command_id: str,
        run_id: str,
        request_fingerprint: str,
        timeout_seconds: int = 20,
    ) -> dict[str, Any]:
        """Register the intent before the read, so Claw holds the message id."""

        return self._publisher.declare_pending(
            binding_ref=binding_ref, credential=credential,
            command_id=command_id, run_id=run_id,
            request_fingerprint=request_fingerprint,
            timeout_seconds=timeout_seconds,
        )

    def read_verified_result(
        self,
        *,
        command_id: str,
        run_id: str,
        request_fingerprint: str,
        node_ref: str,
        file_path: str,
        timeout_seconds: int = 60,
        max_bytes: Any = SINGLE_RECORD,
    ) -> VerifiedTextResult | ContinuedTextResult:
        """The one real read. The bytes are the authority; oversize refuses.

        ``max_bytes`` is the caller's bound (#9124 item 18): administrator ``None``
        (no bound), member the grade table's value. A text above one record and within
        the bound comes back as a :class:`ContinuedTextResult`, whose parts carry the
        whole digest and the last byte. Left out, the bound is one record (768 bytes),
        exactly as before; the download itself is still bounded by the wire envelope.
        """

        single = max_bytes is SINGLE_RECORD
        raw = self._port.read_bytes(
            node_ref=_safe_ref(node_ref, "node_ref"),
            file_path=_windows_file_path(file_path),
            timeout_seconds=timeout_seconds,
            max_bytes=MAX_READ_ENVELOPE_BYTES if single else max_bytes,
        )
        if not isinstance(raw, (bytes, bytearray)) or not raw:
            raise MeshCentralReadRefused(
                "the private read returned no bytes; a bodyless success is "
                "never reported"
            )
        return build_verified_text_result(
            command_id=command_id, run_id=run_id,
            request_fingerprint=request_fingerprint, content=bytes(raw),
            max_bytes=MAX_VERIFIED_TEXT_RESULT_BYTES if single else max_bytes,
        )

    def execute_verified_read(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        command_id: str,
        run_id: str,
        request_fingerprint: str,
        node_ref: str,
        file_path: str,
        declare_timeout_seconds: int = 20,
        read_timeout_seconds: int = 60,
        max_bytes: Any = SINGLE_RECORD,
    ) -> tuple[dict[str, Any], VerifiedTextResult | ContinuedTextResult]:
        """Declare pending first, then read and preserve the real bytes."""

        stored = self.declare_pending(
            binding_ref=binding_ref, credential=credential,
            command_id=command_id, run_id=run_id,
            request_fingerprint=request_fingerprint,
            timeout_seconds=declare_timeout_seconds,
        )
        result = self.read_verified_result(
            command_id=command_id, run_id=run_id,
            request_fingerprint=request_fingerprint,
            node_ref=node_ref, file_path=file_path,
            timeout_seconds=read_timeout_seconds,
            max_bytes=max_bytes,
        )
        return stored, result

    def deliver(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        result: VerifiedTextResult | ContinuedTextResult,
        timeout_seconds: int = 20,
        start_offset: int = 0,
    ) -> dict[str, Any]:
        """Upload the preserved bytes. Success means the broker stored them.

        A continued text goes as ordered parts and succeeds only when the broker
        holds its last byte and the whole digest checked out.
        """

        return self._publisher.deliver(
            binding_ref=binding_ref, credential=credential,
            result=result, timeout_seconds=timeout_seconds, start_offset=start_offset,
        )

    def replay(
        self,
        *,
        binding_ref: str,
        credential: bytes,
        result: VerifiedTextResult | ContinuedTextResult,
        timeout_seconds: int = 20,
        start_offset: int = 0,
    ) -> dict[str, Any]:
        """Retry the identical upload; never a second read of the file.

        A continued text resumes at ``start_offset`` (a part boundary the broker
        already holds; 0 replays every stored part inertly).
        """

        return self._publisher.replay(
            binding_ref=binding_ref, credential=credential,
            result=result, timeout_seconds=timeout_seconds, start_offset=start_offset,
        )


__all__ = [
    "MeshCentralCliFileReadPort",
    "MeshCentralFileReadPort",
    "MeshCentralFileReadRequest",
    "MeshCentralReadRefused",
    "MeshCentralReadTooLarge",
    "MeshCentralVerifiedTextReader",
]

SECOND_PC_PROTOCOL = False
SECOND_TXT_UPLOAD_PATH = False
PUBLIC_INBOUND_PORT = False
TRUNCATION_AS_COMPLETENESS = False
PASSWORD_IN_MODULE_STATE = False
OFFICIAL_MESHCTRL_CLIENT = True
