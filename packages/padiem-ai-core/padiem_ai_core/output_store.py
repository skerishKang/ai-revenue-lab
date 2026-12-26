"""Owner-scoped disk storage for command output; offsets and lengths are bytes.

The preview uses Hermes Agent's 40/60 head/tail split.  Full output remains
available through an opaque handle.  There is no engine or PC integration here.

Module functions use PADIEM_OUTPUT_STORE_DIR and
PADIEM_OUTPUT_STORE_RETENTION_SECONDS; applications can instead construct an
OutputStore with an explicit directory and retention period.
"""
from __future__ import annotations

import codecs
import errno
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
from xml.etree import ElementTree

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
    _replace_state(path, value, sync=True)
    _sync_directory(path.parent)


def write_output_note(path: Path, value: dict) -> None:
    """Publish a small state file that can be made again, without waiting for the disk.

    A process that stops still finds it whole. Losing power can lose it or leave it unreadable,
    so nothing may be answered as stored on its word, and a reader takes an unreadable one as absent.
    """
    _replace_state(path, value, sync=False)


def _replace_state(path: Path, value: dict, *, sync: bool) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        if sync:
            os.fsync(stream.fileno())
    os.replace(temporary, path)


_WIN_LOCK_WAIT_SECONDS = 9.0  # tier-limit-keep: 3 existing nine one-second retry waits before failure
_WIN_LOCK_INITIAL_DELAY = 0.005  # tier-limit-keep: 3 initial delay for a briefly held local lock
_WIN_LOCK_MAX_DELAY = 0.1  # tier-limit-keep: 3 ceiling on the lock retry delay


def _lock_windows(fd):
    import msvcrt

    deadline = time.monotonic() + _WIN_LOCK_WAIT_SECONDS
    delay = _WIN_LOCK_INITIAL_DELAY
    while True:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if exc.errno != errno.EACCES:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OSError(errno.EDEADLK, os.strerror(errno.EDEADLK)) from exc
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, _WIN_LOCK_MAX_DELAY)  # tier-limit-keep: 3 exponential backoff multiplier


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
            _lock_windows(stream.fileno())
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

        for line in stream:
            digest.update(line)
            text = decode_output_bytes(line)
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


# --- #9124-10 display decoding -------------------------------------------------
# Stored output stays raw bytes. Only rendering decodes: BOM first, then the
# UTF-16 line pattern, then strict UTF-8, then strict cp949, then lossy
# UTF-8. The line rules mirror the PC-side SYSTEM lane decoder so both lanes
# show the same text for the same bytes.

_UTF16_LE = "utf-16-le"
_UTF16_BE = "utf-16-be"
_UTF8_BOM = b"\xef\xbb\xbf"
_UTF8_BOM_CODEC = "utf-8-sig"
_BOM_CODECS = ((b"\xff\xfe", _UTF16_LE), (b"\xfe\xff", _UTF16_BE))
_LINE_FEED = re.compile(b"\n")
_CLIXML_HEADER = re.compile(rb"(?:\xef\xbb\xbf)?#< CLIXML\r?\n")
_CLIXML_DECLARATION = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_CLIXML_NS = "{http://schemas.microsoft.com/powershell/2004/04}"
_CLIXML_ROOT = re.compile(
    rb'<Objs(?:\s[^<>]*)?\sxmlns="http://schemas\.microsoft\.com/powershell/2004/04"[^<>]*>')
_CLIXML_END = b"</Objs>"
_XML_ESCAPE = re.compile(r"_x([0-9a-fA-F]{4})_")


def _clixml_messages(document: bytes) -> bytes | None:
    # A document over one stored output page, or one that declares a DTD or
    # an entity, is left as the original bytes: parsing it is not worth the
    # memory and entity expansion it would allow.
    if len(document) > PC_OUTPUT_PART_BYTES or _CLIXML_DECLARATION.search(document):
        return None
    try:
        root = ElementTree.fromstring(document)
    except (ElementTree.ParseError, ValueError):
        return None
    if root.tag != _CLIXML_NS + "Objs" or (root.text or "").strip():
        return None
    messages = []
    for record in root:
        if (record.tail or "").strip():
            return None
        if record.tag == _CLIXML_NS + "S" and not len(record):
            messages.append(record.text or "")
        elif record.tag == _CLIXML_NS + "Obj":
            display = record.findtext(_CLIXML_NS + "ToString")
            if display is None:
                return None
            messages.append(display)
        else:
            return None
    if not messages:
        return None
    text = _XML_ESCAPE.sub(lambda match: chr(int(match[1], 16)), "".join(messages))
    # CLIXML escapes UTF-16 code units. Join a surrogate pair before UTF-8.
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").encode("utf-8")


