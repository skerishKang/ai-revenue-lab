"""The result payload for the UTF-8 result wire (#39, #42).

A command's output is what the PC printed, and the PC may print CP949 or broken
bytes (#39) or UTF-16 with NULs (#42 — Windows' own redirect does this, e.g.
``wsl -l -q``). Those bytes are converted, or shown as U+FFFD when they cannot
be, and the result is still sent with the encoding it arrived in. A read is the
file's own bytes: they are never altered, so no payload is built for them.
"""
from __future__ import annotations

import hashlib

#: A UTF-16 text's own signature, and the codec it names.
_BOM_CODECS = ((b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


def _utf16_text(body: bytes) -> tuple[str, str] | None:
    """Read a command's output as UTF-16 when that is what the PC wrote.

    Two shapes are unambiguous. A BOM names the byte order outright. Without
    one, UTF-16 text carries a NUL in every other byte, and which side carries
    them names the order: NULs on the odd bytes are the high bytes of a Latin
    character, so the text is little-endian. Everything else — an odd length,
    NULs on both sides or on neither, undecodable units, a NUL that survives the
    decode — belongs to the UTF-8 path, where #39 already decides.

    The marker travels beside the text so the record says which encoding the PC
    used; the server keeps its own control-character rejection, which is why the
    conversion has to produce real text rather than bytes with NULs in them.
    """
    for bom, codec in _BOM_CODECS:
        if body.startswith(bom):
            try:
                return body[len(bom):].decode(codec), codec
            except UnicodeDecodeError:
                return None
    if len(body) < 2 or len(body) % 2 or b"\x00" not in body:
        return None
    even_nul = b"\x00" in body[0::2]
    odd_nul = b"\x00" in body[1::2]
    if even_nul == odd_nul:
        return None
    codec = "utf-16-be" if even_nul else "utf-16-le"
    try:
        text = body.decode(codec)
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    return text, codec


def result_payload(dispatch, outcome) -> dict | None:
    """Return the result payload, or None for a read whose bytes are not UTF-8."""
    body = outcome.body
    encoding = None
    lossy = False
    converted = _utf16_text(body) if dispatch.kind == "command" and body else None
    if converted is not None:
        text, encoding = converted
    else:
        try:
            text = body.decode("utf-8") if body else ""
        except UnicodeDecodeError:
            if dispatch.kind != "command":
                return None
            text = body.decode("utf-8", errors="replace")
            lossy = True
    # One value from here on: the text, the digest and the byte count all
    # describe the UTF-8 that is actually sent (#42), never the source bytes.
    submitted = text.encode("utf-8")
    payload = {
        "dispatch_id": dispatch.dispatch_id,
        "nonce": dispatch.nonce,
        "node_ref": dispatch.node_ref,
        "termination": outcome.termination,
        "exit_code": outcome.exit_code,
        "content_utf8": text,
        "content_sha256": hashlib.sha256(submitted).hexdigest(),
        "content_bytes": len(submitted),
    }
    if encoding is not None:
        payload["output_encoding"] = encoding
    if lossy:
        payload["output_encoding_lossy"] = True
        payload["output_original_bytes"] = len(body)
    return payload
