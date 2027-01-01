"""#9758 stage 1 - the phone (non-Windows) file executor.

The Windows helper executes server-built shell material. A phone in Termux
has no PowerShell and this lane accepts no shell job at all: it takes the
structured PC-gateway file operations (`claw.pc.list_files`, `read_file`,
`search_files`, `move_file`) and runs them with plain filesystem calls,
inside the folders the owner allowed, and nowhere else.

* Every operation is confined to the allowed roots after resolving links;
  anything outside is refused before work starts.
* `move_file` additionally requires the server-side confirmation marker
  (`confirmed: true`, set by the Chat lane after the owner's confirmation -
  the existing PADIEM confirmation procedure, reused as-is; no new server
  tool is introduced here). Without it the move is refused and nothing on
  disk changes. A completed move appends one JSONL record
  (``from`` -> ``to``) so `undo_move` can reverse exactly that move.
* Anything else - shell, browser, write/edit/delete/mkdir, session control -
  is refused by name. Deleting is out of stage-1 scope entirely.
* Pure stdlib filesystem work: no shell is spawned, so there is no command
  injection surface and the same code runs under Termux `sh` environments
  and on a developer machine for tests.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PAGE_LIMIT = 500  # tier-limit-keep: 3 받는 쪽 한계 - 한 번에 돌려주는 항목 수
READ_LIMIT_BYTES = 65536  # tier-limit-keep: 3 받는 쪽 한계 - 한 번에 읽는 글자 크기
_READ_PEEK_BYTES = READ_LIMIT_BYTES + 1  # tier-limit-keep: 3 받는 쪽 한계 - 초과 확인용 한 바이트 더 읽기
MAX_LIST_DEPTH = 8  # tier-limit-keep: 3 받는 쪽 한계 - 목록 탐색 깊이 상한

LIST_OP = "claw.pc.list_files"
READ_OP = "claw.pc.read_file"
SEARCH_OP = "claw.pc.search_files"
MOVE_OP = "claw.pc.move_file"
COPY_OP = "claw.pc.copy_file"
UNDO_OP = "claw.pc.undo_move"
FILE_OPS = frozenset({LIST_OP, READ_OP, SEARCH_OP, MOVE_OP, COPY_OP, UNDO_OP})
_MUTATING_OPS = frozenset({MOVE_OP, COPY_OP, UNDO_OP})


class PhoneRefused(Exception):
    """A refused phone operation. ``code`` is a short word; never file content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _is_within(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def _iso(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat(timespec="seconds")


def _parse_instant(value: Any) -> float:
    if not isinstance(value, str) or not value:
        raise PhoneRefused("phone_operation_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise PhoneRefused("phone_operation_invalid") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


class PhoneFilesExecutor:
    """Structured file operations confined to the allowed roots."""

    def __init__(self, roots: Sequence[Path | str], record_path: Path | str | None = None) -> None:
        resolved: list[Path] = []
        for root in roots:
            candidate = Path(root).expanduser().resolve()
            if candidate.is_dir() and candidate not in resolved:
                resolved.append(candidate)
        self.roots = resolved
        self.record_path = Path(record_path) if record_path is not None else None

    # -- scope -------------------------------------------------------------
    def _resolve(self, value: Any) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise PhoneRefused("phone_path_invalid")
        candidate = Path(value).expanduser()
        if not candidate.is_absolute():
            raise PhoneRefused("phone_path_outside_scope")
        resolved = candidate.resolve()
        if not _is_within(resolved, self.roots):
            raise PhoneRefused("phone_path_outside_scope")
        return resolved

    # -- operations ----------------------------------------------------------
    def execute(self, operation: Any) -> dict[str, Any]:
        if not isinstance(operation, dict):
            raise PhoneRefused("phone_operation_invalid")
        op = operation.get("op")
        if op not in FILE_OPS:
            raise PhoneRefused("phone_operation_refused")
        handler = {
            LIST_OP: self._list_files,
            READ_OP: self._read_file,
            SEARCH_OP: self._search_files,
            MOVE_OP: self._move_file,
            COPY_OP: self._copy_file,
            UNDO_OP: self._undo_move,
        }[op]
        return handler(operation)

    def _entry(self, path: Path) -> dict[str, Any]:
        try:
            info = path.stat()
        except OSError:
            raise PhoneRefused("phone_path_unreadable") from None
        is_dir = path.is_dir()
        return {
            "name": path.name,
            "path": str(path),
            "type": "dir" if is_dir else "file",
            "size": None if is_dir else info.st_size,
            "modified_at": _iso(info.st_mtime),
        }

    def _pc_row(self, path: Path) -> dict[str, Any]:
        entry = self._entry(path)
        return {
            "Name": entry["name"], "Length": entry["size"],
            "Modified": entry["modified_at"], "PSIsContainer": entry["type"] == "dir",
        }

    def _list_files(self, operation: dict[str, Any]) -> dict[str, Any]:
        root = self._resolve(operation.get("path"))
        depth = operation.get("depth", 1)
        offset = operation.get("offset", 0)
        if type(depth) is not int or not 0 <= depth <= MAX_LIST_DEPTH or type(offset) is not int or offset < 0:
            raise PhoneRefused("phone_operation_invalid")
        if depth > 1 and offset != 0:
            raise PhoneRefused("phone_operation_invalid")
        if root.is_file():
            entry = self._entry(root)
            return {
                "op": LIST_OP, "path": str(root), "entries": [entry],
                "total": 1, "truncated": False, "offset": offset, "has_more": False,
                "target_is_file": True, "items": [self._pc_row(root)],
            }
        if not root.is_dir():
            raise PhoneRefused("phone_path_invalid")
        # The server's own page order is folders first, then name (#5015);
        # depth follows the PC builder: 1 is this folder, 2 adds one level.
        effective_depth = max(depth, 1)
        if effective_depth == 1:
            try:
                children = sorted(
                    root.iterdir(),
                    key=lambda p: (not p.is_dir(), p.name.lower()),
                )
            except OSError:
                raise PhoneRefused("phone_path_unreadable") from None
            total = len(children)
            page = children[offset:offset + PAGE_LIMIT]
            return {
                "op": LIST_OP, "path": str(root),
                "entries": [self._entry(p) for p in page],
                "total": total, "truncated": False, "offset": offset,
                "has_more": offset + len(page) < total, "target_is_file": False,
                "items": [self._pc_row(p) for p in page],
            }
        found: list[tuple[Path, str, int]] = []
        overflow = False

        def walk(directory: Path, level: int) -> None:
            nonlocal overflow
            try:
                children = sorted(directory.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                raise PhoneRefused("phone_path_unreadable") from None
            for child in children:
                if len(found) >= PAGE_LIMIT:
                    overflow = True
                    return
                relative = child.relative_to(root).as_posix()
                found.append((child, relative, level))
                if level < effective_depth and child.is_dir() and not child.is_symlink():
                    walk(child, level + 1)

        walk(root, 1)
        found.sort(key=lambda item: item[1])
        return {
            "op": LIST_OP, "path": str(root),
            "entries": [self._entry(p) for p, _rel, _level in found],
            "total": len(found), "truncated": overflow, "offset": 0,
            "has_more": False, "target_is_file": False, "depth": effective_depth,
            "items": [
                {**self._pc_row(p), "relative_path": rel, "depth": level}
                for p, rel, level in found
            ],
        }

    def _read_file(self, operation: dict[str, Any]) -> dict[str, Any]:
        target = self._resolve(operation.get("path"))
        if not target.is_file():
            raise PhoneRefused("phone_path_invalid")
        try:
            raw = target.read_bytes()[:_READ_PEEK_BYTES]
        except OSError:
            raise PhoneRefused("phone_path_unreadable") from None
        truncated = len(raw) > READ_LIMIT_BYTES
        try:
            content = raw[:READ_LIMIT_BYTES].decode("utf-8")
        except UnicodeDecodeError:
            raise PhoneRefused("phone_read_not_text") from None
        return {"op": READ_OP, "path": str(target), "content": content, "truncated": truncated}

    def _search_files(self, operation: dict[str, Any]) -> dict[str, Any]:
        root = self._resolve(operation.get("path"))
        if not root.is_dir():
            raise PhoneRefused("phone_path_invalid")
        name_contains = operation.get("name_contains")
        extension = operation.get("extension")
        min_size = operation.get("min_size")
        max_size = operation.get("max_size")
        after = operation.get("modified_after")
        before = operation.get("modified_before")
        if name_contains is not None and not isinstance(name_contains, str):
            raise PhoneRefused("phone_operation_invalid")
        if extension is not None:
            if not isinstance(extension, str) or not extension.strip():
                raise PhoneRefused("phone_operation_invalid")
            extension = extension.strip().lower().lstrip(".")
        for bound in (min_size, max_size):
            if bound is not None and (type(bound) is not int or bound < 0):
                raise PhoneRefused("phone_operation_invalid")
        after_ts = _parse_instant(after) if after is not None else None
        before_ts = _parse_instant(before) if before is not None else None
        matches: list[Path] = []
        total = 0
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if not Path(dirpath, d).is_symlink()]
            for name in sorted(filenames):
                candidate = Path(dirpath, name)
                try:
                    info = candidate.stat()
                except OSError:
                    continue
                if name_contains and name_contains.lower() not in name.lower():
                    continue
                if extension is not None and candidate.suffix.lower().lstrip(".") != extension:
                    continue
                if min_size is not None and info.st_size < min_size:
                    continue
                if max_size is not None and info.st_size > max_size:
                    continue
                if after_ts is not None and info.st_mtime < after_ts:
                    continue
                if before_ts is not None and info.st_mtime > before_ts:
                    continue
                total += 1
                if len(matches) < PAGE_LIMIT:
                    matches.append(candidate)
        entries = []
        for candidate in matches:
            entry = self._entry(candidate)
            entry["path"] = candidate.relative_to(root).as_posix()
            entry["size_bytes"] = entry["size"]
            entry["modified_utc"] = entry["modified_at"]
            entries.append(entry)
        return {
            "op": SEARCH_OP, "path": str(root),
            "ok": True, "mode": "name", "query": name_contains or "",
            "engine": "list", "office": "none", "count": len(matches),
            "time_truncated": False, "scan_truncated": False,
            "entries": entries,
            "total": total, "truncated": total > PAGE_LIMIT,
        }

    # -- move + record -------------------------------------------------------
    def _append_record(self, record: dict[str, Any]) -> None:
        if self.record_path is None:
            return
        try:
            self.record_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.record_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            if os.name == "posix":
                self.record_path.chmod(0o600)
        except OSError:
            raise PhoneRefused("phone_record_write_failed") from None

    def _records(self) -> list[dict[str, Any]]:
        if self.record_path is None or not self.record_path.is_file():
            return []
        records: list[dict[str, Any]] = []
        try:
            lines = self.record_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            raise PhoneRefused("phone_record_unreadable") from None
        for line in lines:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
        return records

    def _move_file(self, operation: dict[str, Any]) -> dict[str, Any]:
        source = self._resolve(operation.get("path"))
        destination = self._resolve(operation.get("destination"))
        if operation.get("confirmed") is not True:
            raise PhoneRefused("phone_move_confirmation_required")
        if not source.exists():
            raise PhoneRefused("phone_path_invalid")
        if os.path.lexists(destination):
            raise PhoneRefused("phone_destination_exists")
        if not destination.parent.is_dir():
            raise PhoneRefused("phone_path_invalid")
        if source.is_dir() and _is_within(destination, [source]):
            raise PhoneRefused("phone_move_invalid")
        try:
            shutil.move(str(source), str(destination))
        except OSError:
            raise PhoneRefused("phone_move_failed") from None
        record_id = "mv_" + secrets.token_hex(8)
        record = {
            "record_id": record_id,
            "moved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "op": "move_file", "from": str(source), "to": str(destination),
        }
        self._append_record(record)
        return {"op": MOVE_OP, "from": str(source), "to": str(destination), "record_id": record_id}

    def _copy_file(self, operation: dict[str, Any]) -> dict[str, Any]:
        source = self._resolve(operation.get("path"))
        destination = self._resolve(operation.get("destination"))
        if operation.get("confirmed") is not True:
            raise PhoneRefused("phone_copy_confirmation_required")
        if not source.is_file():
            raise PhoneRefused("phone_path_invalid")
        if os.path.lexists(destination):
            raise PhoneRefused("phone_destination_exists")
        if not destination.parent.is_dir():
            raise PhoneRefused("phone_path_invalid")
        temp = destination.parent / (".padiem-copy-" + secrets.token_hex(8))
        try:
            source_size = source.stat().st_size
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            # Write under a temporary name, verify, then rename onto the real
            # name. A failed copy leaves no partial file at the destination.
            with source.open("rb") as src, temp.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            copied_size = temp.stat().st_size
            copied_hash = hashlib.sha256(temp.read_bytes()).hexdigest()
            if copied_size != source_size or copied_hash != source_hash:
                raise PhoneRefused("phone_copy_verification_failed")
            if os.path.lexists(destination):
                raise PhoneRefused("phone_destination_exists")
            os.replace(temp, destination)
        except PhoneRefused:
            raise
        except OSError:
            raise PhoneRefused("phone_copy_failed") from None
        finally:
            try:
                temp.unlink()
            except OSError:
                pass
        return {
            "op": COPY_OP, "from": str(source), "to": str(destination),
            "size": copied_size, "sha256": copied_hash,
        }

    def _undo_move(self, operation: dict[str, Any]) -> dict[str, Any]:
        record_id = operation.get("record_id")
        if not isinstance(record_id, str) or not record_id:
            raise PhoneRefused("phone_operation_invalid")
        records = self._records()
        undone = {r.get("undone_record_id") for r in records}
        original = None
        for record in records:
            if record.get("record_id") == record_id and record.get("op") == "move_file":
                original = record
        if original is None or record_id in undone:
            raise PhoneRefused("phone_record_not_found")
        current = self._resolve(original.get("to"))
        back = self._resolve(original.get("from"))
        if not current.exists() or os.path.lexists(back) or not back.parent.is_dir():
            raise PhoneRefused("phone_undo_unavailable")
        try:
            shutil.move(str(current), str(back))
        except OSError:
            raise PhoneRefused("phone_move_failed") from None
        undo_id = "mv_" + secrets.token_hex(8)
        self._append_record({
            "record_id": undo_id,
            "moved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "op": "undo_move", "undone_record_id": record_id,
            "from": str(current), "to": str(back),
        })
        return {"op": UNDO_OP, "from": str(current), "to": str(back), "record_id": undo_id,
                "undone_record_id": record_id}


def default_allowed_roots() -> list[Path]:
    """The owner's allowed folders: env override, else Termux shared storage."""
    override = os.environ.get("PADIEM_PHONE_ALLOWED_DIRS", "").strip()
    if override:
        return [Path(p) for p in override.split(os.pathsep) if p.strip()]
    shared = Path.home() / "storage" / "shared"
    return [shared / name for name in ("Download", "Pictures", "Documents")]


def default_record_path() -> Path | None:
    try:
        from .device_key_storage import default_key_path

        return default_key_path().parent / "phone-move-record.jsonl"
    except Exception:  # noqa: BLE001 - no home means no record file, moves still work
        return None


def build_phone_request(job: Any) -> dict[str, Any] | None:
    """A direct-door job this phone lane can run, or None (caller refuses it)."""
    if not isinstance(job, dict):
        return None
    operation = job.get("operation")
    if isinstance(operation, dict) and operation.get("phone_file") is True:
        # #9758 stage 2: the server stages phone work as a command-lane row
        # whose command text is the gateway operation as JSON. Only the
        # marker plus a file operation in that text may run here.
        try:
            parsed = json.loads(job.get("command_text") or "")
        except (TypeError, ValueError):
            return None
        if isinstance(parsed, dict) and parsed.get("op") in FILE_OPS:
            return parsed
        return None
    if job.get("kind") != "file":
        return None
    if not isinstance(operation, dict) or operation.get("op") not in FILE_OPS:
        return None
    return dict(operation)


def make_phone_execute(executor: PhoneFilesExecutor) -> Callable[[dict[str, Any], Any], None]:
    """Run one phone operation through the direct helper's frame sink."""

    def _execute(operation: dict[str, Any], sink: Any) -> None:
        sink.send({"status": "started"})
        try:
            result = executor.execute(operation)
        except PhoneRefused as refused:
            sink.send({
                "status": "error", "exit_code": None,
                "stderr_b64": base64.b64encode(refused.code.encode("utf-8")).decode("ascii"),
            })
            return
        # A read answers with the file's own text (the shape the PC read
        # lane returns); every other op answers with its result object.
        if operation.get("op") == READ_OP:
            payload = str(result["content"]).encode("utf-8")
        else:
            payload = json.dumps(result, ensure_ascii=False).encode("utf-8")
        sink.send({"status": "stdout", "data_b64": base64.b64encode(payload).decode("ascii")})
        sink.send({"status": "ok", "exit_code": 0})

    return _execute


def default_phone_execute() -> Callable[[dict[str, Any], Any], None]:
    executor = PhoneFilesExecutor(default_allowed_roots(), record_path=default_record_path())
    return make_phone_execute(executor)
