"""Byte signatures for file-read text and image outcomes."""
from __future__ import annotations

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
