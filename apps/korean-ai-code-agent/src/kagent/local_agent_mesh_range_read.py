"""Read a PC file with ordinary remote commands, never with the agent's file transfer.

Why. The Mesh agent's file transfer (meshctrl download, the "files" tunnel) opens the file for reading
with read-only sharing and closes it only when the last block has gone out. A transfer that is cut short
(size bound, no progress, the executor restarting, the tunnel closing) never closes it: the agent keeps the
file open until the agent itself is restarted, and the owner can no longer save, rename or delete it. The
agent cannot be changed from here, so a read of a user's file no longer uses it.

How. One short PowerShell command reads one range of the file and prints it. The file is opened allowing
others to read, write, rename and delete it for the moments the read takes, and it is closed in the same
statement, in a process that ends with the command, so nothing a command opened can outlive it. The range
is compressed with gzip when that saves a tenth or more, and carries its own SHA-256, the file's size and
its last-write stamp. The command lane carries replies of several megabytes (measured: 1.8 MB in 4.6 s,
8 MB in 28 s, a 4.5 MB text in 4.2 s once compressed), where the transfer delivered about 50 KB a second.

A file larger than one range is read as several ranges. Every range answers with the size and last-write
stamp it saw; if they differ from the first range's, the file changed while it was read and the whole read
starts again (twice at most) rather than splicing two versions together.

This module offers the same ``read_bytes`` as the transfer port and raises the same refusal classes, so the
executor maps its outcomes (too large, missing, stalled, refused) exactly as before.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .local_agent_mesh_console_minute import console_exchange
from .local_agent_meshcentral_private_reader import (
    MAX_READ_ENVELOPE_BYTES,
    MeshCentralFileReadRequest,
    MeshCentralReadRefused,
    MeshCentralReadRequestRefused,
    MeshCentralReadTimeout,
    MeshCentralReadTooLarge,
)

#: The word that starts every answer. It is spelled in two pieces inside the script, so the console's echo
#: of the script text can never be read back as an answer.
RANGE_MARKER = "PADIEM_RANGE="
#: What one command reads at most. The command lane carried 4.5 MB in 28 s uncompressed (8 MB of reply), so a
#: range of this size stays far inside the read deadline (four times the step deadline, 120 s by default).
RANGE_CHUNK_BYTES = 4_194_304  # tier-limit-keep: 4 one command's reply, measured 28 s for 4.5 MB uncompressed
#: The smallest range a failing command is retried with.
RANGE_MIN_CHUNK_BYTES = 262_144  # tier-limit-keep: 4 a range that still fits a slow link inside the deadline
#: How often one range is asked again (each time with half the bytes) before the read gives up.
RANGE_ATTEMPTS = 3  # tier-limit-keep: 4 a transient miss is retried; a dead path is not asked forever
#: How often the whole read starts again because the file changed while it was read.
RANGE_RESTARTS = 2  # tier-limit-keep: 4 a file being written is retried, never spliced
#: A range shorter than this is sent as it is, and a compressed range must be at most this fraction of the raw one.
GZIP_MIN_BYTES = 2048  # tier-limit-keep: 4 below this compression saves nothing worth the CPU
GZIP_KEEP_PERCENT = 90  # tier-limit-keep: 4 compression must save a tenth to be used
#: What the command is told when the caller names no size bound (the administrator's lane): no bound at all.
NO_SIZE_BOUND = -1  # tier-limit-keep: 3 the sentinel the command reads as "no bound"; the receiving side keeps its own limits
#: The deadline of one command when the caller names none: what the transfer port it replaces defaulted to.
DEFAULT_COMMAND_SECONDS = 60  # tier-limit-keep: 4 the replaced port's own default, four times the step deadline is passed in

_HEADER = re.compile(
    r"(\d+):(\d+):(\d+):(\d+):(raw|gz):(\d+):([0-9a-f]{64})")
_VERDICTS = ("not_found", "too_large", "out_of_range", "error")


@dataclass(frozen=True, slots=True)
class RangePart:
    """One verified range: the file's size and stamp as that command saw them, and the bytes."""

    size: int
    stamp: int
    offset: int
    data: bytes