def render_powershell_stderr(stderr: bytes) -> bytes:
    """Replace complete CLIXML documents for display; leave other bytes intact."""
    head = _CLIXML_HEADER.search(stderr)
    if head is None:
        return stderr
    parts = []
    cursor = 0
    while head is not None:
        following = _CLIXML_HEADER.search(stderr, head.end())
        limit = following.start() if following is not None else len(stderr)
        root = _CLIXML_ROOT.search(stderr, head.end(), limit)
        if root is not None:
            close = stderr.find(_CLIXML_END, root.end(), limit)
            if close != -1:
                end = close + len(_CLIXML_END)
                messages = (
                    None if _CLIXML_DECLARATION.search(stderr, head.end(), end)
                    else _clixml_messages(stderr[root.start():end])
                )
                if messages is not None:
                    parts.extend((
                        stderr[cursor:head.start()], stderr[head.end():root.start()], messages))
                    cursor = end
        head = following
    parts.append(stderr[cursor:])
    return b"".join(parts)


def _wide_line_evidence(body: bytes, start: int, lf: int, codec: str) -> bool:
    """Recognize an aligned wide LF and the text around it."""
    non_ascii = not body[start:lf].isascii()
    if codec == _UTF16_LE:
        return (
            body[start:start + 2] == b"\xff\xfe"  # tier-limit-keep: 3 BOM check inside the display decoder
            or body[max(start, lf - 2):lf] == b"\r\0"
            or b"\0" in body[start + 1:lf:2]
            or (non_ascii and body[lf - 1:lf] != b"\r")
        )
    return (
        body[start:start + 2] == b"\xfe\xff"  # tier-limit-keep: 3 BOM check inside the display decoder
        or body[max(start, lf - 3):lf] == b"\0\r\0"
        or b"\0" in body[start:lf - 1:2]  # tier-limit-keep: 3 aligned NUL evidence inside the display decoder
        or non_ascii
    )


def _wide_line(body: bytes, start: int, lf: int) -> tuple[int, str | None]:
    """Detect a UTF-16 line ending at LF, using the current line's alignment."""
    if (lf - start) % 2 == 0 and body[lf + 1:lf + 2] == b"\0":  # tier-limit-keep: 3 aligned wide-LF check inside the display decoder
        end = lf + 2
        if _wide_line_evidence(body, start, lf, _UTF16_LE):
            return end, _UTF16_LE
    elif (lf - start) % 2 == 1 and body[lf - 1:lf] == b"\0":
        if _wide_line_evidence(body, start, lf, _UTF16_BE):
            return lf + 1, _UTF16_BE
    return lf + 1, None


def _wide_tail_codec(body: bytes) -> str | None:
    """Recognize an unterminated wide line when it carries a BOM or NUL pattern."""
    if len(body) < 2 or len(body) % 2:
        return None
    for bom, codec in _BOM_CODECS:
        if body.startswith(bom):
            return codec
    odd_nuls = body[1::2].count(b"\0")
    even_nuls = body[0::2].count(b"\0")
    if odd_nuls >= 2 and even_nuls == 0:  # tier-limit-keep: 3 NUL-pattern evidence inside the display decoder
        return _UTF16_LE
    if even_nuls >= 2 and odd_nuls == 0:  # tier-limit-keep: 3 NUL-pattern evidence inside the display decoder
        return _UTF16_BE
    return None


def _has_display_bad(text: str) -> bool:
    return any(
        (ord(ch) < 32 and ch not in "\t\n\r") or ord(ch) == 0x7F
        or 0xD800 <= ord(ch) <= 0xDFFF
        for ch in text
    )


