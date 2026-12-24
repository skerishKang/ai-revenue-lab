"""What a finished PC command says, from the bytes the PC captured.

One set of rules for whoever stores a result: the text, its hash and its marks must come out the same
whoever reads the bytes, because a result that arrives twice is recognised by exactly those. The line
rules themselves are the ones stored output is shown with (``output_store``).
"""
from __future__ import annotations

import base64
import hashlib

from .output_store import (
    _LINE_FEED, _UTF8_BOM, _UTF8_BOM_CODEC, _decode_line, _wide_line, _wide_tail_codec,
    render_powershell_stderr,
)
from .pc_shell_selection import PC_SHELL_NAMES, PC_SHELL_STREAMS_PREFIX, SHELL_POWERSHELL

__all__ = ["combine_process_streams", "command_text", "helper_ending", "read_system_shell_streams",
           "render_powershell_stderr", "result_payload"]

_DISPLAY_CONTROLS = {
    code: f"\\x{code:02x}" for code in range(32) if code not in (9, 10, 13)
}
_ENDED = {"ok": "exited", "error": "exited", "cancelled": "cancelled"}


def combine_process_streams(stdout: bytes, stderr: bytes) -> bytes:
    """Standard output, then the errors with PowerShell's tagged documents made readable."""
    return stdout + render_powershell_stderr(stderr)


def read_system_shell_streams(body: bytes) -> tuple[bytes, bytes] | None:
    """Unpack the single ASCII record from the system PowerShell dispatcher."""
    prefix = PC_SHELL_STREAMS_PREFIX.encode("ascii")
    record = body.rstrip(b"\r\n")
    if not record.startswith(prefix):
        return None
    stdout, delimiter, stderr = record[len(prefix):].partition(b":")
    if not delimiter:
        return None
    try:
        return base64.b64decode(stdout, validate=True), base64.b64decode(stderr, validate=True)
    except ValueError:
        return None


def helper_ending(status: str, exit_code: int | None) -> tuple[str, int | None] | None:
    """How a job a PC helper ran ended: the termination word and the exit code, None for no known status."""
    termination = _ENDED.get(status)
    if termination is None:
        return None
    if termination == "cancelled":
        return termination, None
    return ("no_exit_code", None) if exit_code is None else (termination, exit_code)


def command_text(body: bytes) -> tuple[str, str | None, bool]:
    """The output as text, its encoding when it is not plain UTF-8, and whether anything was lost.

    Command output can hold several encodings, because native processes share one pipe: each line is
    read on its own, and ``mixed`` names more than one of them.
    """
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


def result_payload(dispatch, outcome, *, stream_bytes: int) -> dict | None:
    """Return the result payload, or None for a read whose bytes are not UTF-8.

    The bytes that actually travel on the result wire own its hash. ``stream_bytes`` is the largest raw
    stream the receiver keeps; a longer one rides as its size and digest only.
    """
    body = outcome.body
    encoding = None
    lossy = False
    streams = None
    if dispatch.kind == "command":
        command = getattr(dispatch, "command_text", None)
        streams = None
        if isinstance(command, str) and command.startswith("$env:PADIEM_MCP_COMMAND_B64="):
            shell = next(
                (name for name in PC_SHELL_NAMES if f";$env:PADIEM_MCP_SHELL='{name}';" in command),
                None,
            )
            streams = read_system_shell_streams(body) if shell is not None else None
            if streams is not None:
                body = combine_process_streams(*streams) if shell == SHELL_POWERSHELL else b"".join(streams)
        if streams is None:
            raw_stdout = getattr(outcome, "stream_stdout", None)
            raw_stderr = getattr(outcome, "stream_stderr", None)
            if isinstance(raw_stdout, (bytes, bytearray)) and isinstance(raw_stderr, (bytes, bytearray)):
                # The caller already combined the display body (stderr rendered);
                # the raw streams ride beside it unchanged (#9124-10).
                streams = (bytes(raw_stdout), bytes(raw_stderr))
            else:
                # #9124-10: a plain command body can still carry PowerShell's
                # CLIXML stderr (console and legacy lanes). Render it for
                # display here, the one display conversion point.
                body = render_powershell_stderr(body)
        text, encoding, lossy = command_text(body)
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
    if dispatch.kind == "read":
        # #107: the read lane names whether its bytes were an image. The
        # server refuses this key on every other kind, so it rides only here,
        # and only when the outcome recorded a verdict.
        image_flag = getattr(outcome, "content_is_image", None)
        if isinstance(image_flag, bool):
            payload["content_is_image"] = image_flag
    if encoding is not None:
        payload["output_encoding"] = encoding
    if lossy:
        payload["output_encoding_lossy"] = True
        payload["output_original_bytes"] = len(body)
    if streams is not None:
        # #9124-10: each stream exactly as the PC captured it, stderr apart
        # from stdout. The server verifies and stores these bytes unchanged;
        # content_utf8 above stays the display text it already was.
        # Follow-up: a stream over the shared wire envelope (the same 6 MB
        # the server stores originals under) is not carried as bytes at all:
        # only its size and digest ride the wire, and the server records it
        # as too large for the bonus store. The display text is unaffected.
        for name, raw in (("stdout", streams[0]), ("stderr", streams[1])):
            payload[name + "_sha256"] = hashlib.sha256(raw).hexdigest()
            payload[name + "_bytes"] = len(raw)
            if len(raw) <= stream_bytes:
                payload[name + "_b64"] = base64.b64encode(raw).decode("ascii")
    return payload
