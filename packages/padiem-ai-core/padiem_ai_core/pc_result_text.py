"""What a finished PC command says, from the bytes the PC captured.

One set of rules for whoever stores a result: the text, its hash and its marks must come out the same
whoever reads the bytes, because a result that arrives twice is recognised by exactly those. The line
rules themselves are the ones stored output is shown with (``output_store``).
"""
from __future__ import annotations

import base64

from .output_store import (
    _LINE_FEED, _UTF8_BOM, _UTF8_BOM_CODEC, _decode_line, _wide_line, _wide_tail_codec,
    render_powershell_stderr,
)
from .pc_shell_selection import PC_SHELL_STREAMS_PREFIX

__all__ = ["combine_process_streams", "command_text", "helper_ending", "read_system_shell_streams",
           "render_powershell_stderr"]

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
