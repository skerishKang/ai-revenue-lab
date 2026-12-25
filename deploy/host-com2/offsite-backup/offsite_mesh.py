"""The `mesh` target: the MeshCentral identity, bundled in memory and restored to a new folder.

Losing the server key means reinstalling the agent on every connected PC, so the
bundle carries what cannot be made again: `config.json`, every certificate and key
file, and the main database. The events, power and stats databases are never read.

* **No plaintext bundle on disk.** The tar exists only in this process. What reaches
  the store is the same encrypted envelope every other target uses. A restore writes
  the separate files into a folder the operator names, never the tar.
* **A running server is safe to copy.** The main database is an append-only log of one
  JSON document per line, and compaction writes a second file and renames it over the
  first. One open descriptor therefore always reads one file, up to some moment. The
  only thing a copy can catch half done is the line being appended, so every line has
  to parse and the last one has to be finished; if not, the file is read again.
* **Reasons, never contents.** Failures name a reason code. File contents and parser
  messages (which quote contents) are not passed on.
"""
from __future__ import annotations

import io
import json
import os
import stat
import tarfile
import time
from pathlib import Path
from typing import Any

from offsite_common import (
    MESH_SWITCH_ENV, RETRY_ATTEMPTS, OffsiteError, _now,
)

CONFIG_NAME = "config.json"
DB_NAME = "meshcentral.db"
BUNDLE_NAME = "meshcentral-data.tar"
#: MeshCentral keeps certificates and keys as flat files with these two endings.
CERT_SUFFIXES = (".crt", ".key")
#: The identity the agents trust, and the root that signed it. Without these a restored
#: server is a different server to every PC.
REQUIRED_PEM = (
    "agentserver-cert-private.key", "agentserver-cert-public.crt",
    "root-cert-private.key", "root-cert-public.crt",
)
#: MeshCentral writes this document on its first start; a main database always has it.
DB_IDENTITY = "DatabaseIdentifier"


def mesh_enabled(env: dict[str, str]) -> bool:
    return env.get(MESH_SWITCH_ENV, "").strip().lower() == "on"


def _belongs(name: str) -> bool:
    return name in (CONFIG_NAME, DB_NAME) or (
        name.endswith(CERT_SUFFIXES) and "/" not in name and "\\" not in name
    )


