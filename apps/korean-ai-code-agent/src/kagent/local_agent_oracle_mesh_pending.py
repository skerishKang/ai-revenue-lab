"""Durable held-result storage for the Oracle Mesh executor."""
from __future__ import annotations
import hashlib
import json
import os
import threading
import time
from typing import Any, Callable, Optional

#: Pending-result files under the pending dir. The body travels as raw bytes
#: beside the JSON meta so no hex/base64 copy inflates a large output. A body
#: written by this revision is named after its own digest, so a new result
#: never truncates the body an existing manifest still points at.
_PENDING_META_NAME = "pending-result.json"
_PENDING_BODY_NAME = "pending-result.body"
_PENDING_BODY_PREFIX = "pending-result-"
_PENDING_BODY_SUFFIX = ".body"

#: Off unless a deployment names an ON word: the held copy is then written while the result is
#: posted, not before it.
PERSIST_BESIDE_SUBMIT_ENV = "ORACLE_MESH_PERSIST_BESIDE_SUBMIT"


def persist_beside_submit(env: Any = None) -> bool:
    source = os.environ if env is None else env
    return str(source.get(PERSIST_BESIDE_SUBMIT_ENV, "") or "").strip().lower() in ("on", "1", "true", "yes")


class PendingPersistenceMixin:
    """Methods for persisting and restoring an already-executed result."""

    # ---- held-result persistence -------------------------------------
    def _pending_dir_path(self) -> Optional[str]:
        import os

        if not isinstance(self._pending_dir, str) or not self._pending_dir:
            return None
        return self._pending_dir

    def _pending_meta_path(self) -> Optional[str]:
        import os

        directory = self._pending_dir_path()
        if directory is None:
            return None
        return os.path.join(directory, _PENDING_META_NAME)

    @staticmethod
    def _pending_body_name(digest: str) -> str:
        """The body file is named after its own digest.

        A new held result therefore lands in a new file instead of truncating
        the body an existing manifest still points at, which is what makes the
        two-step commit below safe.
        """
        return _PENDING_BODY_PREFIX + digest[:32] + _PENDING_BODY_SUFFIX

    @staticmethod
    def _atomic_write(directory: str, name: str, payload: bytes) -> None:
        """Create-or-replace one file, fully written, or leave the old one alone.

        Node/POSIX guarantee ``os.replace`` is atomic within a directory, and
        the fsync puts the bytes on disk; ``_sync_directory`` puts the renames
        there, once for all the files of one held result. The previous code opened
        the live file with ``O_TRUNC`` and ignored the error, so a full disk or a
        crash mid-write destroyed the only copy of an execution the PC had already
        performed.
        """
        import tempfile

        fd, temp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, os.path.join(directory, name))
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    @staticmethod
    def _sync_directory(directory: str) -> None:
        """Put the renames of the files written just before this on disk."""
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return  # not every platform lets a directory be fsynced
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)

    def _start_persist(self, dispatch: Any) -> Callable[[], Optional[str]]:
        """Make the held result durable; the answer waits for that and names its failure, if any.

        By default it is durable when this returns, so before the post. With
        ``ORACLE_MESH_PERSIST_BESIDE_SUBMIT`` it is written by a thread of its own while the
        caller posts. The write starts at the same instant and takes as long, so a crash can lose
        the result only in the same stretch as before: until the copy is on disk, and no longer
        once the server has it. The caller asks for the answer on every way out, before it touches
        the held result again.
        """
        started = time.monotonic()

        def write() -> Optional[str]:
            error = self._persist_pending()
            self._trace_persist(dispatch, started, error)
            return error

        if not persist_beside_submit():
            error = write()
            return lambda: error
        ended: list[tuple[Optional[str], Optional[Exception]]] = []

        def run() -> None:
            try:
                ended.append((write(), None))
            except Exception as exc:
                ended.append((None, exc))

        writer = threading.Thread(target=run, name="oracle-mesh-persist", daemon=True)
        try:
            writer.start()
        except RuntimeError:  # no thread to be had: written before the post, as by default
            error = write()
            return lambda: error

        def finished() -> Optional[str]:
            writer.join()
            error, exc = ended[0]
            if exc is not None:
                raise exc
            return error

        return finished

    def _persist_pending(self) -> Optional[str]:
        """Make the held result durable.

        Returns ``None`` when the result is durable (or already was), and the
        OSError name when it is not — the caller reports that instead of
        pretending a write that failed happened. A crash between a real
        execution and the server's acceptance must never re-execute the PC
        command on restart, so recovery only resends these exact bytes.

        Commit order: the content-addressed body first, then the manifest that
        names it. A crash between the two leaves the previous complete pair
        readable and the new body unreferenced, never a manifest whose bytes
        are gone. The directory is synced once, after both renames: until then
        the new result is not held yet, whichever of them reached the disk.
        """
        directory = self._pending_dir_path()
        if directory is None or self._pending is None:
            return None
        dispatch, outcome = self._pending
        if dispatch.kind == "document":
            # #9124: the body is a member's whole file on its way to the parser. It never touches this
            # disk: the queue still holds it until the result is recorded and hands it over again.
            return None
        digest = hashlib.sha256(outcome.body).hexdigest()
        body_name = self._pending_body_name(digest)
        meta = {
            "dispatch_id": dispatch.dispatch_id,
            "nonce": dispatch.nonce,
            "node_ref": dispatch.node_ref,
            "file_path": dispatch.file_path,
            "command_id": dispatch.command_id,
            "run_id": dispatch.run_id,
            "kind": dispatch.kind,
            "command_text": dispatch.command_text,
            "max_bytes": dispatch.max_bytes,
            "background": dispatch.background,
            "shell_detached": dispatch.shell_detached,
            "owner_ref": dispatch.owner_ref,
            "termination": outcome.termination,
            "exit_code": outcome.exit_code,
            "note": outcome.note if isinstance(outcome.note, str) else "",
            "content_sha256": digest,
            "content_bytes": len(outcome.body),
            "body_name": body_name,
        }
        if outcome.helper_receipt is not None:
            meta["helper_receipt"] = outcome.helper_receipt
        if outcome.content_is_image is not None:
            meta["content_is_image"] = outcome.content_is_image
        encoded = json.dumps(meta).encode("utf-8")
        meta_path = os.path.join(directory, _PENDING_META_NAME)
        if self._pending_body_name_matches(meta_path, encoded):
            # The exact same held result is already durable. A plain resend
            # rewrites nothing, so the good copy is never exposed to a write
            # that cannot change it.
            self._pending_body = body_name
            return None
        try:
            if not os.path.exists(os.path.join(directory, body_name)):
                self._atomic_write(directory, body_name, outcome.body)
            self._atomic_write(directory, _PENDING_META_NAME, encoded)
            self._sync_directory(directory)
        except OSError as exc:
            return type(exc).__name__
        previous = self._pending_body
        if previous is not None and previous != body_name:
            try:
                os.remove(os.path.join(directory, previous))
            except OSError:
                pass  # an unreferenced body is harmless; the manifest is current
        self._pending_body = body_name
        return None

    def _pending_body_name_matches(self, meta_path: str, encoded: bytes) -> bool:
        import os

        try:
            with open(meta_path, "rb") as handle:
                current = handle.read()
        except OSError:
            return False
        if current != encoded:
            return False
        try:
            manifest = json.loads(current.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return False
        name = manifest.get("body_name") if isinstance(manifest, dict) else None
        if not isinstance(name, str) or not name:
            return False
        return os.path.exists(os.path.join(os.path.dirname(meta_path), name))

    @staticmethod
    def _safe_quarantine_stem(dispatch_id: str) -> str:
        import hashlib as _hashlib

        if (
            isinstance(dispatch_id, str)
            and dispatch_id
            and len(dispatch_id) <= 128
            and all(ch.isalnum() or ch in "-_." for ch in dispatch_id)
        ):
            return dispatch_id
        return "id-" + _hashlib.sha256(str(dispatch_id).encode("utf-8")).hexdigest()[:16]

    def _clear_persisted_pending(self) -> None:
        """Drop the accepted manifest and the body it names, nothing newer.

        Bodies are removed through the manifest that references them, so an
        accepted result cannot delete a body another result still points at.
        """
        import os

        directory = self._pending_dir_path()
        if directory is None:
            return
        meta_path = os.path.join(directory, _PENDING_META_NAME)
        names = [_PENDING_META_NAME]
        try:
            with open(meta_path, "rb") as handle:
                manifest = json.loads(handle.read().decode("utf-8"))
            if isinstance(manifest, dict) and isinstance(manifest.get("body_name"), str):
                names.append(manifest["body_name"])
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        if self._pending_body:
            names.append(self._pending_body)
        names.append(_PENDING_BODY_NAME)  # pre-content-addressed layout
        for name in dict.fromkeys(names):
            try:
                os.remove(os.path.join(directory, name))
            except OSError:
                pass
        self._pending_body = None

    def _quarantine_pending(self, *, reason: str, status: Any = None, code: Any = None) -> dict[str, Any]:
        """Preserve a permanently refused result and release the queue.

        The bytes, the dispatch identity and the refusal cause stay on disk
        under a dispatch-derived name; nothing is re-executed and nothing is
        silently discarded.
        """
        import os
        import time

        dispatch, outcome = self._pending if self._pending is not None else (None, None)
        stem = self._safe_quarantine_stem(
            dispatch.dispatch_id if dispatch is not None else "unknown"
        )
        record: dict[str, Any] = {
            "reason": reason,
            "status": status,
            "code": code,
            "quarantined_at": int(time.time()),
        }
        quarantine_path: Any = None
        persist_error: Any = None
        if self._pending is not None and self._pending_dir:
            body = outcome.body if outcome is not None else b""
            keep_body = dispatch.kind != "document"          # a member's own file is never kept as evidence
            record.update({
                "dispatch_id": dispatch.dispatch_id,
                "nonce_sha256": hashlib.sha256(dispatch.nonce.encode("utf-8")).hexdigest(),
                "node_ref": dispatch.node_ref,
                "run_id": dispatch.run_id,
                "kind": dispatch.kind,
                "max_bytes": dispatch.max_bytes,
                "termination": outcome.termination,
                "exit_code": outcome.exit_code,
                "note": outcome.note if isinstance(outcome.note, str) else "",
                "content_sha256": hashlib.sha256(body).hexdigest(),
                "content_bytes": len(body),
            })
            base = os.path.join(self._pending_dir, "quarantine-" + stem)
            quarantine_path = base + ".json"
            body_name = os.path.basename(base) + ".body"
            record["body_name"] = body_name if keep_body else None
            persist_error: Any = None
            try:
                if keep_body and not os.path.exists(base + ".body"):
                    self._atomic_write(self._pending_dir, body_name, body)
                if not os.path.exists(quarantine_path):
                    self._atomic_write(
                        self._pending_dir, os.path.basename(quarantine_path),
                        json.dumps(record).encode("utf-8"),
                    )
            except OSError as exc:
                # The cause is reported instead of swallowed: a quarantine that
                # could not be written must not look like preserved evidence.
                persist_error = type(exc).__name__
                record["persist_error"] = persist_error
                try:
                    self._atomic_write(
                        self._pending_dir, os.path.basename(quarantine_path),
                        json.dumps(record).encode("utf-8"),
                    )
                except OSError:
                    quarantine_path = None
            self._sync_directory(self._pending_dir)
        self._pending = None
        self._rejections = 0
        self._transients = 0
        self._clear_persisted_pending()
        report: dict[str, Any] = {
            "ok": False, "dropped": True, "quarantined": True,
            "quarantine_path": quarantine_path, "status": status, "code": code,
            "reason": reason,
        }
        if persist_error is not None:
            report["persist_error"] = persist_error
        return report

    def load_pending(self) -> bool:
        """Recover a result held across a restart: resend-only, never re-run.

        Returns True when a held result was restored. A corrupt or foreign
        file is quarantined aside, never executed: recovery resends bytes the
        PC really produced, nothing else.
        """
        import os
        from .local_agent_oracle_mesh_executor import (
            OracleMeshDispatch, OracleMeshExecutionOutcome,
            OracleMeshChannelRefused, ContractError, _require_text,
            _effective_read_bound, parse_user_helper_receipt,
        )

        directory = self._pending_dir_path()
        if directory is None:
            return False
        meta_path = os.path.join(directory, _PENDING_META_NAME)
        if not os.path.exists(meta_path):
            return False
        try:
            with open(meta_path, "r", encoding="utf-8") as handle:
                meta = json.load(handle)
        except OSError:
            return False
        except (ValueError, UnicodeDecodeError):
            stem = "corrupt-" + str(os.getpid())
            try:
                os.replace(meta_path, os.path.join(directory, "quarantine-" + stem + ".json"))
            except OSError:
                pass
            return False
        # The manifest names its own body, so a body is only ever read through
        # the manifest that describes it. The fixed legacy name is still
        # accepted: a result held by the previous executor revision must not be
        # lost across this upgrade.
        name = meta.get("body_name") if isinstance(meta, dict) else None
        if not isinstance(name, str) or not name or os.path.dirname(name):
            name = _PENDING_BODY_NAME
        body_path = os.path.join(directory, name)
        try:
            with open(body_path, "rb") as handle:
                body = handle.read()
        except OSError:
            return False
        self._pending_body = name
        try:
            if not isinstance(meta, dict):
                raise ValueError("pending meta is not an object")
            body_hash = hashlib.sha256(body).hexdigest()
            if meta.get("content_sha256") != body_hash or meta.get("content_bytes") != len(body):
                raise ValueError("pending body does not match its manifest")
            dispatch = OracleMeshDispatch(
                dispatch_id=_require_text(meta.get("dispatch_id"), "dispatch_id"),
                nonce=_require_text(meta.get("nonce"), "nonce"),
                node_ref=_require_text(meta.get("node_ref"), "node_ref"),
                file_path=_require_text(meta.get("file_path"), "file_path"),
                command_id=_require_text(meta.get("command_id"), "command_id"),
                run_id=_require_text(meta.get("run_id"), "run_id"),
                kind=meta.get("kind") or "read",
                command_text=meta.get("command_text"),
                max_bytes=meta.get("max_bytes"),
                background=meta.get("background", False),
                shell_detached=meta.get("shell_detached"),
                owner_ref=meta.get("owner_ref"),
            )
            if dispatch.kind not in ("read", "command", "desktop"):
                raise ValueError("pending kind is unknown")
            if dispatch.max_bytes is not None and (
                dispatch.kind != "read"
                or isinstance(dispatch.max_bytes, bool)
                or not isinstance(dispatch.max_bytes, int)
                or dispatch.max_bytes < 1
            ):
                raise ValueError("pending read limit is unbounded")
            if dispatch.kind in ("command", "desktop") and (
                not isinstance(dispatch.command_text, str) or not dispatch.command_text.strip()
            ):
                raise ValueError("pending command has no command")
            termination = meta.get("termination")
            if termination not in (
                "exited", "cancelled", "timed_out", "no_reply", "no_exit_code",
                "not_executed", "output_too_large", "bad_reply",
                "captured", "acted", "desktop_unavailable",
            ):
                raise ValueError("pending termination is unknown")
            exit_code = meta.get("exit_code")
            if exit_code is not None and (
                isinstance(exit_code, bool) or not isinstance(exit_code, int)
            ):
                raise ValueError("pending exit code is not an integer")
            read_bound = _effective_read_bound(dispatch)
            if (dispatch.kind == "read" and read_bound is not None
                    and len(body) > read_bound):
                raise ValueError("pending read body exceeds the requested amount")
            note = meta.get("note", "")
            if not isinstance(note, str):
                raise ValueError("pending note is not text")
            image_flag = meta.get("content_is_image")
            if image_flag is not None and not isinstance(image_flag, bool):
                raise ValueError("pending image flag is not a boolean")
            outcome = OracleMeshExecutionOutcome(
                termination=termination, exit_code=exit_code, body=body,
                note=note, helper_receipt=parse_user_helper_receipt(meta.get("helper_receipt")),
                content_is_image=image_flag,
            )
        except (ValueError, OracleMeshChannelRefused, ContractError):
            stem = "corrupt-" + str(os.getpid())
            # Both halves move together, so a restart cannot re-quarantine the
            # same unreadable pair over and over. A missing half is not an
            # error: only the manifest is a commit marker.
            for source, suffix in ((meta_path, ".json"), (body_path, ".body")):
                try:
                    os.replace(source, os.path.join(directory, "quarantine-" + stem + suffix))
                except OSError:
                    pass
            self._pending = None
            self._pending_body = None
            return False
        self._pending = (dispatch, outcome)
        self._rejections = 0
        self._transients = 0
        return True
