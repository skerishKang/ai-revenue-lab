"""Build a UTF-8 result without losing mixed Windows command output.

Command text can contain several encodings because native processes share the
same pipe. The bytes that actually travel on the result wire own its hash.
File reads still require their existing, unmodified UTF-8 payload.
"""
from __future__ import annotations

import hashlib
import re

from padiem_ai_core.pc_shell_selection import PC_SHELL_NAMES, SHELL_POWERSHELL

from .local_agent_shell_streams import combine_process_streams, read_system_shell_streams

_UTF16_LE = "utf-16-le"
_UTF16_BE = "utf-16-be"
_UTF8_BOM = b"\xef\xbb\xbf"
_UTF8_BOM_CODEC = "utf-8-sig"
_BOM_CODECS = ((b"\xff\xfe", _UTF16_LE), (b"\xfe\xff", _UTF16_BE))
_LINE_FEED = re.compile(b"\n")
_DISPLAY_CONTROLS = {
    code: f"\\x{code:02x}" for code in range(32) if code not in (9, 10, 13)
}


def _wide_line(body: bytes, start: int, lf: int) -> tuple[int, str | None]:
    """Detect a UTF-16 line ending at LF, using the current line's alignment."""
    if (lf - start) % 2 == 0 and body[lf + 1:lf + 2] == b"\0":
        end = lf + 2
        if _wide_line_evidence(body, start, lf, _UTF16_LE):
            return end, _UTF16_LE
    elif (lf - start) % 2 == 1 and body[lf - 1:lf] == b"\0":
        if _wide_line_evidence(body, start, lf, _UTF16_BE):
            return lf + 1, _UTF16_BE
    return lf + 1, None


def _wide_line_evidence(body: bytes, start: int, lf: int, codec: str) -> bool:
    """Recognize an aligned wide LF and the text around it."""
    # An aligned LF paired with a NUL can be a Hangul-only wide line:
    # the syllables need no NULs of their own. An ordinary narrow CRLF
    # may be followed by a NUL at the start of the next big-endian line.
    non_ascii = not body[start:lf].isascii()
    if codec == _UTF16_LE:
        return (
            body[start:start + 2] == b"\xff\xfe"
            or body[max(start, lf - 2):lf] == b"\r\0"
            or b"\0" in body[start + 1:lf:2]
            or (non_ascii and body[lf - 1:lf] != b"\r")
        )
    return (
        body[start:start + 2] == b"\xfe\xff"
        or body[max(start, lf - 3):lf] == b"\0\r\0"
        or b"\0" in body[start:lf - 1:2]
        or non_ascii
    )


def _wide_tail_codec(body: bytes) -> str | None:
    """Recognize an unterminated wide line when it carries a BOM or NUL pattern."""
    if len(body) < 2 or len(body) % 2:
        return None
    for bom, codec in _BOM_CODECS:
        if body.startswith(bom):
            return codec
    odd_nuls = body[1::2].count(b"\0")
    even_nuls = body[0::2].count(b"\0")
    if odd_nuls >= 2 and even_nuls == 0:
        return _UTF16_LE
    if even_nuls >= 2 and odd_nuls == 0:
        return _UTF16_BE
    return None


def _decode_line(body: bytes, codec: str | None) -> tuple[str, str | None, bool]:
    if body.startswith(_UTF8_BOM):
        # A UTF-8 BOM names the encoding before any NUL or fallback guess, and
        # its marker is not part of what the command printed.
        body = body[len(_UTF8_BOM):]
        try:
            return body.decode("utf-8"), _UTF8_BOM_CODEC, False
        except UnicodeDecodeError:
            return body.decode("utf-8", errors="replace"), _UTF8_BOM_CODEC, True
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
    if cp949.count("\ufffd") < utf8.count("\ufffd"):
        return cp949, "cp949", True
    return utf8, None, True


def _command_text(body: bytes) -> tuple[str, str | None, bool]:
    # Keep the common clean UTF-8 path whole, including every newline and edge.
    if b"\x00" not in body:
        codec = _UTF8_BOM_CODEC if body.startswith(_UTF8_BOM) else "utf-8"
        try:
            text = body.decode(codec)
        except UnicodeDecodeError:
            pass
        else:
            display = text.translate(_DISPLAY_CONTROLS)
            encoding = _UTF8_BOM_CODEC if codec == _UTF8_BOM_CODEC else None
            return display, encoding, display != text

    lines = []
    encodings = set()
    lossy = False

    def append_line(raw: bytes, codec: str | None) -> None:
        nonlocal lossy
        decoded, encoding, replaced = _decode_line(raw, codec)
        if encoding is not None and (encoding != "utf-8" or not raw.isascii()):
            encodings.add(encoding)
        display = decoded.translate(_DISPLAY_CONTROLS)
        lossy = lossy or replaced or (display != decoded)
        lines.append(display)

    start = 0
    for match in _LINE_FEED.finditer(body):
        end, codec = _wide_line(body, start, match.start())
        append_line(body[start:end], codec)
        start = end
    if start < len(body):
        tail = body[start:]
        append_line(tail, _wide_tail_codec(tail))
    encoding = "mixed" if len(encodings) > 1 else next(iter(encodings), None)
    return "".join(lines), encoding if encoding != "utf-8" else None, lossy


def result_payload(dispatch, outcome) -> dict | None:
    """Return the result payload, or None for a read whose bytes are not UTF-8."""
    body = outcome.body
    encoding = None
    lossy = False
    if dispatch.kind == "command":
        command = getattr(dispatch, "command_text", None)
        if isinstance(command, str) and command.startswith("$env:PADIEM_MCP_COMMAND_B64="):
            shell = next(
                (name for name in PC_SHELL_NAMES if f";$env:PADIEM_MCP_SHELL='{name}';" in command),
                None,
            )
            streams = read_system_shell_streams(body) if shell is not None else None
            if streams is not None:
                body = combine_process_streams(*streams) if shell == SHELL_POWERSHELL else b"".join(streams)
        text, encoding, lossy = _command_text(body)
    else:
        try:
            text = body.decode("utf-8") if body else ""
        except UnicodeDecodeError:
            return None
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
