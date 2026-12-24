"""Build a UTF-8 result without losing mixed Windows command output.

The bytes that actually travel on the result wire own its hash. How captured bytes become that text is
``padiem_ai_core.pc_result_text``, shared with the server. File reads still require their existing,
unmodified UTF-8 payload.
"""
from __future__ import annotations

import base64
import hashlib

from padiem_ai_core.pc_result_text import (
    combine_process_streams, command_text, read_system_shell_streams, render_powershell_stderr,
)
from padiem_ai_core.pc_shell_selection import PC_SHELL_NAMES, SHELL_POWERSHELL

from .local_agent_meshcentral_private_reader import MAX_READ_ENVELOPE_BYTES


def result_payload(dispatch, outcome) -> dict | None:
    """Return the result payload, or None for a read whose bytes are not UTF-8."""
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
            if len(raw) <= MAX_READ_ENVELOPE_BYTES:
                payload[name + "_b64"] = base64.b64encode(raw).decode("ascii")
    return payload