def range_read_script(*, file_path: str, offset: int, length: int, max_bytes: Optional[int]) -> str:
    """The one-line PowerShell that reads ``length`` bytes of ``file_path`` from ``offset``.

    ASCII only and single-quoted: the path travels as base64 of its UTF-8 bytes (a Korean installation reads
    non-ASCII command text as its legacy code page), and numbers are written by this function from integers.
    """
    if not isinstance(file_path, str) or not file_path or isinstance(offset, bool) or isinstance(length, bool):
        raise ValueError("a path, an offset and a length are required")
    offset, length = int(offset), int(length)
    if offset < 0 or length < 1:
        raise ValueError("an offset of zero or more and a length of one or more are required")
    limit = NO_SIZE_BOUND if max_bytes is None else int(max_bytes)
    encoded = base64.b64encode(file_path.encode("utf-8")).decode("ascii")
    return ";".join([
        "$ErrorActionPreference='Stop'",
        "$v='PADIEM_RAN'+'GE='",
        "$path=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + encoded + "'))",
        "$off=[int64]%d;$len=[int64]%d;$max=[int64]%d" % (offset, length, limit),
        "try{"
        "if(-not (Test-Path -LiteralPath $path -PathType Leaf)){Write-Output ($v+'not_found')}"
        "else{"
        # Others may keep reading, writing, renaming and deleting the file while this one has it open. The size
        # is the open file's own (a directory entry can describe the file this name had a moment ago), and the
        # handle is closed as soon as the bytes are in memory, before anything is hashed or compressed.
        "$fs=[IO.File]::Open($path,'Open','Read','ReadWrite,Delete');$res='';$n=0;"
        "try{"
        "$size=[int64]$fs.Length;$stamp=[int64][IO.File]::GetLastWriteTimeUtc($path).Ticks;"
        "if($max -ge 0 -and $size -gt $max){$res='too_large:'+$size}"
        "elseif($off -gt $size){$res='out_of_range'}"
        "else{$want=[int][Math]::Min($len,$size-$off);$buf=New-Object byte[] $want;"
        "[void]$fs.Seek($off,'Begin');"
        "while($n -lt $want){$r=$fs.Read($buf,$n,$want-$n);if($r -le 0){break};$n+=$r}}}"
        "finally{$fs.Dispose()};"
        "if($res -ne ''){Write-Output ($v+$res)}"
        "else{"
        "$sha=[Security.Cryptography.SHA256]::Create();"
        "$h=([BitConverter]::ToString($sha.ComputeHash($buf,0,$n))).Replace('-','').ToLowerInvariant();"
        "$out=$buf;$outLen=$n;$enc='raw';"
        "if($n -ge " + str(GZIP_MIN_BYTES) + "){"
        "$ms=New-Object IO.MemoryStream;"
        "$z=New-Object IO.Compression.GzipStream($ms,[IO.Compression.CompressionMode]::Compress,$true);"
        "$z.Write($buf,0,$n);$z.Dispose();"
        "if($ms.Length*100 -le $n*" + str(GZIP_KEEP_PERCENT) + "){$out=$ms.ToArray();$outLen=$out.Length;$enc='gz'}};"
        "Write-Output ($v+$size+':'+$stamp+':'+$off+':'+$n+':'+$enc+':'+$outLen+':'+$h);"
        "Write-Output ([Convert]::ToBase64String($out,0,$outLen))"
        "}}}catch{Write-Output ($v+'error')}",
    ])


def parse_range_reply(raw: Any) -> tuple[str, Optional[RangePart], Optional[int]]:
    """Read one reply as ``(verdict, part, size)``.

    ``verdict`` is ``"part"`` for a verified range, one of ``not_found`` / ``too_large`` /
    ``out_of_range`` / ``error`` for the answers the PC gives instead of bytes, and ``"unverified"`` for
    anything else: a reply that is not this answer, a length or digest that does not match the bytes it
    carries, or a payload that is not what it says. Unverified is never a shorter body reported as the file.
    """
    if not isinstance(raw, (bytes, bytearray)):
        return "unverified", None, None
    # The console wraps a long line; the reply is read with its whitespace removed.
    flat = "".join(bytes(raw).decode("utf-8", errors="replace").split())
    start = flat.find(RANGE_MARKER)
    if start < 0:
        return "unverified", None, None
    rest = flat[start + len(RANGE_MARKER):]
    for verdict in _VERDICTS:
        if rest.startswith(verdict):
            tail = rest[len(verdict):]
            found = re.match(r":(\d+)", tail) if verdict == "too_large" else None
            return verdict, None, int(found.group(1)) if found else None
    match = _HEADER.match(rest)
    if match is None:
        return "unverified", None, None
    size, stamp, offset, count, encoding, wire, digest = match.groups()
    size, stamp, offset, count, wire = int(size), int(stamp), int(offset), int(count), int(wire)
    payload = rest[match.end():]
    try:
        body = base64.b64decode(payload, validate=True)
        if len(body) != wire:
            return "unverified", None, None
        if encoding == "gz":
            inflater = zlib.decompressobj(wbits=zlib.MAX_WBITS | 16)
            # Never inflate past what the header declares: a payload that claims more is not this answer.
            data = inflater.decompress(body, count + 1)
            if inflater.unconsumed_tail or not inflater.eof:
                return "unverified", None, None
        else:
            data = body
    except (binascii.Error, ValueError, zlib.error):
        return "unverified", None, None
    if len(data) != count or hashlib.sha256(data).hexdigest() != digest:
        return "unverified", None, None
    if offset + count > size:
        return "unverified", None, None
    return "part", RangePart(size=size, stamp=stamp, offset=offset, data=data), size


