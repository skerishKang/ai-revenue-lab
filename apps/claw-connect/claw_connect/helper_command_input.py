"""#9124 step six - the user commands this helper runs beyond a plain one: read-only ones and large inputs.

* Read-only. The server marks two fixed texts read-only and no others. This helper holds the same two and
  runs a read-only job only when its request is exactly one of them, in Windows PowerShell, with no
  folder named. Anything else that calls itself read-only is refused before a process exists.
* A large input. The job carries the server's launch text and the SHA-256 of the material. The bytes are
  asked for at the jobs door, kept in memory until they are all here and are exactly the named ones, and
  then written to a file in a new folder only this user can open. The launch text reads that file once,
  removes it and starts the command. Until the bytes are whole no process is started, so a line that
  breaks in the middle leaves a command that did not run.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping

from .helper_change_data import ask_for_all
from .helper_file_ops import FileOpRefused
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: Copies of the server's words (``app.pc_helper_jobs``, ``app.claw_general_pc_intent``,
#: ``app.oracle_mesh_shell_input``); a parity test holds them equal.
COMMANDS_LEVEL_HEADER = "X-Padiem-Device-Commands-Level"
COMMANDS_LEVEL = 2
READ_ONLY_COMMANDS = frozenset({
    "Get-PSDrive -PSProvider FileSystem | Select-Object Name,Root,Used,Free | ConvertTo-Json",
    "hostname.exe",
})
INPUT_FILE_MARK = "{padiem-shell-input-file}"
_DIGEST = re.compile(r"[0-9a-f]{64}")


def is_read_only_request(material: Mapping[str, Any]) -> bool:
    return (material["shell"] == "powershell" and material["cwd"] is None
            and material["command"] in READ_ONLY_COMMANDS)


def input_request(job: Mapping[str, Any], build: Callable[[dict], Any]) -> dict[str, Any] | None:
    """A taken job with a large input: its digest and how its request is built once the file is there."""
    told, text = job.get("input"), job.get("command_text")
    if (type(told) is not dict or set(told) != {"sha256"} or not isinstance(told["sha256"], str)
            or not _DIGEST.fullmatch(told["sha256"]) or not isinstance(text, str) or build(dict(job)) is None):
        return None
    material = json.loads(text)
    if material["command"].count(INPUT_FILE_MARK) != 1:
        return None

    def request(path: str) -> Any:
        # The mark stands inside a single-quoted PowerShell text.
        command = material["command"].replace(INPUT_FILE_MARK, path.replace("'", "''"))
        return build({**job, "command_text": json.dumps({**material, "command": command})})

    return {"sha256": told["sha256"], "request": request}


def _own_folder() -> Path:
    """A new folder in the temporary one that nobody but this user can open."""
    folder = Path(tempfile.gettempdir()).resolve() / ("padiem-input-" + secrets.token_hex(16))
    if sys.platform != "win32":
        folder.mkdir(mode=0o700)
        return folder
    from .user_helper_provisioning import WindowsSecurity

    security = WindowsSecurity()
    user_sid = security.current_user_sid()
    security.create_folder(str(folder), f"O:{user_sid}D:PAI(A;OICI;FA;;;{user_sid})")
    return folder


class _Started:
    """The job's sink for a run that has already said it started."""

    def __init__(self, sink: Any) -> None:
        self._sink, self.stop = sink, sink.stop

    def send(self, frame: dict) -> bool:
        return True if frame.get("status") == "started" else self._sink.send(frame)


def _kept(request: Mapping[str, Any], folder: Path) -> str:
    """The material, whole and exactly the one named, in a file of this folder."""
    data = request["gather"]()
    if hashlib.sha256(data).hexdigest() != request["sha256"]:
        raise FileOpRefused("file_data_mismatch")
    path = folder / "input.json"
    path.write_bytes(data)
    return str(path)


def _did_not_run(sink: Any, refusal: str | None) -> None:
    """The end the launch text gives a command whose input it could not have: one line, and exit code 1."""
    word = "pc_shell_input_digest_mismatch" if refusal == "file_data_mismatch" else "pc_shell_input_unavailable"
    sink.send({"status": "stderr", "data_b64": base64.b64encode((word + "\r\n").encode("ascii")).decode("ascii")})
    sink.send({"status": "ok", "exit_code": 1})


def serve_with_input(request: Mapping[str, Any], sink: Any) -> None:
    """Get the input, then run the command like any other; without the whole input nothing runs."""
    sink.send({"status": "started"})
    folder = None
    try:
        path, refusal = None, None
        try:
            folder = _own_folder()
            path = _kept(request, folder)
        except FileOpRefused as refused:
            refusal = refused.code
            _LOG.warning("helper_command_input stage=gather code=%s", refused.code)
        except OSError as exc:
            log_swallowed_failure(_LOG, event="helper_command_input", stage="keep", exc=exc)
        if refusal == "file_op_stopped" or sink.stop.is_set():
            sink.send({"status": "cancelled"})
        elif path is None:
            _did_not_run(sink, refusal)
        else:
            request["execute"](request["request"](path), _Started(sink))
    finally:
        if folder is not None and os.path.lexists(folder):
            shutil.rmtree(folder, ignore_errors=True)


def gather_input(*, ask: Callable, pause: Callable[[Any], bool]) -> bytes:
    return ask_for_all(ask=ask, pause=pause)


__all__ = ["COMMANDS_LEVEL", "COMMANDS_LEVEL_HEADER", "INPUT_FILE_MARK", "READ_ONLY_COMMANDS", "gather_input",
           "input_request", "is_read_only_request", "serve_with_input"]
