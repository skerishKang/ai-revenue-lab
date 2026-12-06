"""Measure file candidates from offline directory copies using metadata only."""
from __future__ import annotations

import re
import stat
from datetime import datetime, timezone

from .history_ids import validate_conversation_id
from .oracle_mesh_shell_input import shell_input_ref
from .retention_preview_queries import Total, connector_scope, utc_stamp


def _metadata(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    # Skip links and Windows directory junctions at every level of the copy.
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return None
    return info


def _directory(path):
    info = _metadata(path)
    return info is not None and stat.S_ISDIR(info.st_mode)


def _regular_file(path):
    info = _metadata(path)
    return info if info is not None and stat.S_ISREG(info.st_mode) else None


def _entries(path):
    return path.iterdir() if _directory(path) else ()


def _total(files):
    count, size, oldest = 0, 0, None
    for info, date in files:
        count += 1
        size += info.st_size
        oldest = date if oldest is None else min(oldest, date)
    return Total(count, size, oldest)


def _mtime(info):
    return datetime.fromtimestamp(info.st_mtime, timezone.utc).date().isoformat()


def _originals(root, candidates):
    prefix = root / "claw-model-context"
    if not _directory(prefix):
        return
    prefix = prefix / "v1"
    if not _directory(prefix):
        return
    for conversation, date in candidates:
        try:
            key = validate_conversation_id(conversation)
        except ValueError:
            continue
        if key is None or key != conversation:
            continue
        for path in _entries(prefix / key):
            if path.suffix == ".utf8" and (info := _regular_file(path)) is not None:
                yield info, date


def original_totals(db, root, cutoffs):
    if not _directory(root):
        raise ValueError("invalid object snapshot")
    deleted = utc_stamp("deleted_at")
    deleted_rows = db.execute(
        f"SELECT id, date({deleted}) FROM conversations "
        f"WHERE deleted_at IS NOT NULL AND ({deleted}) < julianday(?)",
        (cutoffs["deleted_conversations"],),
    )
    result = {"deleted_conversation_originals": _total(_originals(root, deleted_rows))}
    cte, values = connector_scope()
    connector_rows = db.execute(
        f"{cte} SELECT id, date(activity) FROM candidates WHERE activity < julianday(?)",
        (*values, max(cutoffs["connector_conversations"], cutoffs["connector_originals"])),
    )
    result["connector_originals"] = _total(_originals(root, connector_rows))
    return result


def _output_files(root, cutoff, suffixes):
    for scope in _entries(root):
        for path in _entries(scope):
            if path.suffix not in suffixes:
                continue
            info = _regular_file(path)
            if info is None or info.st_mtime > cutoff:
                continue
            age = _mtime(info)
            yield info, age
            if path.suffix in {".bin", ".part"} and (sidecar := _regular_file(path.with_suffix(".json"))):
                yield sidecar, age


_SHELL_FILE = re.compile(r"[0-9a-f]{64}-[0-9a-f]{32}\.json(?:\.tmp)?")


def _shell_input_files(db, root, cutoff):
    if not _directory(root):
        return
    active, ended = set(), set()
    for command, state, termination in db.execute(
        "SELECT command_text, state, termination FROM queue_db.oracle_mesh_dispatch "
        "WHERE kind='command' AND command_text GLOB 'pc-shell-input:v1:*'"
    ):
        marker = shell_input_ref(command)
        if marker is not None:
            names = ended if state in {"done", "failed"} or termination == "cancelled" else active
            names.add(f"{marker.scope}-{marker.ref}.json")
    for path in _entries(root):
        if _SHELL_FILE.fullmatch(path.name) is None:
            continue
        marker_name = path.name.removesuffix(".tmp")
        if marker_name in active:
            continue
        info = _regular_file(path)
        if info is not None and (info.st_mtime <= cutoff or (path.suffix == ".json" and marker_name in ended)):
            yield info, _mtime(info)


def pc_file_totals(db, root, output_cutoff, input_cutoff):
    if not _directory(root):
        raise ValueError("invalid queue file snapshot")
    return {
        "pc_output_files": _total(_output_files(root / "outputs", output_cutoff, {".bin"})),
        "pc_upload_files": _total(_output_files(root / "uploads", output_cutoff, {".part", ".done", ".ref", ".tmp"})),
        "pc_shell_input_files": _total(_shell_input_files(db, root / "shell-inputs", input_cutoff)),
    }
