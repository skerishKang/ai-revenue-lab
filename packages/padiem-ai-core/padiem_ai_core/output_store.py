"""Owner-scoped disk storage for command output; offsets and lengths are bytes.

The preview uses Hermes Agent's 40/60 head/tail split.  Full output remains
available through an opaque handle.  There is no engine or PC integration here.

Module functions use PADIEM_OUTPUT_STORE_DIR and
PADIEM_OUTPUT_STORE_RETENTION_SECONDS; applications can instead construct an
OutputStore with an explicit directory and retention period.
"""
from __future__ import annotations

import codecs
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import time

_HANDLE = re.compile(r"^[0-9a-f]{64}$")
HEAD_RATIO = 0.4  # Hermes tools/tool_output_truncate.py, MIT.
DEFAULT_RETENTION_SECONDS = 7 * 24 * 60 * 60
RETENTION_SECONDS_ENV = "PADIEM_OUTPUT_STORE_RETENTION_SECONDS"
PC_OUTPUT_PART_BYTES = 65_536  # tier-limit-keep: 4 one handle transfer page; offset and eof recover the full output


def configured_retention_seconds() -> float:
    """Shared retention setting for output files and their durable receipts."""
    raw = os.environ.get(RETENTION_SECONDS_ENV)
    return DEFAULT_RETENTION_SECONDS if raw is None else float(raw)


