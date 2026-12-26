"""The inbox one PC job reports into, beside the dispatch rows it belongs to (#9124).

The Chat host verifies a report's signature and forwards it here; this store decides
what the report means. One row per job holds the next sequence it expects, how many
bytes of each output stream it holds, and the end once it has arrived whole. The bytes
themselves are two plain files per job, written in arrival order, so the executor can
read any range of them without a console exchange.

Rules a helper can rely on:
- only the next sequence is taken; an earlier one is answered as already received, a
  later one is refused with the sequence to resume from;
- the end is taken only when both streams match the lengths and digests it names, so
  an inbox never shows a result that is not whole;
- `released` is said only once Chat has recorded this job's result (or the job no
  longer exists). A job that merely timed out or was stopped is not released, because
  its result can still be recorded late. A helper whose own end is "cancelled" has no
  other result to come: it is released once the stop of its attempt is recorded;
- several reports in one request (one trip, pc_helper_one_trip) go by the same rules and are taken all together
  or not at all: nothing of them is on the disk or in the row before all of them have been found good;
- a helper keeps every piece until it is released, so when a file here turns out shorter
  than its row, or no longer the output the end named, the helper is asked for all of it again;
- a file of the member that a read brought here is off the disk as soon as its result is recorded or
  nobody waits for it any more (pc_helper_source_files);
- a job's reported output has a disk guard. Past it the piece is refused and the job
  is read over the console, as every job is today. Nothing is cut.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import time

from app.history_text import _iso
from app.oracle_mesh_helper_report import (
    BODY_BYTES, FINAL_STATUSES, OUTPUT_KINDS, PIECE_BYTES, REPORT_KINDS, read_report, read_reports,
)

from padiem_ai_core.output_store import configured_retention_seconds
from padiem_ai_core.pc_detached_page import PART_PREFIX, valid_page_request
from pc_helper_sessions import only_asks_sql
from pc_helper_source_files import COLUMNS, brings_a_file, nobody_waits

from pc_helper_one_trip import stop_state

HELPER_REPORT_METHODS = frozenset({"accept_helper_report", "read_helper_shell_page"})
JOB_BYTES = 64 * 1024 * 1024  # tier-limit-keep: 4 disk guard on one job's reported output; past it the console carries the job as before
_QUIET_SECONDS = 24 * 3600  # tier-limit-keep: 4 an inbox nobody wrote to for a day is taken off the disk
_BLOCK = 1 << 20
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FILE = re.compile(r"(dsp_[0-9a-f]{32})\.(?:stdout|stderr)")
#: "Chat has recorded the current claim's result": the receipt the result route closes last.
#: A late result retained for an older attempt does not release the current attempt's inbox.
_RECORDED = (
    "EXISTS (SELECT 1 FROM oracle_mesh_result_attempts AS attempt "
    "WHERE attempt.dispatch_id=%s AND attempt.receipt_kind='result' "
    "AND attempt.finished_at IS NOT NULL "
    "AND attempt.nonce_sha256=(SELECT current_dispatch.nonce_sha256 "
    "FROM oracle_mesh_dispatch AS current_dispatch "
    "WHERE current_dispatch.dispatch_id=attempt.dispatch_id))"
)
#: The same receipt for a stop: what the result route closes for a job that ended as cancelled.
_STOP_RECORDED = _RECORDED.replace("'result'", "'cancel_ack'")
#: #105: a console-mode job reports here only while its claim is a PC helper's own attempt (a
#: browser step the helper took); every other console-mode job is read over the console.
_HELPER_ATTEMPT = (
    "EXISTS (SELECT 1 FROM queue_helper_jobs AS helper "
    "WHERE helper.dispatch_id=oracle_mesh_dispatch.dispatch_id "
    "AND helper.nonce_sha256=oracle_mesh_dispatch.nonce_sha256)"
)
#: A job on the helper's own way: waiting for its helper, or held by the helper's attempt.
_DIRECT_JOB = (
    "EXISTS (SELECT 1 FROM queue_helper_jobs AS helper WHERE helper.dispatch_id=d.dispatch_id "
    "AND (helper.state='assigned' OR helper.nonce_sha256=d.nonce_sha256))"
)
#: A screen step that only looks: its answer is a picture of the member's screen.
LOOK = "desktop:capture"
#: A final nobody has stored yet, of the helper attempt that holds (or last held) the job, when the job
#: did something. What only asked is simply asked again and leaves after a day: a file or a read-only
#: command (pc_helper_source_files), a session's read or status, and a look at the screen.
_UNSTORED = (
    "inbox.final_json IS NOT NULL AND inbox.refused IS NULL "
    "AND EXISTS (SELECT 1 FROM queue_helper_jobs AS h JOIN oracle_mesh_dispatch AS d "
    "ON d.dispatch_id=h.dispatch_id AND d.nonce_sha256=h.nonce_sha256 WHERE h.dispatch_id=inbox.dispatch_id "
    "AND COALESCE(d.read_only, CASE WHEN d.kind='read' THEN 1 ELSE 0 END)=0 "
    "AND NOT (d.kind='desktop' AND COALESCE(d.command_text,'')='" + LOOK + "') AND NOT " + only_asks_sql("d") + ") "
    "AND NOT " + _RECORDED % "inbox.dispatch_id" + " AND NOT ("
    "json_extract(inbox.final_json,'$.status')='cancelled' AND " + _STOP_RECORDED % "inbox.dispatch_id" + ")"
)
#: ``last_kind`` of a job whose result the Chat host stores itself, until that host has said that what
#: follows a stored result (the run's end, an attachment's answer) is done too.
STORED = "stored"
_COLUMNS = ("next_seq", "stdout_bytes", "stderr_bytes", "last_kind", "last_sha256",
            "final_json", "refused", "attempt", "first_at", "last_at")


def _piece(dispatch_id, seq, body_sha256, kind, data, final, attempt=None) -> bytes:
    """The bytes one report adds, after the shape the door promised is checked again."""
    if (not isinstance(dispatch_id, str) or not _DISPATCH.fullmatch(dispatch_id)
            or type(seq) is not int or seq < 1
            or not isinstance(body_sha256, str) or not _DIGEST.fullmatch(body_sha256)
            or kind not in REPORT_KINDS
            or (attempt is not None and (type(attempt) is not int or attempt < 1))):
        raise ValueError("invalid helper report")
    if kind in OUTPUT_KINDS:
        if final is not None or not isinstance(data, str):
            raise ValueError("invalid helper report")
        piece = base64.b64decode(data, validate=True)
        if not piece or len(piece) > PIECE_BYTES:
            raise ValueError("invalid helper report")
        return piece
    if data is not None or (final is not None) != (kind == "final"):
        raise ValueError("invalid helper report")
    if kind == "final" and (
            not isinstance(final, dict) or final.get("status") not in FINAL_STATUSES or any(
                type(final.get(stream + "_bytes")) is not int or final[stream + "_bytes"] < 0
                or not isinstance(final.get(stream + "_sha256"), str)
                or not _DIGEST.fullmatch(final[stream + "_sha256"]) for stream in OUTPUT_KINDS)):
        raise ValueError("invalid helper report")
    return b""


class PcHelperReportStore:
    def __init__(self, directory, *, db, enabled=False, job_bytes=None, now=None, device_keys=None):
        if job_bytes is not None and (type(job_bytes) is not int or job_bytes < 1):
            raise ValueError("the helper report job guard must be a positive byte count")
        self.directory = Path(directory)
        self.db = db
        self.enabled = enabled is True
        self.device_keys = device_keys
        self.job_bytes = JOB_BYTES if job_bytes is None else job_bytes
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._turns = {}
        self._next_prune = 0.0
        #: #9124 step six: set only while the helper commands switch is on.
        self.helper_commands = None
        #: Several reports in one request are taken. Set only while the one-trip switch is on.
        self.bundles = False

    def _path(self, dispatch_id, stream):
        return self.directory / ("%s.%s" % (dispatch_id, stream))

    @contextlib.asynccontextmanager
    async def _turn(self, dispatch_id):
        """One writer per job, so a file and its row never disagree."""
        entry = self._turns.setdefault(dispatch_id, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if not entry[1]:
                self._turns.pop(dispatch_id, None)

    def _put(self, path, offset, piece):
        # Written at the row's own offset: bytes left by an attempt that never reached
        # its row are overwritten, so sending a sequence again cannot double them.
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(path, "ab"):
            pass
        with open(path, "r+b") as stream:
            if os.fstat(stream.fileno()).st_size < offset:
                raise OSError("helper report output is shorter than its row")
            stream.truncate(offset)
            stream.seek(offset)
            stream.write(piece)

    def _read(self, path, offset, count):
        try:
            with open(path, "rb") as stream:
                stream.seek(offset)
                data = stream.read(count)
        except FileNotFoundError:
            data = b""
        return data if len(data) == count else None

    def _digest(self, path, size, more=b""):
        """Of the first ``size`` bytes of a file here, with ``more`` after them."""
        digest, offset = hashlib.sha256(), 0
        while offset < size:
            block = self._read(path, offset, _BLOCK if size - offset > _BLOCK else size - offset)
            if block is None:
                return None
            digest.update(block)
            offset += len(block)
        digest.update(more)
        return digest.hexdigest()

    def _whole(self, dispatch_id, sizes, final, added=None):
        """Whether both files, with what is about to be ``added`` to them, are the output this end names."""
        more = added or dict.fromkeys(OUTPUT_KINDS, b"")
        return all(
            final[stream + "_bytes"] == sizes[stream] + len(more[stream])
            and self._digest(self._path(dispatch_id, stream), sizes[stream], more[stream]) == final[stream + "_sha256"]
            for stream in OUTPUT_KINDS)

    def _lost(self, dispatch_id, row, again) -> bool:
        """Whether a file is shorter than its row says or, for an end sent again, not what it named."""
        for stream in OUTPUT_KINDS:
            path, size = self._path(dispatch_id, stream), row[stream + "_bytes"]
            if size and (not path.is_file() or path.stat().st_size < size):
                return True
        return again and not self._whole(
            dispatch_id, {stream: row[stream + "_bytes"] for stream in OUTPUT_KINDS}, json.loads(row["final_json"]))

    def _unlink(self, dispatch_id):
        for stream in OUTPUT_KINDS:
            self._path(dispatch_id, stream).unlink(missing_ok=True)

    def _held(self, before=None):
        """The jobs with a file here; with `before`, only files untouched since then."""
        held = set()
        if self.directory.is_dir():
            for path in self.directory.iterdir():
                named = _FILE.fullmatch(path.name)
                try:
                    if named and (before is None or path.stat().st_mtime <= before):
                        held.add(named.group(1))
                except FileNotFoundError:
                    continue
        return held

    async def _row(self, dispatch_id):
        return await self.db.prepare(
            "SELECT %s FROM queue_helper_report_inbox WHERE dispatch_id=?" % ", ".join(_COLUMNS)
        ).bind(dispatch_id).first()

    async def _forget(self, dispatch_id):
        await self.db.prepare(
            "DELETE FROM queue_helper_report_inbox WHERE dispatch_id=?").bind(dispatch_id).run()
        await asyncio.to_thread(self._unlink, dispatch_id)

    async def _save(self, dispatch_id, row, **changed):
        moment = _iso(self._now())
        values = {"next_seq": 1, "last_kind": "", "last_sha256": "", "final_json": None,
                  "refused": None, "first_at": moment,
                  **{stream + "_bytes": 0 for stream in OUTPUT_KINDS},
                  **(row or {}), **changed, "last_at": moment}
        await self.db.prepare(
            "INSERT OR REPLACE INTO queue_helper_report_inbox (dispatch_id, %s) VALUES (?%s)"
            % (", ".join(_COLUMNS), ",?" * len(_COLUMNS))
        ).bind(dispatch_id, *(values[column] for column in _COLUMNS)).run()

    async def accept_helper_report(self, *, dispatch_id, seq, body_sha256=None, kind=None,
                                   data=None, final=None, encoded_body=None, device_proof=None,
                                   attempt=None):
        """Take one verified report; the answer is what the helper needs to send next."""
        if self.device_keys is not None or device_proof is not None or encoded_body is not None:
            return await self._accept_device_report(dispatch_id, seq, encoded_body, device_proof)
        piece = _piece(dispatch_id, seq, body_sha256, kind, data, final, attempt)
        if not self.enabled:
            return {"outcome": "unknown"}
        await self.prune()
        async with self._turn(dispatch_id):
            return await self._accept(dispatch_id, seq, body_sha256, kind, piece, final, attempt)

    def _reports(self, raw, digest):
        """The reports of one request, each with its own body's digest: one, or a bundle of them."""
        bundle = read_reports(raw) if self.bundles else None
        if bundle is not None:
            return bundle
        report = read_report(raw)
        return None if report is None else [(digest, report)]

    async def _accept_device_report(self, dispatch_id, seq, encoded_body, device_proof):
        if (
            not self.enabled or self.device_keys is None or device_proof is None
            or not isinstance(dispatch_id, str) or not _DISPATCH.fullmatch(dispatch_id)
            or type(seq) is not int or seq < 1
            or not isinstance(encoded_body, str)
            or len(encoded_body) > ((BODY_BYTES + 2) // 3) * 4  # tier-limit-keep: 6 bounded report envelope
        ):
            return {"outcome": "unknown"}
        try:
            raw = base64.b64decode(encoded_body, validate=True)
        except ValueError:
            return {"outcome": "unknown"}
        if len(raw) > BODY_BYTES:
            return {"outcome": "unknown"}
        digest = hashlib.sha256(raw).hexdigest()
        async with self._turn(dispatch_id):
            auth = await self.device_keys.authorize_report(
                dispatch_id=dispatch_id, seq=seq, body_sha256=digest, device_proof=device_proof,
            )
            if auth["outcome"] != "verified":
                return auth
            told = self._reports(raw, digest)
            if told is None:
                return {"outcome": "invalid"}
            kind, attempt = told[-1][1]["kind"], told[-1][1].get("attempt")
            reports = [(sha256, report["kind"], _piece(
                dispatch_id, seq + place, sha256, report["kind"], report.get("data"), report.get("final"), attempt),
                report.get("final")) for place, (sha256, report) in enumerate(told)]
            answer = await self._accept_all(dispatch_id, seq, reports, attempt)
            if self.helper_commands is not None and answer.get("outcome") in ("accepted", "duplicate"):
                # #9124 step six: a helper that is still reporting still holds its claim.
                try:
                    await self.helper_commands.renew(dispatch_id)
                    if kind == "final":
                        # What the caller names to read this result (read_helper_result).
                        answer = {**answer, "result_of": await self.helper_commands.result_of(dispatch_id)}
                    elif told[0][0] != digest:
                        # A bundle that is not the end: was the job stopped since the helper took it?
                        answer = {**answer, **await stop_state(self.helper_commands.history, dispatch_id)}
                except Exception:
                    logging.getLogger(__name__).warning("pc_helper_commands_renew=deferred")
            elif self.helper_commands is not None and kind == "final" and answer.get("outcome") == "released":
                # Stored already: the caller may look whether what follows a stored result was done too.
                answer = {**answer, "result_of": await self.helper_commands.result_of(dispatch_id)}
            return answer

    async def _current_attempt(self, dispatch_id):
        row = await self.db.prepare(
            "SELECT attempt FROM queue_helper_jobs WHERE dispatch_id=?"
        ).bind(dispatch_id).first()
        attempt = row["attempt"] if row else None
        return attempt if type(attempt) is int and attempt >= 1 else None

    async def _accept(self, dispatch_id, seq, body_sha256, kind, piece, final, attempt=None):
        return await self._accept_all(dispatch_id, seq, [(body_sha256, kind, piece, final)], attempt)

    async def _accept_all(self, dispatch_id, seq, reports, attempt=None):
        """Take these reports, the first of them at ``seq``, all or none. One report is a bundle of one."""
        body_sha256, kind, _, final = reports[-1]
        job = await self.db.prepare(
            "SELECT " + COLUMNS + ", nonce_sha256, "
            + _RECORDED % "oracle_mesh_dispatch.dispatch_id"
            + " AS recorded, " + _STOP_RECORDED % "oracle_mesh_dispatch.dispatch_id"
            + " AS stop_recorded, " + _HELPER_ATTEMPT
            + " AS helper_attempt FROM oracle_mesh_dispatch WHERE dispatch_id=?"
        ).bind(dispatch_id).first()
        if job is None or job["recorded"] or (brings_a_file(job) and nobody_waits(job, _iso(self._now()))):
            # Nobody reads this job again, so the helper may drop its copy too.
            await self._forget(dispatch_id)
            return {"outcome": "released"}
        if (job["kind"] not in ("command", "read", "desktop") or not (job["user_mode"] or job["helper_attempt"])
                or not job["nonce_sha256"]):
            return {"outcome": "unknown"}
        row = await self._row(dispatch_id)
        # #9124-11: the jobs table decides which attempt is current. A late
        # resend from a replaced attempt, or one from an attempt the job has
        # not reached, must not delete or splice into the current attempt's
        # files. The helper stops reporting when it hears stale_attempt.
        current = await self._current_attempt(dispatch_id)
        if attempt is not None and current is not None and attempt != current:
            return {"outcome": "stale_attempt", "next_seq": row["next_seq"] if row else 1}
        stamp = current if current is not None else attempt
        if row is not None and stamp is not None and row["attempt"] != stamp:
            if row["attempt"] is not None and row["attempt"] > stamp:
                # Defensive fail-closed path for an unexpected future row. The
                # normal forward-only jobs table takes the smaller-row branch.
                return {"outcome": "stale_attempt", "next_seq": row["next_seq"]}
            # Only an older attempt's remainder is replaced. Reports without an
            # attempt number follow the jobs table's current attempt as before.
            await asyncio.to_thread(self._unlink, dispatch_id)
            row = None
        own = bool(job["helper_attempt"]) and attempt is not None and attempt == current
        if (own and job["stop_recorded"] and kind == "final" and final["status"] == "cancelled"
                and (row is None or (row["final_json"] and json.loads(row["final_json"])["status"] == "cancelled"))):
            # The stop is this job's whole result and it is stored: nothing else will ever be read.
            await self._forget(dispatch_id)
            return {"outcome": "released"}
        if own and row is not None and not row["refused"]:
            again = bool(row["final_json"]) and kind == "final" and seq + len(reports) == row["next_seq"]
            if await asyncio.to_thread(self._lost, dispatch_id, row, again):
                logging.getLogger(__name__).warning("pc_helper_report=started_over reason=file_lost")
                await self._forget(dispatch_id)
                row = None
        next_seq = row["next_seq"] if row else 1
        if seq > next_seq:
            return {"outcome": "out_of_order", "next_seq": next_seq}
        here = next_seq - seq            # how many of these the inbox has already
        if here:
            # Only the newest report's digest is kept, so only that one can be told
            # apart from a different body sent under the same sequence.
            if here <= len(reports) and row["last_sha256"] != reports[here - 1][0]:
                return {"outcome": "conflict", "next_seq": next_seq}
            if here >= len(reports):
                return {"outcome": "duplicate", "next_seq": next_seq}
        if row and row["final_json"]:
            return {"outcome": "closed", "next_seq": next_seq}
        sizes = {stream: row[stream + "_bytes"] if row else 0 for stream in OUTPUT_KINDS}
        added = {stream: b"".join(piece for _, said, piece, _ in reports[here:] if said == stream)
                 for stream in OUTPUT_KINDS}
        refused = None
        if any(added.values()) and sum(sizes.values()) + sum(map(len, added.values())) > self.job_bytes:
            refused = "too_large"
        elif kind == "final" and not await asyncio.to_thread(self._whole, dispatch_id, sizes, final, added):
            refused = "output_mismatch"
        if refused:
            # Kept on the row so the executor stops waiting here and asks the console.
            await self._save(dispatch_id, row, refused=refused, attempt=stamp)
            return {"outcome": refused, "next_seq": next_seq}
        for stream, piece in added.items():
            if piece:
                await asyncio.to_thread(self._put, self._path(dispatch_id, stream), sizes[stream], piece)
                sizes[stream] += len(piece)
        # The row is what counts: until it is written, none of these reports was taken.
        next_seq += len(reports) - here
        await self._save(
            dispatch_id, row, next_seq=next_seq, last_kind=kind, last_sha256=body_sha256,
            attempt=stamp,
            stdout_bytes=sizes["stdout"], stderr_bytes=sizes["stderr"],
            final_json=json.dumps(final, sort_keys=True) if kind == "final" else None)
        return {"outcome": "accepted", "next_seq": next_seq}

    async def helper_inbox(self, *, dispatch_id):
        """What has arrived for one job, for the executor that would otherwise ask the PC."""
        if (not self.enabled or not isinstance(dispatch_id, str)
                or not _DISPATCH.fullmatch(dispatch_id)):
            return None
        row = await self._row(dispatch_id)
        if row is None:
            return {"next_seq": 1, "final": None, "refused": None}
        view = {key: row[key] for key in _COLUMNS if key not in ("last_sha256", "final_json")}
        view["final"] = json.loads(row["final_json"]) if row["final_json"] else None
        return view

    async def holds_whole(self, dispatch_id, sizes, final) -> bool:
        """Whether both files here are exactly the output this end names."""
        async with self._turn(dispatch_id):
            return await asyncio.to_thread(self._whole, dispatch_id, sizes, final)

    async def read_helper_output(self, *, dispatch_id, stream, offset):
        """Bytes of one reported stream from `offset`: b"" at its end, None when unknown."""
        if (not self.enabled or stream not in OUTPUT_KINDS or type(offset) is not int
                or offset < 0 or not isinstance(dispatch_id, str)
                or not _DISPATCH.fullmatch(dispatch_id)):
            return None
        row = await self._row(dispatch_id)
        if row is None or offset > row[stream + "_bytes"]:
            return None
        left = row[stream + "_bytes"] - offset
        return await asyncio.to_thread(
            self._read, self._path(dispatch_id, stream), offset, _BLOCK if left > _BLOCK else left)

    async def read_helper_shell_page(self, *, user_id, dispatch_id, offset, length):
        """Owner-scoped committed stdout only, without creating a dispatch.

        stderr is appended (and rendered) at completion, so it cannot share
        the running byte cursor. The existing per-job turn protects the row
        and file against concurrent writes and pruning.
        """
        if (not self.enabled or not isinstance(user_id, str) or not user_id
                or not isinstance(dispatch_id, str) or not _DISPATCH.fullmatch(dispatch_id)
                or not valid_page_request(offset, length)):
            return None
        async with self._turn(dispatch_id):
            job = await self.db.prepare(
                "SELECT i.stdout_bytes FROM queue_helper_report_inbox i "
                "JOIN oracle_mesh_dispatch d ON d.dispatch_id=i.dispatch_id "
                "JOIN queue_background_dispatch b ON b.dispatch_id=d.dispatch_id "
                "WHERE d.dispatch_id=? AND d.user_id=? AND d.kind='command' "
                "AND d.user_mode=1 AND b.background=1 AND d.state IN ('pending','received') "
                "AND json_extract(b.job_operation_json,'$.op')='shell' "
                "AND json_extract(b.job_operation_json,'$.detached')=1 AND i.refused IS NULL"
            ).bind(dispatch_id, user_id).first()
            if job is None or offset > job["stdout_bytes"]:
                return None
            committed = job["stdout_bytes"]
            count = min(length, committed - offset)
            return await self._stdout_frame(dispatch_id, offset, count, committed)

    async def _stdout_frame(self, dispatch_id, offset, count, committed):
        """One reply frame of the reported stdout, or None when its file is not whole."""
        piece = await asyncio.to_thread(self._read, self._path(dispatch_id, "stdout"), offset, count)
        if piece is None:
            return None
        frame = PART_PREFIX + b"%d:%d:" % (offset, committed) + base64.b64encode(piece)
        return base64.b64encode(frame).decode("ascii")

    async def direct_job_page(self, *, dispatch_id, offset, length):
        """The page of a job the PC helper runs, or None for a job the executor runs.

        The caller has checked the owner, the page and that the job is a running detached shell.
        The answer is the PC's own page rule for its job folder: output that is not there (none
        yet, or taken off the disk) counts as zero bytes, an offset past the end has no frame,
        and stderr joins only the finished result.
        """
        async with self._turn(dispatch_id):
            job = await self.db.prepare(
                "SELECT COALESCE(i.stdout_bytes,0) AS stdout_bytes FROM oracle_mesh_dispatch AS d "
                "LEFT JOIN queue_helper_report_inbox AS i ON i.dispatch_id=d.dispatch_id "
                "WHERE d.dispatch_id=? AND " + _DIRECT_JOB
            ).bind(dispatch_id).first()
            if job is None:
                return None
            committed = job["stdout_bytes"]
            if offset > committed:
                return {"frame": None}
            count = min(length, committed - offset)
            return {"frame": await self._stdout_frame(dispatch_id, offset, count, committed)}

    async def unsettled_times(self, dispatch_id):
        """When a helper's job was given, taken, first reported and finally reported, and how far its
        reports counted, while its result is not recorded yet; else None (pc_helper_roundtrip)."""
        row = await self.db.prepare(
            "SELECT h.assigned_at, h.taken_at, i.first_at, i.last_at, i.next_seq "
            "FROM queue_helper_report_inbox AS i "
            "JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=i.dispatch_id "
            "JOIN queue_helper_jobs AS h ON h.dispatch_id=d.dispatch_id AND h.nonce_sha256=d.nonce_sha256 "
            "WHERE i.dispatch_id=? AND i.final_json IS NOT NULL AND i.refused IS NULL "
            "AND NOT " + _RECORDED % "d.dispatch_id" + " AND NOT " + _STOP_RECORDED % "d.dispatch_id"
        ).bind(dispatch_id).first()
        return None if row is None else dict(row)
    async def mark_stored(self, dispatch_id):
        """The Chat host is about to end this job: its row stays until that host says it did what follows."""
        await self.db.prepare(
            "UPDATE queue_helper_report_inbox SET last_kind=? WHERE dispatch_id=? AND final_json IS NOT NULL"
        ).bind(STORED, dispatch_id).run()

    async def settled(self, dispatch_id, *, by_host=False):
        """A result was just recorded: a file it was read from leaves the disk now, not at the next report.

        ``by_host``: the Chat host stored it and tells the helper so. Its bytes are not needed here any
        more, whatever they are; the row is (``mark_stored``).
        """
        if by_host:
            async with self._turn(dispatch_id):
                await asyncio.to_thread(self._unlink, dispatch_id)
            return
        async with self._turn(dispatch_id):
            job = await self.db.prepare(
                "SELECT " + COLUMNS + ", " + _RECORDED % "oracle_mesh_dispatch.dispatch_id"
                + " AS recorded FROM oracle_mesh_dispatch WHERE dispatch_id=?").bind(dispatch_id).first()
            if job is not None and job["recorded"] and brings_a_file(job):
                await self._forget(dispatch_id)

    async def _drop_unwanted_files(self):
        """Members' files whose read is over, with or without a row that says they are here."""
        rows = await self.db.prepare("SELECT dispatch_id, last_kind FROM queue_helper_report_inbox").all()
        # The Chat host has stored these: their bytes are gone already, and the row is that host's note.
        noted = {row["dispatch_id"] for row in rows if row["last_kind"] == STORED}
        held = await asyncio.to_thread(self._held)
        for dispatch_id in sorted(({row["dispatch_id"] for row in rows} | held) - noted):
            async with self._turn(dispatch_id):
                job = await self.db.prepare(
                    "SELECT " + COLUMNS + " FROM oracle_mesh_dispatch WHERE dispatch_id=?").bind(dispatch_id).first()
                if job is not None and brings_a_file(job) and nobody_waits(job, _iso(self._now())):
                    await self._forget(dispatch_id)

    async def prune(self, *, force=False):
        """Drop inboxes whose result is recorded, files nobody waits for, and what nobody wrote to for a day.

        A whole result nobody could store yet is the only trace of what ran once its PC is off. It stays as
        long as the PC outputs beside it do (``configured_retention_seconds``), and goes earlier with its job.
        What only asked keeps the day it had.
        """
        moment = time.monotonic()
        if not force and moment < self._next_prune:
            return
        self._next_prune = moment + 60
        await self._drop_unwanted_files()
        cutoff = self._now() - timedelta(seconds=_QUIET_SECONDS)
        given_up = self._now() - timedelta(seconds=configured_retention_seconds())
        stale = ("inbox.last_at<CASE WHEN " + _UNSTORED + " THEN ? ELSE ? END OR inbox.last_kind<>'" + STORED
                 + "' AND " + _RECORDED % "inbox.dispatch_id")
        ages = _iso(given_up), _iso(cutoff)
        rows = await self.db.prepare(
            "SELECT inbox.dispatch_id FROM queue_helper_report_inbox AS inbox WHERE " + stale
        ).bind(*ages).all()
        # A file whose row never landed is known only by its age.
        orphans = await asyncio.to_thread(self._held, cutoff.timestamp())
        for dispatch_id in sorted({row["dispatch_id"] for row in rows} | orphans):
            async with self._turn(dispatch_id):
                # Asked again inside the turn: a report may have arrived meanwhile.
                kept = await self.db.prepare(
                    "SELECT 1 AS kept FROM queue_helper_report_inbox AS inbox "
                    "WHERE inbox.dispatch_id=? AND NOT (" + stale + ")"
                ).bind(dispatch_id, *ages).first()
                if kept is None:
                    if await self.db.prepare("SELECT 1 FROM queue_helper_report_inbox AS inbox WHERE "
                                             "inbox.dispatch_id=? AND " + _UNSTORED).bind(dispatch_id).first():
                        logging.getLogger(__name__).warning("pc_helper_report=dropped reason=never_stored")
                    await self._forget(dispatch_id)

    async def forget(self, dispatch_ids):
        """Drop what these ended jobs reported."""
        for dispatch_id in dispatch_ids:
            async with self._turn(dispatch_id):
                await self._forget(dispatch_id)

    async def delete_account(self, user_id):
        """Remove what one account's jobs reported; its dispatch rows are erased after this."""
        # Admission is blocked for this owner. Include turns that were already
        # authenticated and have not created a row or file yet.
        in_flight = set(self._turns) if self.device_keys is not None else set()
        rows = await self.db.prepare("SELECT dispatch_id FROM queue_helper_report_inbox").all()
        held = await asyncio.to_thread(self._held)
        for dispatch_id in sorted({row["dispatch_id"] for row in rows} | held | in_flight):
            owned = await self.db.prepare(
                "SELECT 1 AS owned FROM oracle_mesh_dispatch WHERE dispatch_id=? AND user_id=?"
            ).bind(dispatch_id, user_id).first()
            if owned is not None:
                async with self._turn(dispatch_id):
                    await self._forget(dispatch_id)
