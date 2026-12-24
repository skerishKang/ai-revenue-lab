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
command within the length fits. A longer whole-file write is led as ``write_large``: the helper is given
the operation alone and asks for the bytes piece by piece (pc_helper_job_data). Any other change that
long gets no header and stays with the executor.
"""
from __future__ import annotations

import hashlib
import os
from base64 import b64decode
from typing import Any, Callable, Mapping

from padiem_ai_core.pc_file_op_wire import (
    CHANGE_OPS, OP_ATTACH_CHUNK, OP_ATTACH_COMMIT, OP_EDIT, OP_MOVE, OP_WRITE, OP_WRITE_LARGE, READ_LENGTH_MAX,
    WRITE_SWITCH_ENV, checked_file_data, checked_file_op, decode_file_op, file_op_header,
)
from padiem_ai_core.pc_tool_limits import EDIT_PREVIEW_BYTES

from .history_mesh_original import MAX_MESH_PATH_CHARS, MAX_MESH_ROW_BYTES
from .oracle_mesh_pc_attachment import attachment_chunk_command, attachment_commit_command
from .oracle_mesh_pc_backup_prune import BACKUP_RETENTION_DAYS
from .oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command

#: The one statement each payload rides in (oracle_mesh_pc_write._pc_write_input_statements, and
#: ``$chunk`` in oracle_mesh_pc_attachment).
_STATEMENT = "; %s = [Convert]::FromBase64String('"
_PAYLOADS = {OP_WRITE: {"content": "$payload"}, OP_WRITE_LARGE: {"content": "$payload"}, OP_EDIT: {"old": "$oldText", "new": "$newText"},
             OP_ATTACH_CHUNK: {"content": "$chunk"}}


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
    if op not in CHANGE_OPS or not isinstance(backup_dir, str):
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
    elif op == OP_MOVE:
        folder, destination = str(parts.get("root")).rstrip("/") + "/", parts.get("destination")
        if not isinstance(destination, str) or not destination.startswith(folder):
            return None
        value["destination"] = destination.removeprefix(folder)
    elif op == OP_ATTACH_CHUNK:
        value.update(token=parts["token"], offset=parts["offset"], **_measured("", parts["chunk_b64"]))
    elif op == OP_ATTACH_COMMIT:
        value.update(token=parts["token"], bytes=parts["expected_bytes"], sha256=parts["expected_sha256"])
    checked = checked_file_op(value)
    # More bytes than one answer may name at all: only the form that sends them apart can say it.
    return checked_file_op({**value, "op": OP_WRITE_LARGE}) if checked is None and op == OP_WRITE else checked


def _command_of(op: Mapping[str, Any], data: Mapping[str, str]) -> str:
    """The server's own command for one checked operation and its payload texts."""
    root, relative = op["root"], op["relative"]
    folder = root.rstrip("/") + "/"
    where = dict(root=root, target=folder + relative, backup_dir=_pc_backup_dir(root, op["backup_day"]))
    if op["op"] == OP_ATTACH_CHUNK:
        return attachment_chunk_command(token=op["token"], offset=op["offset"], chunk_b64=data["content"], **where)
    if op["op"] == OP_ATTACH_COMMIT:
        return attachment_commit_command(relative=relative, token=op["token"], expected_bytes=op["bytes"],
                                         expected_sha256=op["sha256"], **where)
    return _pc_write_command(
        op=OP_WRITE if op["op"] == OP_WRITE_LARGE else op["op"], relative=relative, **where,
        destination=folder + op["destination"] if op["op"] == OP_MOVE else None,
        content_b64=data.get("content"), old_text_b64=data.get("old"), new_text_b64=data.get("new"),
        append=op.get("append", False), replace_all=op.get("replace_all", False),
        allow_create_parents=op.get("create_parents", False))


def staged_write(command_text: Any) -> tuple[dict[str, Any], dict[str, str]] | None:
    """(operation, payload texts) of a header-led change exactly as this server builds it, else None."""
    op = decode_file_op(command_text)
    if (op is None or op["op"] not in CHANGE_OPS or (len(command_text) > READ_LENGTH_MAX) != (op["op"] == OP_WRITE_LARGE)
            or op["backup_keep_days"] != BACKUP_RETENTION_DAYS
            or op.get("preview_bytes", EDIT_PREVIEW_BYTES) != EDIT_PREVIEW_BYTES):
        return None
    body = command_text[len(file_op_header(op)):]
    data = {}
    for name, variable in _PAYLOADS.get(op["op"], {}).items():
        _, found, rest = body.partition(_STATEMENT % variable)
        data[name] = rest.partition("'")[0] if found else None
    if checked_file_data(op, data) is None or body != _command_of(op, data):
        return None
    return op, data


def led_write_command(build: Callable[..., str], **parts: Any) -> str:
    """The change ``build`` makes, led by its header when the switch is on and the header can say it."""
    return _led(build(**parts), parts)


def led_attachment_chunk(**parts: Any) -> str:
    """One piece of a chat attachment, the same way."""
    return _led(attachment_chunk_command(**parts), {"op": OP_ATTACH_CHUNK, **parts,
                                                    "relative": _below(parts["root"], parts["target"])})


def led_attachment_commit(**parts: Any) -> str:
    """The final step of a chat attachment, the same way."""
    return _led(attachment_commit_command(**parts), {"op": OP_ATTACH_COMMIT, **parts})


def _below(root: str, target: str) -> str:
    return target.removeprefix(root.rstrip("/") + "/")


def _led(command: str, parts: Mapping[str, Any]) -> str:
    operation = _operation(parts) if writes_switch_on() else None
    if operation is None:
        return command
    forms = [operation] + ([{**operation, "op": OP_WRITE_LARGE}] if operation["op"] == OP_WRITE else [])
    # The header must never be what makes a row too long: such a write stays the command it always was.
    room = MAX_MESH_ROW_BYTES - MAX_MESH_PATH_CHARS
    return next((led for led in (file_op_header(form) + command for form in forms)
                 if len(led) <= room and staged_write(led) is not None), command)


__all__ = ["led_attachment_chunk", "led_attachment_commit", "led_write_command", "refused_change_path", "staged_write", "writes_switch_on"]