def _sync_directory(path: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def write_output_state(path: Path, value: dict) -> None:
    """Publish a small receipt or checkpoint after its contents reach disk."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    _sync_directory(path.parent)


@contextmanager
def exclusive_file_lock(path):
    """Cross-process exclusive lock for data shared by queue and executor."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def head_tail_split(budget: int) -> tuple[int, int]:
    """Character budgets using Hermes' 40% head / 60% tail split."""
    head = int(budget * HEAD_RATIO)
    return head, budget - head


def _verified_file_preview(path: Path, *, size: int, sha256: str, preview_chars: int) -> dict:
    digest = hashlib.sha256()
    head_limit, tail_limit = head_tail_split(preview_chars)
    head = tail = ""
    characters = 0
    with path.open("rb") as stream:
        if os.fstat(stream.fileno()).st_size != size:
            raise ValueError("upload integrity mismatch")

        def blocks():
            for block in iter(lambda: stream.read(PC_OUTPUT_PART_BYTES), b""):
                digest.update(block)
                yield block

        for text in codecs.iterdecode(blocks(), "utf-8", errors="replace"):
            characters += len(text)
            if len(head) < preview_chars:
                head += text[:preview_chars - len(head)]
            tail = (tail + text)[-tail_limit:]
        if stream.tell() != size or digest.hexdigest() != sha256:
            raise ValueError("upload integrity mismatch")
    truncated = characters > preview_chars
    return {"size": size, "head": head[:head_limit] if truncated else head,
            "tail": tail if truncated else "", "truncated": truncated}


def _utf8_page_start(stream, offset: int) -> int:
    """Advance over a valid character containing an explicitly unaligned offset."""
    if offset == 0:
        return 0
    start = max(0, offset - 3)
    stream.seek(start)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    decoder.decode(stream.read(offset - start), final=False)
    partial = decoder.getstate()[0]
    if partial:
        for skipped in range(1, 4):
            following = stream.read(1)
            if not following or following[0] & 0xC0 != 0x80:
                break
            partial += following
            try:
                partial.decode("utf-8")
            except UnicodeDecodeError:
                continue
            return offset + skipped
    return offset


class OutputStore:
    def __init__(self, directory, *, retention_seconds=DEFAULT_RETENTION_SECONDS,
                 preview_chars=4096, clock=time.time):
        if retention_seconds <= 0 or preview_chars < 2:
            raise ValueError("retention must be positive and preview_chars at least 2")
        self.directory = Path(directory)
        self.retention_seconds = retention_seconds
        self.preview_chars = preview_chars
        self._clock = clock

    @staticmethod
    def _owner_key(owner):
        if not isinstance(owner, str) or not owner:
            raise ValueError("owner must be a non-empty string")
        return hashlib.sha256(owner.encode("utf-8")).hexdigest()

    def _path(self, handle, owner):
        if not isinstance(handle, str) or not _HANDLE.fullmatch(handle):
            raise ValueError("invalid output handle")
        return self.directory / self._owner_key(owner) / (handle + ".bin")

    def delete_owner_hash(self, owner_hash: str) -> None:
        """Remove one validated owner directory and propagate filesystem errors."""
        if not isinstance(owner_hash, str) or not _HANDLE.fullmatch(owner_hash):
            raise ValueError("invalid output owner hash")
        path = self.directory / owner_hash
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)

    def cleanup(self):
        """Remove expired output and metadata. Runs automatically on operations."""
        cutoff = self._clock() - self.retention_seconds
        if not self.directory.exists():
            return
        for path in self.directory.glob("*/*.bin"):
            try:
                if path.stat().st_mtime <= cutoff:
                    path.unlink()
                    path.with_suffix(".json").unlink(missing_ok=True)
            except FileNotFoundError:
                pass

    def store(self, output: bytes | str, *, owner: str, source: str):
        if not isinstance(output, (bytes, str)):
            raise TypeError("output must be bytes or str")
        if not isinstance(source, str) or not source:
            raise ValueError("source must be a non-empty string")
        self.cleanup()
        raw = output.encode("utf-8") if isinstance(output, str) else output
        handle = secrets.token_hex(32)
        path = self._path(handle, owner)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Exclusive creation prevents handle collisions from overwriting output.
        with path.open("xb") as stream:
            stream.write(raw)
        try:
            path.with_suffix(".json").write_text(
                json.dumps({"source": source}, ensure_ascii=False), encoding="utf-8"
            )
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        text = raw.decode("utf-8", errors="replace")
        truncated = len(text) > self.preview_chars
        if truncated:
            head_size, tail_size = head_tail_split(self.preview_chars)
            head, tail = text[:head_size], text[-tail_size:]
        else:
            head, tail = text, ""
        return {"handle": handle, "size": len(raw), "head": head,
                "tail": tail, "truncated": truncated}

    def commit_staged(self, staged: Path, *, handle: str, owner: str, source: str,
                      size: int, sha256: str, defer_metadata: bool = False,
                      timings: dict | None = None) -> dict:
        """Verify and durably publish the body before any deferred metadata."""
        self.cleanup()
        path = self._path(handle, owner)
        published = path.exists()
        started = time.perf_counter()
        preview = _verified_file_preview(path if published else staged, size=size,
                                         sha256=sha256, preview_chars=self.preview_chars)
        if timings is not None:
            timings["verification_ms"] = (time.perf_counter() - started) * 1000.0
        if not published:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.utime(staged, None)
            os.replace(staged, path)
            started = time.perf_counter()
            _sync_directory(path.parent)
            _sync_directory(staged.parent)
            if timings is not None:
                timings["fsync_ms"] = (time.perf_counter() - started) * 1000.0
        if not defer_metadata:
            self.write_metadata(handle, owner=owner, source=source)
        return {"handle": handle, **preview}

    def write_metadata(self, handle: str, *, owner: str, source: str) -> None:
        """Write publication metadata separately from the already durable body."""
        write_output_state(self._path(handle, owner).with_suffix(".json"), {"source": source})

    def read_bytes(self, handle: str, *, owner: str, offset: int, length: int) -> bytes:
        """Read raw bytes in the caller's bounded window."""
        if type(offset) is not int or type(length) is not int or offset < 0 or length < 0:
            raise ValueError("offset and length must be non-negative integers")
        self.cleanup()
        with self._path(handle, owner).open("rb") as stream:
            stream.seek(offset)
            return stream.read(length)

    def read(self, handle: str, *, owner: str, offset: int, length: int) -> str:
        """Read [offset, offset+length), omitting partial UTF-8 boundary chars."""
        data = self.read_bytes(handle, owner=owner, offset=offset, length=length)
        # An offset in the middle of a character starts at the next character.
        while data and data[0] & 0xC0 == 0x80:
            data = data[1:]
        # final=False buffers a partial character at the end of this range.
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        return decoder.decode(data, final=False)

    def read_page(self, handle: str, *, owner: str, offset: int, length: int) -> dict:
        """Read an immutable output page and report positions in stored bytes."""
        if type(offset) is not int or type(length) is not int or offset < 0 or length < 0:
            raise ValueError("offset and length must be non-negative integers")
        self.cleanup()
        with self._path(handle, owner).open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            start = min(offset, size)
            text, consumed = "", 0
            if length and start < size:
                start = _utf8_page_start(stream, start)
                stream.seek(start)
                data = stream.read(min(length, size - start))
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                text = decoder.decode(data, final=stream.tell() == size)
                count = len(data)
                # If even the first character does not fit, finish that one
                # character so a small positive request can always advance.
                while count and not text and stream.tell() < size:
                    following = stream.read(1)
                    if not following:
                        break
                    count += len(following)
                    text = decoder.decode(following, final=stream.tell() == size)
                consumed = count - len(decoder.getstate()[0])
        end = start + consumed
        return {"content": text, "offset": start, "bytes_returned": consumed,
                "next_offset": end, "committed_bytes": size, "eof": end == size}

    def search(self, handle: str, *, owner: str, pattern: str, max_hits: int):
        """Literal UTF-8 search; offsets are the byte positions of matches."""
        if not isinstance(pattern, str) or not pattern:
            raise ValueError("pattern must be a non-empty string")
        if type(max_hits) is not int or max_hits < 0:
            raise ValueError("max_hits must be a non-negative integer")
        self.cleanup()
        hits = []
        needle = pattern.encode("utf-8")
        with self._path(handle, owner).open("rb") as stream:
            position = 0
            for line in stream:
                if len(hits) >= max_hits:
                    break
                start = 0
                while len(hits) < max_hits:
                    index = line.find(needle, start)
                    if index < 0:
                        break
                    hits.append({"offset": position + index,
                                 "line": line.decode("utf-8", errors="replace").rstrip("\r\n")})
                    start = index + len(needle)
                position += len(line)
        return hits


def _default_store():
    directory = os.environ.get("PADIEM_OUTPUT_STORE_DIR") or str(
        Path(tempfile.gettempdir()) / "padiem-output-store"
    )
    return OutputStore(directory, retention_seconds=configured_retention_seconds())


def store(output: bytes | str, *, owner: str, source: str):
    return _default_store().store(output, owner=owner, source=source)


def read(handle: str, *, owner: str, offset: int, length: int) -> str:
    return _default_store().read(handle, owner=owner, offset=offset, length=length)


def search(handle: str, *, owner: str, pattern: str, max_hits: int):
    return _default_store().search(handle, owner=owner, pattern=pattern, max_hits=max_hits)
