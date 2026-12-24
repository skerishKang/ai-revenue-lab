"""#9124 files level 6 - asking the installed document parser whether one file holds a text.

This helper reads no document format itself. The installer puts one fixed parser beside this helper
(``padiem-document-parser.exe``), and the server's own search command has always run that one. Here the
helper runs the same file the same way: only from the fixed folder, only when it is byte for byte the
one its release manifest names, with the document's bytes on its standard input and no path on its
command line.

* Without that parser, or with one that is not the manifest's, there is no answer: ``ParserMissing``.
* One document gets at most the time one file read of this helper may take.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from .helper_child_process import launch_helper_child
from .helper_file_ops import _CHECK_EVERY, FILE_OP_DEADLINE_SECONDS

MEDIA = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".hwpx": "application/hwp+zip",
}
_MAGIC = b"PADIEM-PC-DOC/2\n"
_HELPER, _PARSER = "padiem-user-helper.exe", "padiem-document-parser.exe"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc[0-9]+)?")
_CODE = re.compile(r"[a-z][a-z0-9_]*")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LINK = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)

_LOCK = threading.Lock()
_CHECKED: dict[str, Any] = {}


class ParserMissing(Exception):
    """There is no parser here that may be run."""


def install_folder() -> Path:
    """Where the installer puts the helper and its parser; nothing a caller says changes it."""
    return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Padiem"


def _face(path: Path) -> tuple[int, int]:
    status = os.lstat(path)
    if getattr(status, "st_file_attributes", 0) & _LINK or not stat.S_ISREG(status.st_mode):
        raise ParserMissing("not a plain file")
    return status.st_size, status.st_mtime_ns


def _named_parser(manifest: bytes) -> tuple[str, int, str]:
    """(version, size, digest) of the parser one release manifest names."""
    value = json.loads(manifest.decode("utf-8"))
    helper, parser = value["artifacts"]
    if (value["schema"] != 1 or helper["filename"] != _HELPER or parser["filename"] != _PARSER
            or not _VERSION.fullmatch(value["version"]) or not _DIGEST.fullmatch(parser["sha256"])):
        raise ParserMissing("the release manifest is not one")
    return value["version"], parser["size_bytes"], parser["sha256"]


def parser_command() -> list[str]:
    """How the verified parser is started; ParserMissing when there is none. Checked again when a file changed."""
    folder = install_folder()
    manifest, parser = folder / "pc-helper-manifest.json", folder / _PARSER
    try:
        faces = (_face(manifest), _face(parser))
        with _LOCK:
            if _CHECKED.get("faces") != faces:
                version, size, digest = _named_parser(manifest.read_bytes())
                if faces[1][0] != size or hashlib.sha256(parser.read_bytes()).hexdigest() != digest:
                    raise ParserMissing("the parser is not the one the manifest names")
                said = subprocess.run([str(parser), "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                                      timeout=FILE_OP_DEADLINE_SECONDS, creationflags=_NO_WINDOW)
                if said.returncode != 0 or said.stdout.decode("ascii", "replace").strip() != version:
                    raise ParserMissing("the parser is another version")
                _CHECKED["faces"] = faces
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise ParserMissing("no parser is installed") from exc
    return [str(parser)]


def _feed(process: subprocess.Popen, head: bytes, source: Any) -> None:
    try:
        with process.stdin as pipe:
            pipe.write(head)
            shutil.copyfileobj(source, pipe)
    except OSError:
        return  # the parser ended first; what it said (or did not) is the answer


def search_document(source: Any, *, name: str, size: int, query: str, tick: Callable[[], None]) -> dict[str, Any]:
    """``{"snippet": text or None}`` for a document that was read, ``{"error": word}`` for one that was not."""
    command = parser_command()
    header = json.dumps({"mode": "search", "size_bytes": size, "name": name, "query": query,
                         "media_type": MEDIA[os.path.splitext(name)[1].lower()]}, ensure_ascii=False).encode("utf-8")
    with tempfile.TemporaryFile() as said:
        process, job = launch_helper_child(command, stdin=subprocess.PIPE, stdout=said, stderr=subprocess.DEVNULL,
                                           creationflags=_NO_WINDOW)
        try:
            feeder = threading.Thread(
                target=_feed, args=(process, _MAGIC + len(header).to_bytes(4, "big") + header, source), daemon=True)
            feeder.start()
            for _ in range(_CHECK_EVERY):
                tick()
                try:
                    process.wait(timeout=FILE_OP_DEADLINE_SECONDS / _CHECK_EVERY)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                return {"error": "parser_timeout"}
            feeder.join(FILE_OP_DEADLINE_SECONDS)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if job is not None:
                job.close()
        said.seek(0, io.SEEK_SET)
        try:
            answer = json.loads(said.read().decode("utf-8"))
        except ValueError:
            return {"error": "parser_execution_failed"}
    if not isinstance(answer, dict) or type(answer.get("ok")) is not bool:
        return {"error": "parser_execution_failed"}
    if answer["ok"]:
        snippet = answer.get("snippet")
        return {"snippet": snippet if isinstance(snippet, str) else None}
    word = answer.get("error")
    return {"error": word if isinstance(word, str) and _CODE.fullmatch(word) else "parse_failed"}


__all__ = ["MEDIA", "ParserMissing", "install_folder", "parser_command", "search_document"]