def _decode_line(body: bytes, codec: str | None) -> tuple[str, str | None, bool]:
    """One line as text, the encoding that read it (None: no one did), and whether text was lost."""
    if body.startswith(_UTF8_BOM):
        # The marker names the encoding before any guess and is not part of what was printed.
        rest = body[len(_UTF8_BOM):]
        try:
            return rest.decode("utf-8"), _UTF8_BOM_CODEC, False
        except UnicodeDecodeError:
            return rest.decode("utf-8", errors="replace"), _UTF8_BOM_CODEC, True
    if codec is not None:
        for bom, bom_codec in _BOM_CODECS:
            if codec == bom_codec and body.startswith(bom):
                body = body[len(bom):]
                break
        try:
            return body.decode(codec), codec, False
        except UnicodeDecodeError:
            return body.decode(codec, errors="replace"), codec, True
    for narrow_codec in ("utf-8", "cp949"):
        try:
            return body.decode(narrow_codec), narrow_codec, False
        except UnicodeDecodeError:
            continue
    # Keep the narrow codec that can still read the most of an invalid line.
    utf8 = body.decode("utf-8", errors="replace")
    cp949 = body.decode("cp949", errors="replace")
    # A wide tail of Hangul carries no NUL and no LF, so it reaches here. A clean wide decode is the
    # reading the PC printed; one with controls or lone surrogates is binary and stays lossy.
    if body and len(body) % 2 == 0:
        for wide_codec in (_UTF16_LE, _UTF16_BE):
            try:
                wide = body.decode(wide_codec)
            except UnicodeDecodeError:
                continue
            if wide and not _has_display_bad(wide):
                return wide, wide_codec, False
    if cp949.count("\ufffd") < utf8.count("\ufffd"):
        return cp949, "cp949", True
    return utf8, None, True


def _split_output_lines(body: bytes) -> list[bytes]:
    lines = []
    start = 0
    for match in _LINE_FEED.finditer(body):
        end, _codec = _wide_line(body, start, match.start())
        lines.append(body[start:end])
        start = end
    if start < len(body):
        lines.append(body[start:])
    return lines


def decode_output_bytes(data: bytes) -> str:
    """Decode stored output for display only; storage keeps the raw bytes.

    Complete CLIXML documents are rendered as their readable messages.
    Detection order per line: BOM, UTF-16 pattern, strict UTF-8, strict
    cp949, then the lossier-safe narrow reading.
    """
    rendered = render_powershell_stderr(data)
    if b"\x00" not in rendered:
        codec = "utf-8-sig" if rendered.startswith(_UTF8_BOM) else "utf-8"
        try:
            return rendered.decode(codec)
        except UnicodeDecodeError:
            pass
    parts = []
    start = 0
    for match in _LINE_FEED.finditer(rendered):
        end, codec = _wide_line(rendered, start, match.start())
        parts.append(_decode_line(rendered[start:end], codec)[0])
        start = end
    if start < len(rendered):
        tail = rendered[start:]
        parts.append(_decode_line(tail, _wide_tail_codec(tail))[0])
    return "".join(parts)


def _is_clean_utf8_window(data: bytes) -> bool:
    if b"\x00" in data or _CLIXML_HEADER.search(data):
        return False
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        decoder.decode(data, final=False)
    except UnicodeDecodeError:
        return False
    return True


def _fragment_codec(data: bytes) -> str:
    """Codec for one wide line fragment with no complete line inside."""
    if data.startswith(_UTF8_BOM):
        return "utf-8-sig"
    for bom, codec in _BOM_CODECS:
        if data.startswith(bom):
            return codec
    wide = _wide_tail_codec(data)
    if wide is not None:
        return wide
    for narrow_codec in ("utf-8", "cp949"):
        decoder = codecs.getincrementaldecoder(narrow_codec)()
        try:
            decoder.decode(data, final=False)
        except UnicodeDecodeError:
            continue
        return narrow_codec
    return "utf-8"


def _decode_page_window(data: bytes, *, final: bool) -> tuple[str, int]:
    """Decode one stored page window; hold back an unfinished last line."""
    if final:
        return decode_output_bytes(data), len(data)
    lines = _split_output_lines(data)
    if not lines:
        return "", 0
    last = lines[-1]
    if last.endswith(b"\n") or last.endswith(b"\n\x00"):
        complete = lines
    else:
        complete = lines[:-1]  # tier-limit-keep: 3 hold back the unfinished last line of a page window
    if not complete:
        # One long line fills the window: decode it incrementally so a
        # character cut by the window edge waits for the next page.
        codec = _fragment_codec(data)
        body = data
        bom_len = 0
        for bom, bom_codec in _BOM_CODECS:
            if codec == bom_codec and body.startswith(bom):
                body = body[len(bom):]
                bom_len = len(bom)
                break
        decoder = codecs.getincrementaldecoder(codec)(errors="replace")
        text = decoder.decode(body, final=False)
        consumed = bom_len + len(body) - len(decoder.getstate()[0])
        if not text and consumed == 0:
            return decode_output_bytes(data), len(data)
        return text, consumed
    chunk = b"".join(complete)
    return decode_output_bytes(chunk), len(chunk)