def _read_regular(path: Path) -> bytes:
    """One regular file through one descriptor. A link is refused, not followed."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise OffsiteError(f"mesh_file_missing:{path.name}") from None
    except OSError:
        raise OffsiteError(f"mesh_file_unreadable:{path.name}") from None
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OffsiteError(f"mesh_file_not_regular:{path.name}")
        try:
            return handle.read()
        except OSError:
            raise OffsiteError(f"mesh_file_unreadable:{path.name}") from None


def check_database(data: bytes) -> None:
    """Replay the log the way the server does at start, but accept no broken line."""
    if not data:
        raise OffsiteError(f"mesh_file_empty:{DB_NAME}")
    if not data.endswith(b"\n"):
        raise OffsiteError("mesh_db_torn")
    live: set[str] = set()
    for line in data.split(b"\n"):
        if not line:
            continue
        try:
            document = json.loads(line)
        except ValueError:
            document = None
        if not isinstance(document, dict):
            raise OffsiteError("mesh_db_unreadable")
        identity = document.get("_id")
        if not isinstance(identity, str):
            continue  # an index record, not a document
        if document.get("$$deleted") is True:
            live.discard(identity)
        else:
            live.add(identity)
    if DB_IDENTITY not in live:
        raise OffsiteError("mesh_db_unreadable")


def _check_config(data: bytes) -> None:
    try:
        parsed = json.loads(data.decode("utf-8-sig"))
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        raise OffsiteError("mesh_config_unreadable")


def check_files(files: dict[str, bytes]) -> None:
    """The one rule for a usable set, applied before the upload and after the download."""
    for name in (CONFIG_NAME, DB_NAME, *REQUIRED_PEM):
        if name not in files:
            raise OffsiteError(f"mesh_file_missing:{name}")
    for name, data in files.items():
        if not data.strip():
            raise OffsiteError(f"mesh_file_empty:{name}")
    for name in REQUIRED_PEM:
        if b"-----BEGIN " not in files[name] or b"-----END " not in files[name]:
            raise OffsiteError(f"mesh_file_not_pem:{name}")
    _check_config(files[CONFIG_NAME])
    check_database(files[DB_NAME])


def _read_database(path: Path) -> bytes:
    """The main database, read again when the first copy caught a line half written."""
    for attempt in range(RETRY_ATTEMPTS):
        data = _read_regular(path)
        try:
            check_database(data)
        except OffsiteError:
            if attempt == RETRY_ATTEMPTS - 1:
                raise
            time.sleep(1 + attempt)
        else:
            return data
    raise OffsiteError("mesh_db_unreadable")


def capture(directory: Path) -> dict[str, bytes]:
    try:
        names = sorted(
            entry.name for entry in directory.iterdir() if entry.name.endswith(CERT_SUFFIXES)
        )
    except OSError:
        raise OffsiteError("mesh_data_unreadable") from None
    files = {name: _read_regular(directory / name) for name in (CONFIG_NAME, *names)}
    files[DB_NAME] = _read_database(directory / DB_NAME)
    check_files(files)
    return files


def pack(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name in sorted(files):
            member = tarfile.TarInfo(name)
            member.size = len(files[name])
            member.mode = 0o600
            archive.addfile(member, io.BytesIO(files[name]))
    return buffer.getvalue()


def unpack(bundle: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:") as archive:
            for member in archive.getmembers():
                if not member.isreg() or not _belongs(member.name) or member.name in files:
                    raise OffsiteError("mesh_bundle_unexpected_member")
                files[member.name] = archive.extractfile(member).read()
    except tarfile.TarError:
        raise OffsiteError("mesh_bundle_unreadable") from None
    check_files(files)
    return files


def bundle(directory: Path) -> tuple[bytes, dict[str, Any]]:
    """The tar to encrypt, and the manifest fields that say what it is."""
    captured = _now().strftime("%Y-%m-%dT%H:%M:%SZ")
    files = capture(directory)
    return pack(files), {
        "source_file": BUNDLE_NAME, "files": len(files), "captured_utc": captured,
    }


def _write_new_folder(files: dict[str, bytes], target: Path) -> None:
    """Into an absent or empty folder only, so a live data folder can never be the target."""
    try:
        target.mkdir(mode=0o700, exist_ok=True)
        if any(target.iterdir()):
            raise OffsiteError("restore_target_not_empty")
        os.chmod(target, 0o700)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        for name, data in files.items():
            with os.fdopen(os.open(target / name, flags, 0o600), "wb") as handle:
                handle.write(data)
    except OSError:
        raise OffsiteError("restore_target_unwritable") from None


def restore_mesh(
    plaintext: bytes, manifest: dict[str, Any], *, target: Path | None, replace: bool,
) -> dict[str, Any]:
    """Check the decrypted bundle; with a target, also write its files out."""
    if replace:
        raise OffsiteError("mesh_restore_never_replaces")
    files = unpack(plaintext)
    if target is not None:
        _write_new_folder(files, target)
    return {
        "service": manifest["service"], "backup_id": manifest["backup_id"],
        "bytes": len(plaintext), "plaintext_sha256": manifest["plaintext_sha256"],
        "check": "mesh_bundle", "files": len(files), "target": str(target) if target else "-",
    }


def rehearse_mesh(row: dict[str, Any], restored: dict[str, Any]) -> dict[str, Any]:
    """What came back decrypts to the very bundle that was sent, and passes the same check."""
    if restored["plaintext_sha256"] != row["plaintext_sha256"]:
        raise OffsiteError("rehearse_source_sha_mismatch")
    return {
        "service": row["service"], "backup_id": row["backup_id"],
        "source_file": row["source_file"], "bytes": restored["bytes"],
        "files": restored["files"], "sha256": restored["plaintext_sha256"],
    }
