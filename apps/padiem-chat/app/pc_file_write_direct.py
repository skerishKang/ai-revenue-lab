"""The direct path's header on a staged PC change, and the one reading of it (#9124, files level 3).

``led_write_command`` builds the change exactly as the file lane always did and, only while
MESH_QUEUE_PC_HELPER_FILE_WRITES=on in the Chat host, puts a header in front that says the same in
the helper's terms. Off, the text is the builder's own, character for character.

``staged_write`` is what the queue asks before it hands a change to a helper. A change is only
recognised when the command is byte for byte the one this server's builder makes from the header
and the bytes the command itself carries. So the header, the PowerShell text the executor would run
and the approved content cannot differ in one character, and a text nobody recognises stays with
the executor. The builder asks the same question before it lets a header out.

A change travels to the helper inside one answer of the jobs door, and the helper reads an answer up
to one read's length (``READ_LENGTH_MAX``). The command is always longer than that answer, so a
command within the length fits; a longer one gets no header and stays with the executor.
"""
from __future__ import annotations

import hashlib
import os
from base64 import b64decode
from typing import Any, Callable, Mapping

from padiem_ai_core.pc_file_op_wire import (
    OP_EDIT, OP_MKDIR, OP_WRITE, READ_LENGTH_MAX, WRITE_OPS, WRITE_SWITCH_ENV, checked_file_data, checked_file_op,
    decode_file_op, file_op_header,
)
from padiem_ai_core.pc_tool_limits import EDIT_PREVIEW_BYTES

from .oracle_mesh_pc_backup_prune import BACKUP_RETENTION_DAYS
from .oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command

#: The one statement each payload rides in (oracle_mesh_pc_write._pc_write_input_statements).
_STATEMENT = "; %s = [Convert]::FromBase64String('"
_PAYLOADS = {OP_WRITE: {"content": "$payload"}, OP_EDIT: {"old": "$oldText", "new": "$newText"},
             OP_MKDIR: {}}


def writes_switch_on(env: Mapping[str, str] | None = None) -> bool:
    values = os.environ if env is None else env
    return str(values.get(WRITE_SWITCH_ENV, "") or "").strip().lower() == "on"


def refused_change_path(relative: Any) -> bool:
    """With the switch on: a name Windows would trim to another name is refused, not passed on."""
    return (writes_switch_on() and isinstance(relative, str)
            and any(part != part.rstrip(". ") for part in relative.split("/")))


def _measured(prefix: str, encoded: str) -> dict[str, Any]:
    raw = b64decode(encoded, validate=True)
    return {prefix + "bytes": len(raw), prefix + "sha256": hashlib.sha256(raw).hexdigest()}


def _operation(parts: Mapping[str, Any]) -> dict[str, Any] | None:
    op, backup_dir = parts.get("op"), parts.get("backup_dir")
    if op not in WRITE_OPS or not isinstance(backup_dir, str):
        return None
    value = {"v": 1, "op": op, "root": parts.get("root"), "relative": parts.get("relative"),
             "backup_day": backup_dir.rsplit("\\", 1)[-1], "backup_keep_days": BACKUP_RETENTION_DAYS}
    if op == OP_WRITE:
        value.update(append=parts.get("append", False),
                     create_parents=parts.get("allow_create_parents", False),
                     **_measured("", parts["content_b64"]))
    elif op == OP_EDIT:
        value.update(replace_all=parts.get("replace_all", False), preview_bytes=EDIT_PREVIEW_BYTES,
                     **_measured("old_", parts["old_text_b64"]), **_measured("new_", parts["new_text_b64"]))
    return checked_file_op(value)


def _command_of(op: Mapping[str, Any], data: Mapping[str, str]) -> str:
    """The server's own command for one checked operation and its payload texts."""
    root, relative = op["root"], op["relative"]
    return _pc_write_command(
        op=op["op"], root=root, target=root.rstrip("/") + "/" + relative,
        backup_dir=_pc_backup_dir(root, op["backup_day"]), relative=relative,
        content_b64=data.get("content"), old_text_b64=data.get("old"), new_text_b64=data.get("new"),
        append=op.get("append", False), replace_all=op.get("replace_all", False),
        allow_create_parents=op.get("create_parents", False))


def staged_write(command_text: Any) -> tuple[dict[str, Any], dict[str, str]] | None:
    """(operation, payload texts) of a header-led change exactly as this server builds it, else None."""
    op = decode_file_op(command_text)
    if (op is None or op["op"] not in WRITE_OPS or len(command_text) > READ_LENGTH_MAX
            or op["backup_keep_days"] != BACKUP_RETENTION_DAYS
            or op.get("preview_bytes", EDIT_PREVIEW_BYTES) != EDIT_PREVIEW_BYTES):
        return None
    body = command_text[len(file_op_header(op)):]
    data = {}
    for name, variable in _PAYLOADS[op["op"]].items():
        _, found, rest = body.partition(_STATEMENT % variable)
        data[name] = rest.partition("'")[0] if found else None
    if checked_file_data(op, data) is None or body != _command_of(op, data):
        return None
    return op, data


def led_write_command(build: Callable[..., str], **parts: Any) -> str:
    """The change ``build`` makes, led by its header when the switch is on and the header can say it."""
    command = build(**parts)
    operation = _operation(parts) if writes_switch_on() else None
    if operation is None:
        return command
    led = file_op_header(operation) + command
    return led if staged_write(led) is not None else command


__all__ = ["led_write_command", "refused_change_path", "staged_write", "writes_switch_on"]