class CommandRangeReadPort:
    """``read_bytes`` over the executor's own command port: no file transfer is ever started.

    Every range is one command and takes the PC's console line like any other exchange (the line is shared
    process-wide in the concurrent executor and costs nothing in the serial one), so a read cannot collide
    with a command running on the same PC.
    """

    def __init__(self, command_port: Any, *, chunk_bytes: int = RANGE_CHUNK_BYTES,
                 console_line: Optional[Callable[[str], Any]] = None) -> None:
        if not callable(getattr(command_port, "run_command", None)):
            raise ValueError("a command port with run_command is required")
        if isinstance(chunk_bytes, bool) or not isinstance(chunk_bytes, int) or chunk_bytes < 1:
            raise ValueError("the range size must be a positive integer")
        self._port = command_port
        self._chunk = chunk_bytes
        self._line = console_line

    def _run(self, node_ref: str, script: str, timeout_seconds: int) -> Any:
        line = self._line
        if line is None:
            from .local_agent_mesh_concurrency import console_line as line
        # The minute line counts every console exchange; the guard test finds this one by its name.
        with line(node_ref), console_exchange("read", node_ref):
            return self._port.run_command(
                node_ref=node_ref, command=script, timeout_seconds=timeout_seconds)

    def _fetch(self, node_ref: str, file_path: str, offset: int, timeout_seconds: int,
               max_bytes: Optional[int]) -> tuple[str, Optional[RangePart], Optional[int]]:
        """One range, asked again with half the bytes when the command or its reply fails."""
        length = self._chunk
        last = "no reply"
        for _ in range(RANGE_ATTEMPTS):
            script = range_read_script(
                file_path=file_path, offset=offset, length=length, max_bytes=max_bytes)
            outcome = self._run(node_ref, script, timeout_seconds)
            termination = getattr(outcome, "termination", None)
            if termination in ("exited", "no_exit_code"):
                verdict, part, size = parse_range_reply(getattr(outcome, "output", b""))
                if verdict != "unverified":
                    return verdict, part, size
                last = "unverified reply"
            else:
                last = "timed out" if termination == "timed_out" else "no reply"
            length = max(RANGE_MIN_CHUNK_BYTES, length // 2)
        if last == "timed out":
            raise MeshCentralReadTimeout("the read command made no progress in time")
        raise MeshCentralReadRefused("the read command was not answered with a verified range (" + last + ")")

    def _read_once(self, node_ref: str, file_path: str, timeout_seconds: int,
                   max_bytes: Optional[int]) -> Optional[bytes]:
        """The whole file as one consistent version, or ``None`` when it changed while it was read."""
        pieces: list[bytes] = []
        offset = 0
        seen: Optional[tuple[int, int]] = None
        while True:
            verdict, part, _size = self._fetch(node_ref, file_path, offset, timeout_seconds, max_bytes)
            if verdict == "not_found":
                raise FileNotFoundError("the file is not there")
            if verdict == "too_large":
                raise MeshCentralReadTooLarge(
                    "the read exceeds the bounded size and is refused, never truncated")
            if verdict == "out_of_range":
                return None
            if verdict != "part" or part is None:
                raise MeshCentralReadRefused("the PC could not read the file")
            if max_bytes is not None and part.size > max_bytes:
                raise MeshCentralReadTooLarge(
                    "the read exceeds the bounded size and is refused, never truncated")
            if seen is None:
                seen = (part.size, part.stamp)
            elif seen != (part.size, part.stamp):
                return None
            if part.offset != offset:
                raise MeshCentralReadRefused("the PC answered a different range than it was asked")
            pieces.append(part.data)
            offset += len(part.data)
            if offset >= part.size:
                return b"".join(pieces)
            if not part.data:
                return None

    def read_bytes(
        self, *, node_ref: str, file_path: str, timeout_seconds: int = DEFAULT_COMMAND_SECONDS,
        max_bytes: Optional[int] = MAX_READ_ENVELOPE_BYTES,
    ) -> bytes:
        request = MeshCentralFileReadRequest(node_ref=node_ref, file_path=file_path)
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int):
            raise MeshCentralReadRequestRefused("timeout_seconds must be an integer")
        if max_bytes is not None and (
                isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1):
            raise MeshCentralReadRequestRefused("max_bytes must be a positive integer or None")
        for _ in range(RANGE_RESTARTS + 1):
            body = self._read_once(request.node_ref, request.file_path, timeout_seconds, max_bytes)
            if body is not None:
                return body
        raise MeshCentralReadRefused("the file kept changing while it was read")


__all__ = [
    "CommandRangeReadPort", "GZIP_KEEP_PERCENT", "GZIP_MIN_BYTES", "RANGE_ATTEMPTS", "RANGE_CHUNK_BYTES",
    "RANGE_MARKER", "RANGE_MIN_CHUNK_BYTES", "RANGE_RESTARTS", "RangePart", "parse_range_reply",
    "range_read_script",
]
