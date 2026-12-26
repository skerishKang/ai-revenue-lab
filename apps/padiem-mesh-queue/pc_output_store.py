"""Durable PC output RPCs served by the existing authenticated COM2 queue door.

Upload parts stay below that door's existing request limit. Neither the model
nor a handle supplies authority: every operation is scoped to the verified
Chat user, subject, run and selected device.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time

from padiem_ai_core.output_store import (
    OutputStore, PC_OUTPUT_PART_BYTES, configured_retention_seconds, exclusive_file_lock,
    write_output_note, write_output_state,
)

PC_OUTPUT_METHODS = frozenset({
    "begin_pc_output", "append_pc_output", "append_pc_output_parts", "finish_pc_output",
    "read_pc_output", "search_pc_output",
})
_CHUNK_BYTES = PC_OUTPUT_PART_BYTES
_ID = re.compile(r"[0-9a-f]{64}\Z")


def _decoded_part(data):
    if len(data) > 4 * ((_CHUNK_BYTES + 2) // 3):
        raise ValueError("upload part exceeds transport budget")
    raw = base64.b64decode(data, validate=True)
    if len(raw) > _CHUNK_BYTES:
        raise ValueError("upload part exceeds transport budget")
    return raw


#: In a run's index folder: the run's conversation was deleted for good.
_FORGOTTEN = "forgotten"


class PcOutputStore:
    def __init__(self, directory, *, history_store=None):
        self.directory = Path(directory)
        self.store = OutputStore(
            self.directory / "outputs", retention_seconds=configured_retention_seconds(),
            auto_cleanup=False)
        self.history = history_store
        self.index_directory = self.directory / "account-index"
        self.deleted_directory = self.directory / "deleted-accounts"
        self.lock_directory = self.directory / ".account-locks"
        self._last_cleanup = 0.0
        self._cleanup_task: asyncio.Task | None = None
        self._receipt_tasks = set()

    @staticmethod
    def _account_hash(user_id):
        if not isinstance(user_id, str) or not user_id or len(user_id) > 1024:
            raise ValueError("output account required")
        return hashlib.sha256(user_id.encode("utf-8")).hexdigest()

    @staticmethod
    def _owner(user_id, subject_id, run_id, device_id):
        values = [user_id, subject_id, run_id, device_id]
        if any(not isinstance(v, str) or not v or len(v) > 1024 for v in values):
            raise ValueError("output owner required")
        return json.dumps(values, ensure_ascii=True, separators=(",", ":"))

    def _account_guard(self, user_id):
        return exclusive_file_lock(self.lock_directory / (self._account_hash(user_id) + ".lock"))

    def _assert_account_active(self, user_id):
        account_hash = self._account_hash(user_id)
        if (self.deleted_directory / (account_hash + ".marker")).exists():
            raise ValueError("account output data has been deleted")
        return account_hash

    def _index_owner(self, user_id, owner):
        account_hash = self._assert_account_active(user_id)
        scope_hash = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        account_index = self.index_directory / account_hash
        run = self._run_index(account_hash, json.loads(owner)[2])
        if (run / _FORGOTTEN).exists():
            raise ValueError("this run's output has been deleted")
        run.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The scope is a hash of four ids: this second marker is how a run finds its scopes.
        for marker in (account_index / (scope_hash + ".scope"), run / scope_hash):
            if not marker.exists():
                marker.touch(mode=0o600, exist_ok=False)
        return scope_hash

    def _run_index(self, account_hash, run_id):
        return self.index_directory / account_hash / "runs" / hashlib.sha256(
            run_id.encode("utf-8")).hexdigest()

    def forget_runs(self, user_id, run_ids):
        """Remove the uploads and outputs of these runs; a late upload is refused after it.

        An output stored before runs were indexed is not found here. It leaves with the
        store's own retention, as it always has.
        """
        account_hash = self._account_hash(user_id)
        with self._account_guard(user_id):
            for run_id in run_ids:
                run = self._run_index(account_hash, run_id)
                run.mkdir(parents=True, exist_ok=True, mode=0o700)
                (run / _FORGOTTEN).touch(mode=0o600, exist_ok=True)
                for marker in list(run.iterdir()):
                    if not _ID.fullmatch(marker.name):
                        continue
                    uploads = self.directory / "uploads" / marker.name
                    if uploads.exists():
                        shutil.rmtree(uploads)
                    self.store.delete_owner_hash(marker.name)
                    (self.index_directory / account_hash / (marker.name + ".scope")).unlink(missing_ok=True)
                    marker.unlink()

    def _directory(self, owner, *, user_id, cleanup=True):
        scope_hash = self._index_owner(user_id, owner)
        root = self.directory / "uploads"
        if cleanup:
            self._cleanup_uploads(root, time.time() - self.store.retention_seconds)
        directory = root / scope_hash
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        return directory

    def _schedule_cleanup(self):
        now = time.time()
        if now - self._last_cleanup < 60:
            return
        if self._cleanup_task is not None and not self._cleanup_task.done():
            return
        self._last_cleanup = now
        task = asyncio.create_task(asyncio.to_thread(self._cleanup_expired))
        self._cleanup_task = task
        task.add_done_callback(self._cleanup_finished)

    @staticmethod
    def _cleanup_finished(task):
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            print("pc_output_cleanup outcome=error exception=%s" % (
                type(exception).__name__,), flush=True)

    @staticmethod
    def _remove_old(path, cutoff):
        try:
            if path.stat().st_mtime <= cutoff:
                path.unlink(missing_ok=True)
                return path.suffix == ".part"
        except FileNotFoundError:
            pass
        return False

    def _cleanup_uploads(self, root, cutoff):
        for pattern in ("*/*.part", "*/*.done", "*/*.ref", "*/*.tmp"):
            for path in root.glob(pattern):
                try:
                    if self._remove_old(path, cutoff):
                        path.with_suffix(".json").unlink(missing_ok=True)
                except FileNotFoundError:
                    pass

    def _cleanup_expired(self):
        self._cleanup_uploads(self.directory / "uploads",
                              time.time() - self.store.retention_seconds)
        self.store.cleanup()

    def _log_begin(self, timings):
        print("pc_output_begin index_ms=%d completed_ms=%d disk_ms=%d total_ms=%d" % (
            round(timings.get("index_ms", 0.0)), round(timings.get("completed_ms", 0.0)),
            round(timings.get("disk_ms", 0.0)), round(timings.get("total_ms", 0.0))),
            flush=True)

    def _account_io(self, user_id, operation, *args, **kwargs):
        with self._account_guard(user_id):
            self._assert_account_active(user_id)
            return operation(*args, **kwargs)

    @staticmethod
    def _saved_note(path):
        """A note written without waiting for the disk: losing power can leave it unreadable."""
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            value = None
        if not isinstance(value, dict):
            print("pc_output_note outcome=unreadable kind=%s" % path.suffix[1:], flush=True)
            path.unlink(missing_ok=True)
            return None
        return value

    def _completed_ref(self, receipt, owner):
        ref = self._saved_note(receipt)
        if ref is None:
            return None
        try:
            self.store.read_bytes(ref["handle"], owner=owner, offset=0, length=0)
        except FileNotFoundError:
            receipt.unlink(missing_ok=True)
            return None
        return ref

    def _committed_offset(self, path, meta, owner):
        # Pre-upgrade uploads only recorded progress in the part file.
        if "offset" not in meta:
            offset = path.stat().st_size
        else:
            offset = meta["offset"]
        if type(offset) is not int or not 0 <= offset <= meta["size"]:
            raise ValueError("invalid upload checkpoint")
        try:
            actual = path.stat().st_size
        except FileNotFoundError:
            # Finish may have moved the verified file just before restarting.
            if offset != meta["size"]:
                raise
            self.store.read_bytes(path.stem, owner=owner, offset=0, length=0)
            return offset
        if actual < offset:
            raise ValueError("upload checkpoint exceeds stored bytes")
        return offset

    async def begin_pc_output(self, *, user_id, subject_id, run_id, device_id,
                              source, size, sha256, dispatch_id=""):
        owner = self._owner(user_id, subject_id, run_id, device_id)
        self._schedule_cleanup()
        if (not isinstance(source, str) or not source or len(source) > 1024
                or type(size) is not int or size < 0
                or not isinstance(sha256, str) or not _ID.fullmatch(sha256)):
            raise ValueError("invalid output metadata")
        if dispatch_id:
            if self.history is None:
                raise ValueError("dispatch authority unavailable")
            row = await self.history.get_pc_output_dispatch_for_owner(
                user_id=user_id, dispatch_id=dispatch_id)
            if (not row or row.get("run_id") != run_id or row.get("state") not in {"done", "failed"}
                    or row.get("device_id") != device_id
                    or row.get("result_sha256") != sha256
                    or (row.get("result_bytes") is not None and row["result_bytes"] != size)):
                raise ValueError("output dispatch unavailable")
        return await asyncio.to_thread(
            self._account_io, user_id, self._begin, user_id, owner, source, size, sha256, dispatch_id)

    def _begin(self, user_id, owner, source, size, sha256, dispatch_id):
        timings: dict[str, float] = {}
        started = time.perf_counter()
        directory = self._directory(owner, user_id=user_id, cleanup=False)
        timings["index_ms"] = (time.perf_counter() - started) * 1000.0
        check_started = time.perf_counter()
        upload_id = hashlib.sha256(
            json.dumps([source, dispatch_id, sha256], separators=(",", ":")).encode()
        ).hexdigest()
        ref = self._completed_ref(directory / (upload_id + ".ref"), owner)
        if ref is None:
            ref = self._completed_ref(directory / (upload_id + ".done"), owner)
        timings["completed_ms"] = (time.perf_counter() - check_started) * 1000.0
        if ref is not None:
            if ref["size"] != size:
                raise ValueError("upload size mismatch")
            timings["total_ms"] = (time.perf_counter() - started) * 1000.0
            self._log_begin(timings)
            return {"output_ref": ref}

        path = directory / (upload_id + ".part")
        checkpoint = path.with_suffix(".json")
        expected = {"source": source, "size": size, "sha256": sha256, "cache_key": upload_id}
        disk_started = time.perf_counter()
        # A checkpoint that says bytes are committed was made durable, or its body is published.
        # The one that can be unreadable is the first, which says that nothing is committed yet.
        published = None if path.exists() else self.store.published_size(upload_id, owner=owner)
        meta = self._saved_note(checkpoint)
        if published is not None and (meta is None or meta.get("offset") != meta.get("size")):
            # The body was published and power went before what says so: finish verifies it again.
            if published != size:
                raise ValueError("upload size mismatch")
            write_output_note(checkpoint, {**expected, "offset": size})
            offset = size
        elif meta is not None:
            if any(meta.get(key) != value for key, value in expected.items()):
                raise ValueError("upload metadata mismatch")
            if meta.get("offset") == 0 and published is None:
                # Neither name waited for the disk: this one can be the only one left.
                path.touch(mode=0o600, exist_ok=True)
            offset = self._committed_offset(path, meta, owner)
            if path.exists():
                path.touch()
        else:
            # A crash before the first checkpoint leaves zero committed bytes.
            path.touch(mode=0o600, exist_ok=True)
            write_output_note(checkpoint, {**expected, "offset": 0})
            offset = 0
        timings["disk_ms"] = (time.perf_counter() - disk_started) * 1000.0
        timings["total_ms"] = (time.perf_counter() - started) * 1000.0
        self._log_begin(timings)
        return {"upload_id": upload_id, "offset": offset}

    async def append_pc_output(self, *, user_id, subject_id, run_id, device_id,
                               upload_id, offset, data):
        owner = self._owner(user_id, subject_id, run_id, device_id)
        self._schedule_cleanup()
        if (not isinstance(upload_id, str) or not _ID.fullmatch(upload_id)
                or type(offset) is not int or offset < 0 or not isinstance(data, str)):
            raise ValueError("invalid upload part")
        raw = _decoded_part(data)
        return await asyncio.to_thread(
            self._account_io, user_id, self._append, user_id, owner, upload_id, offset, raw)

    async def append_pc_output_parts(self, *, user_id, subject_id, run_id, device_id,
                                     upload_id, offset, data):
        """Ops issue 102: consecutive parts in one call, made durable as one write.

        A part's cost was its durable write: the part file, then the checkpoint file and
        its folder, three syncs that took 0.3 s a call on the queue host's disk, so 8.6 MB took
        about 70 s. The parts here are joined and go through the same append: the
        checkpoint still moves only after their bytes are on disk, once for the call.
        No count of parts is set here: each part keeps the single part's size rule, and
        the door's request size is what bounds a call.
        """
        owner = self._owner(user_id, subject_id, run_id, device_id)
        self._schedule_cleanup()
        if (not isinstance(upload_id, str) or not _ID.fullmatch(upload_id)
                or type(offset) is not int or offset < 0 or not isinstance(data, list)
                or not all(isinstance(part, str) for part in data)):
            raise ValueError("invalid upload parts")
        raw = b"".join(_decoded_part(part) for part in data)
        return await asyncio.to_thread(
            self._account_io, user_id, self._append, user_id, owner, upload_id, offset, raw)

    def _append(self, user_id, owner, upload_id, offset, raw):
        directory = self._directory(owner, user_id=user_id, cleanup=False)
        end = offset + len(raw)
        ref = self._completed_ref(directory / (upload_id + ".done"), owner)
        if ref is not None:
            if end > ref["size"] or self.store.read_bytes(
                ref["handle"], owner=owner, offset=offset, length=len(raw),
            ) != raw:
                raise ValueError("upload part mismatch")
            return {"offset": end}

        path = directory / (upload_id + ".part")
        checkpoint = path.with_suffix(".json")
        meta = json.loads(checkpoint.read_text(encoding="utf-8"))
        current = self._committed_offset(path, meta, owner)
        if offset > current or offset < current < end:
            raise ValueError("upload offset mismatch")
        if end > meta["size"]:
            raise ValueError("upload size mismatch")
        if not path.exists():
            stored = self.store.read_bytes(upload_id, owner=owner, offset=offset, length=len(raw))
            if stored != raw:
                raise ValueError("upload part mismatch")
            return {"offset": end}
        with path.open("r+b") as stream:
            stream.seek(offset)
            if offset < current:
                if stream.read(len(raw)) != raw:
                    raise ValueError("upload part mismatch")
                return {"offset": end}
            if stream.write(raw) != len(raw):
                raise OSError("incomplete upload write")
            # Discard only a tail that never received a durable checkpoint.
            stream.truncate(end)
            stream.flush()
            os.fsync(stream.fileno())
        if offset == 0 and end == meta["size"] and hashlib.sha256(raw).hexdigest() == meta["sha256"]:
            # The whole result came in this one call. Publishing its body here is what makes it
            # durable, so no progress has to be made durable first and finish has nothing left to sync.
            self._publish(path, upload_id, owner, meta, event="pc_output_publish")
            write_output_note(checkpoint, {**meta, "offset": end, "published": True})
            return {"offset": end}
        write_output_state(checkpoint, {**meta, "offset": end})
        return {"offset": end}

    def _publish(self, path, upload_id, owner, meta, *, event="pc_output_finish"):
        """Verify the staged body and make it durable at its handle, with the times logged."""
        timings = {}
        started = time.perf_counter()
        try:
            ref = self.store.commit_staged(
                path, handle=upload_id, owner=owner, source=meta["source"],
                size=meta["size"], sha256=meta["sha256"], defer_metadata=True, timings=timings,
                already_durable=meta.get("published") is True)
        except Exception as exc:
            timings["commit_staged_ms"] = (time.perf_counter() - started) * 1000.0
            self._log_finish("error", timings, exception=type(exc).__name__, event=event)
            raise
        timings["commit_staged_ms"] = (time.perf_counter() - started) * 1000.0
        self._log_finish("ok", timings, event=event)
        return ref

    async def finish_pc_output(self, *, user_id, subject_id, run_id, device_id, upload_id):
        owner = self._owner(user_id, subject_id, run_id, device_id)
        self._schedule_cleanup()
        if not isinstance(upload_id, str) or not _ID.fullmatch(upload_id):
            raise ValueError("invalid upload reference")
        ref, directory, meta = await asyncio.to_thread(
            self._account_io, user_id, self._finish, user_id, owner, upload_id)
        if directory is not None:
            self._schedule_finish_receipts(user_id, owner, directory, meta, ref)
        return ref

    def _finish(self, user_id, owner, upload_id):
        directory = self._directory(owner, user_id=user_id, cleanup=False)
        receipt = directory / (upload_id + ".done")
        ref = self._completed_ref(receipt, owner)
        if ref is not None:
            return ref, None, None
        path = directory / (upload_id + ".part")
        checkpoint = path.with_suffix(".json")
        meta = json.loads(checkpoint.read_text(encoding="utf-8"))
        if self._committed_offset(path, meta, owner) != meta["size"]:
            raise ValueError("upload integrity mismatch")
        # Verification, atomic publication and its directory sync stay before
        # the answer. Only recoverable metadata and receipt work moves behind it.
        return self._publish(path, upload_id, owner, meta), directory, meta

    @staticmethod
    def _log_finish(outcome, timings, *, exception="none", event="pc_output_finish"):
        """Only durations and safe fixed names: never output, paths or arguments."""
        print("%s outcome=%s verification_ms=%d commit_staged_ms=%d "
              "fsync_ms=%d receipt_ms=0 deferred=1 exception=%s" % (
                  event, outcome, round(timings.get("verification_ms", 0.0)),
                  round(timings.get("commit_staged_ms", 0.0)),
                  round(timings.get("fsync_ms", 0.0)), exception), flush=True)

    def _schedule_finish_receipts(self, user_id, owner, directory, meta, ref):
        """Keep deferred receipt work alive without delaying the usable result."""
        task = asyncio.create_task(asyncio.to_thread(
            self._account_io, user_id, self._write_finish_receipts, owner, directory, meta, ref))
        self._receipt_tasks.add(task)
        task.add_done_callback(self._receipt_tasks.discard)

    def _write_finish_receipts(self, owner, directory, meta, ref):
        started = time.perf_counter()
        try:
            self.store.write_metadata(ref["handle"], owner=owner, source=meta["source"])
            # The account's next read or upload waits for this work, and the durable body is enough to
            # make all of it again, so none of it waits for the disk.
            write_output_note(directory / (meta["cache_key"] + ".ref"), ref)
            write_output_note(directory / (ref["handle"] + ".done"), ref)
            directory.joinpath(ref["handle"] + ".part").unlink(missing_ok=True)
            directory.joinpath(ref["handle"] + ".json").unlink(missing_ok=True)
        except Exception as exc:
            print("pc_output_finish_receipt outcome=error receipt_ms=%d exception=%s" % (
                round((time.perf_counter() - started) * 1000.0),
                type(exc).__name__), flush=True)
            return
        print("pc_output_finish_receipt outcome=ok receipt_ms=%d exception=none" % (
            round((time.perf_counter() - started) * 1000.0)), flush=True)

    async def read_pc_output(self, *, user_id, subject_id, run_id, device_id,
                             handle, offset, length):
        owner = self._owner(user_id, subject_id, run_id, device_id)
        self._schedule_cleanup()
        if type(length) is not int or length < 0:
            raise ValueError("invalid output read length")
        # The transfer window bounds this page. The cursor covers larger reads.
        page = await asyncio.to_thread(
            self._account_io, user_id, self.store.read_page, handle,
            owner=owner, offset=offset, length=min(length, _CHUNK_BYTES),
        )
        return {"handle": handle, "length": length, **page}

    async def search_pc_output(self, *, user_id, subject_id, run_id, device_id,
                               handle, query):
        owner = self._owner(user_id, subject_id, run_id, device_id)
        self._schedule_cleanup()
        hits = await asyncio.to_thread(
            self._account_io, user_id, self.store.search, handle, owner=owner, pattern=query, max_hits=20)
        # Offsets still refer to the full immutable output.
        for hit in hits:
            hit["line"] = hit["line"][:4096]  # tier-limit-keep: 3 one search hit's display line; the full line is read from the offset
        return {"handle": handle, "hits": hits}

    def delete_account(self, user_id):
        """Tombstone one owner and remove every indexed upload/output scope."""
        account_hash = self._account_hash(user_id)
        with self._account_guard(user_id):
            self.deleted_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            tombstone = self.deleted_directory / (account_hash + ".marker")
            if not tombstone.exists():
                tombstone.touch(mode=0o600, exist_ok=False)

            account_index = self.index_directory / account_hash
            scopes = []
            if account_index.exists():
                for marker in account_index.glob("*.scope"):
                    scope_hash = marker.stem
                    if not _ID.fullmatch(scope_hash):
                        raise RuntimeError("output owner index is invalid")
                    scopes.append(scope_hash)
                for scope_hash in scopes:
                    uploads = self.directory / "uploads" / scope_hash
                    if uploads.is_symlink():
                        uploads.unlink()
                    elif uploads.exists():
                        shutil.rmtree(uploads)
                    self.store.delete_owner_hash(scope_hash)
                shutil.rmtree(account_index)
            return len(scopes)
