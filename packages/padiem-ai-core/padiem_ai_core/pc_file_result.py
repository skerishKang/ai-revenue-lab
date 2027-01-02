"""What a file a PC helper fetched becomes: text, a picture, or the word for why there is none.

One set of rules for whoever stores the result, like ``pc_result_text`` for commands: the same bytes
must give the same body, or a result that arrives twice is not recognised as one.

#tier-limit-keep: the 900 KB target is a per-message transport encoding target,
not a user file/read cap. The original remains untouched; no oversized image is
refused by this helper. Receiver/provider size limits remain authoritative.
"""
from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass, field
import io
from typing import Any, Callable

from .pc_result_text import combine_process_streams, helper_ending

#: Existing PC-file error markers the Engine already maps. A read failure is a truthful body, not an
#: empty success, so the verified result lane can deliver the same outcome the model lane expects.
PC_FILE_ERROR_PREFIX = "PADIEM_PC_FILE_ERROR:"
#: #7447: a non-image binary refuses with its own reason instead of the
#: generic read failure, so the caller can name what happened.
PC_FILE_BINARY_NOT_SUPPORTED_MARKER = PC_FILE_ERROR_PREFIX + "binary_not_supported"
#: #7447: the ASCII envelope an image read travels in. The queue output is a
#: string, so raw image bytes are base64-framed here and the engine side owns
#: the downscale and the MCP image projection.
PC_IMAGE_ENVELOPE_PREFIX = "PADIEM_IMAGE_CONTENT:"
PC_ORIGINAL_REF_PREFIX = "orig_"
PC_ORIGINAL_ENVELOPE_PREFIX = "PADIEM_ORIGINAL_CONTENT:"
#: Raw member-file bytes travel in the result binary frame under this media type.
PC_ORIGINAL_FILE_MEDIA = "application/octet-stream"


def mark_original_ref(value: str) -> str:
    marked = PC_ORIGINAL_REF_PREFIX + value
    if len(marked) > 128 or not value or not value[0].isalnum() or any(  # tier-limit-keep: 3 dispatch ref length
        ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:@+-" for ch in value
    ):
        raise ValueError("invalid original reference")
    return marked