class OutputStore:
    def __init__(self, directory, *, retention_seconds=DEFAULT_RETENTION_SECONDS,
                 preview_chars=4096, clock=time.time, auto_cleanup=True):
        if retention_seconds <= 0 or preview_chars < 2:
            raise ValueError("retention must be positive and preview_chars at least 2")
        self.directory = Path(directory)
        self.retention_seconds = retention_seconds
        self.preview_chars = preview_chars
        self._clock = clock
        self.auto_cleanup = auto_cleanup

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
        if self.auto_cleanup:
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
        text = decode_output_bytes(raw)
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
                      timings: dict | None = None, already_durable: bool = False) -> dict:
        """Verify and durably publish the body before any deferred metadata.

        A body found already published may be there because the sync after its rename failed or
        never ran, so its folder is synced again unless the caller knows that sync ended well.
        """
        if self.auto_cleanup:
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
        if not published or not already_durable:
            started = time.perf_counter()
            _sync_directory(path.parent)
            if not published:
                _sync_directory(staged.parent)
            if timings is not None:
                timings["fsync_ms"] = (time.perf_counter() - started) * 1000.0
        if not defer_metadata:
            self.write_metadata(handle, owner=owner, source=source)
        return {"handle": handle, **preview}

    def write_metadata(self, handle: str, *, owner: str, source: str) -> None:
        """Write publication metadata separately from the already durable body."""
        write_output_note(self._path(handle, owner).with_suffix(".json"), {"source": source})

    def published_size(self, handle: str, *, owner: str) -> int | None:
        """Bytes of a published body, or None when there is none."""
        try:
            return self._path(handle, owner).stat().st_size
        except FileNotFoundError:
            return None

    def read_bytes(self, handle: str, *, owner: str, offset: int, length: int) -> bytes:
        """Read raw bytes in the caller's bounded window."""
        if type(offset) is not int or type(length) is not int or offset < 0 or length < 0:
            raise ValueError("offset and length must be non-negative integers")
        if self.auto_cleanup:
            self.cleanup()
        with self._path(handle, owner).open("rb") as stream:
            stream.seek(offset)
            return stream.read(length)

    def read(self, handle: str, *, owner: str, offset: int, length: int) -> str:
        """Read [offset, offset+length), omitting partial UTF-8 boundary chars."""
        data = self.read_bytes(handle, owner=owner, offset=offset, length=length)
        # An offset in the middle of a character starts at the next character.
        stripped = data
        while stripped and stripped[0] & 0xC0 == 0x80:
            stripped = stripped[1:]
        if _is_clean_utf8_window(stripped):
            # final=False buffers a partial character at the end of this range.
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            return decoder.decode(stripped, final=False)
        return decode_output_bytes(data)

    def read_page(self, handle: str, *, owner: str, offset: int, length: int) -> dict:
        """Read an immutable output page and report positions in stored bytes."""
        if type(offset) is not int or type(length) is not int or offset < 0 or length < 0:
            raise ValueError("offset and length must be non-negative integers")
        if self.auto_cleanup:
            self.cleanup()
        with self._path(handle, owner).open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            start = min(offset, size)
            text, consumed = "", 0
            if length and start < size:
                start = _utf8_page_start(stream, start)
                stream.seek(start)
                data = stream.read(min(length, size - start))
                if _is_clean_utf8_window(data):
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
                else:
                    # Mixed or non-UTF-8 stored bytes: decode for display at
                    # this page only; consumed still counts stored bytes.
                    text, consumed = _decode_page_window(
                        data, final=stream.tell() == size)
        end = start + consumed
        return {"content": text, "offset": start, "bytes_returned": consumed,
                "next_offset": end, "committed_bytes": size, "eof": end == size}

    def search(self, handle: str, *, owner: str, pattern: str, max_hits: int):
        """Literal UTF-8 search; offsets are the byte positions of matches."""
        if not isinstance(pattern, str) or not pattern:
            raise ValueError("pattern must be a non-empty string")
        if type(max_hits) is not int or max_hits < 0:
            raise ValueError("max_hits must be a non-negative integer")
        if self.auto_cleanup:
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
                                 "line": decode_output_bytes(line).rstrip("\r\n")})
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