def is_original_ref(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(
        r"orig_(?:[A-Za-z0-9_-]{1,80}:pc_file_exchange:[0-9a-f]{24}"
        r"|chat_pcq_[0-9a-f]{24,32}:read_file:[0-9a-f]{24,64})", value
    ) is not None


def original_for_transport(raw: bytes) -> bytes:
    digest = hashlib.sha256(raw).hexdigest()
    return (PC_ORIGINAL_ENVELOPE_PREFIX + str(len(raw)) + ":" + digest + ":" +
            base64.b64encode(raw).decode("ascii")).encode("ascii")


def original_from_transport(body: bytes) -> bytes:
    try:
        text = body.decode("ascii")
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("invalid original envelope") from exc
    # Keep the grammar explicit: prefix:length:sha256:base64.
    try:
        prefix, length_text, digest, encoded = text.split(":", 3)
        raw = base64.b64decode(encoded, validate=True)
        if prefix + ":" != PC_ORIGINAL_ENVELOPE_PREFIX or not length_text.isdecimal():
            raise ValueError
        if len(raw) != int(length_text) or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError
        return raw
    except (UnicodeDecodeError, ValueError, base64.binascii.Error) as exc:
        raise ValueError("invalid original envelope") from exc
#: The words a helper ends a whole-file read with; any other is the general one.
READ_REFUSALS = frozenset({
    "link_refused", "not_found", "too_large", "access_denied", "changed_during_read", "read_failed"})
#: The same words as the document command prints them.
DOCUMENT_REFUSALS = {
    "link_refused": "link_refused", "not_found": "not_a_file", "too_large": "source_limit_exceeded",
    "access_denied": "access_denied", "changed_during_read": "source_changed",
}

_IMAGE_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


_BOM_TEXT_ENCODINGS: tuple[tuple[bytes, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)


def _bom_decoded_text(raw: bytes) -> tuple[bytes, str] | None:
    """#30: a BOM names the text encoding, so the answer is UTF-8 text.

    Windows PowerShell 5.1 writes ``>`` and ``Out-File`` output as UTF-16LE, so a
    log or build file is text that does not decode as UTF-8 and used to be
    refused as binary. A file that starts with any of the three text BOMs is
    decoded with that encoding's own codec and re-encoded as UTF-8 without the
    BOM; ``None`` means "no BOM, keep the existing judgement". A BOM that does
    not decode (an odd-length UTF-16 file) is not text either, and returns
    ``None`` so the existing refusal keeps its wording.
    """
    for bom, codec in _BOM_TEXT_ENCODINGS:
        if not raw.startswith(bom):
            continue
        try:
            text = raw[len(bom):].decode(codec)
        except UnicodeDecodeError:
            return None
        return text.encode("utf-8"), codec
    return None


def _sniff_image_mime(raw: bytes) -> str | None:
    """The image wire format these bytes declare, or ``None`` for anything else.

    Magic-byte sniffing only: a renamed text file is not an image and an image
    extension on other bytes does not make one. RIFF counts as WebP only when
    the container says WEBP at the fixed offset.
    """
    for magic, mime in _IMAGE_MAGIC:
        if raw.startswith(magic):
            return mime
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


_IMAGE_WIRE_TRANSPORT_TARGET = 900_000
IMAGE_WIRE_PREVIEW_THRESHOLD = 1_500_000


def image_for_transport(raw: bytes, mime: str) -> tuple[bytes, str]:
    """Use an in-memory JPEG preview when a lossless image would inflate the wire.

    Keeping small originals avoids needless screenshot quality loss. Large
    originals are encoded before base64 framing, not after entering the queue.
    If the codec cannot decode a file, preserve the source for normal validation.
    """
    if len(raw) <= IMAGE_WIRE_PREVIEW_THRESHOLD:
        return raw, mime
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(raw)) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            image.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            if image.mode == "RGBA" or "transparency" in image.info:
                background = Image.new("RGB", image.size, "white")
                background.paste(image.convert("RGBA"), mask=image.convert("RGBA").getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
            last = b""
            for edge in (2000, 1600, 1280, 1024, 800):
                reduced = image.copy()
                if max(reduced.size) > edge:
                    reduced.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                for quality in (88, 78, 66, 54):
                    out = io.BytesIO()
                    reduced.save(out, format="JPEG", quality=quality, optimize=True)
                    last = out.getvalue()
                    if len(last) <= _IMAGE_WIRE_TRANSPORT_TARGET:
                        return last, "image/jpeg"
            return last, "image/jpeg"
    except (OSError, ValueError, ImportError):
        # Bad image bytes remain the original bytes, never a fabricated success.
        return raw, mime


@dataclass(frozen=True)
class ReadShape:
    """One file's bytes as the read lane says them; ``phase`` and ``facts`` are for a trace line only."""

    exit_code: int
    body: bytes
    image: bool | None
    phase: str | None = None
    facts: dict[str, Any] = field(default_factory=dict)


def _cp949_text(raw: bytes) -> str | None:
    """Text that is not UTF-8 but is Korean cp949, read as cp949.

    A Notepad file from before UTF-8 defaults is cp949. Bytes that carry a NUL or
    a control character are not text and keep the binary refusal.
    """
    if not raw or b"\x00" in raw:
        return None
    try:
        text = raw.decode("cp949")
    except UnicodeDecodeError:
        return None
    if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in text):
        return None
    return text


def read_shape(raw: bytes, *, preview: Callable[[], bytes | None] | None = None,
               original: bool = False) -> ReadShape:
    """Text, a picture, or a refused binary, whoever read the bytes.

    ``preview`` asks the PC for a small picture where no codec is here. A file the PC helper read
    itself has none: the PC is not asked again over the console for bytes that already arrived.
    """
    if original:
        # The legacy text-channel envelope remains for callers of this helper;
        # member fetch now sends raw bytes in the result binary frame instead.
        return ReadShape(0, original_for_transport(raw), False, "read_ok_original",
                         {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
    bom_text = _bom_decoded_text(raw)
    if bom_text is not None:
        body, encoding = bom_text
        return ReadShape(0, body, False, "read_ok_text", {"encoding": encoding, "bytes": len(body)})
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        if original:
            return ReadShape(0, original_for_transport(raw), False, "read_ok_original",
                             {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        # #7447: image bytes ride the text channel as one bounded ASCII
        # envelope; the engine parses it, downscales and shapes the MCP
        # image content. Any other binary refuses with its own reason so a
        # quiet decode never pretends a read succeeded.
        mime = _sniff_image_mime(raw)
        if original:
            return ReadShape(0, original_for_transport(raw), False, "read_ok_original",
                             {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        if mime is None:
            legacy = _cp949_text(raw)
            if legacy is not None:
                body = legacy.encode("utf-8")
                return ReadShape(0, body, False, "read_ok_text",
                                 {"encoding": "cp949", "bytes": len(raw)})
            return ReadShape(1, PC_FILE_BINARY_NOT_SUPPORTED_MARKER.encode("utf-8"), None,
                             "read_failed", {"error": "binary_not_supported"})
        wire_bytes, wire_mime = image_for_transport(raw, mime)
        if len(raw) > IMAGE_WIRE_PREVIEW_THRESHOLD and wire_bytes is raw:
            # The optional in-process codec is absent: use the already
            # authorized PC preview path, never send an oversized original
            # merely because Pillow is not installed in the agent.
            small = preview() if preview is not None else None
            if small is not None:
                wire_bytes, wire_mime = small, "image/jpeg"
        encoded = base64.b64encode(wire_bytes).decode("ascii")
        envelope = (PC_IMAGE_ENVELOPE_PREFIX + wire_mime + ":" + encoded).encode("utf-8")
        return ReadShape(0, envelope, True, "read_ok_image",
                         {"mime": wire_mime, "bytes": len(raw), "wire_bytes": len(wire_bytes)})
    return ReadShape(0, raw, False)


@dataclass(frozen=True)
class HelperOutcome:
    """A finished helper job in the words of the result route.

    ``kind`` is the route's: a document that could not be fetched is told as a command's one line. The
    two raw streams ride along for a command only.
    """

    kind: str
    termination: str
    exit_code: int | None
    body: bytes = b""
    stream_stdout: bytes | None = None
    stream_stderr: bytes | None = None
    content_is_image: bool | None = None
    shape: ReadShape | None = None
    #: What was seen, for a screen step only: its body is the picture.
    note: str = ""


def helper_outcome(kind: str, status: str, exit_code: int | None, stdout: bytes, stderr: bytes,
                   *, original: bool = False) -> HelperOutcome | None:
    """The outcome of one finished helper job; None for a kind or a status this module does not know."""
    ending = helper_ending(status, exit_code)
    if ending is None or kind not in ("command", "read", "document"):
        return None
    if kind == "command":
        return HelperOutcome(kind, *ending, combine_process_streams(stdout, stderr), stdout, stderr)
    fetched = status == "ok" and exit_code == 0 and not stderr
    if kind == "read":
        if status == "cancelled":
            return HelperOutcome(kind, "cancelled", None)
        if fetched:
            shape = read_shape(stdout, original=original)
            return HelperOutcome(kind, "exited", shape.exit_code, shape.body, content_is_image=shape.image, shape=shape)
        word = stderr.decode("ascii", "replace")
        marker = PC_FILE_ERROR_PREFIX + (word if word in READ_REFUSALS else "read_failed")
        return HelperOutcome(kind, "exited", 1, marker.encode("ascii"))
    source = fetched and bool(stdout)
    kind = "document" if source else "command"
    if status == "cancelled":
        return HelperOutcome(kind, "cancelled", None)
    word = "invalid_document" if fetched else DOCUMENT_REFUSALS.get(stderr.decode("ascii", "replace"), "read_failed")
    return HelperOutcome(kind, "exited", 0, stdout if source else ('{"ok":false,"error":"%s"}' % word).encode("ascii"))


__all__ = [
    "DOCUMENT_REFUSALS", "HelperOutcome", "IMAGE_WIRE_PREVIEW_THRESHOLD", "PC_FILE_BINARY_NOT_SUPPORTED_MARKER",
    "PC_FILE_ERROR_PREFIX", "PC_IMAGE_ENVELOPE_PREFIX", "READ_REFUSALS", "ReadShape", "helper_outcome",
    "image_for_transport", "read_shape", "mark_original_ref", "is_original_ref",
    "original_for_transport", "original_from_transport", "PC_ORIGINAL_ENVELOPE_PREFIX",
    "PC_ORIGINAL_FILE_MEDIA",
]
