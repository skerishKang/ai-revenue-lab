"""One page reply of a running detached PC job, held until its waiting read takes it (#9124 item 11 part 2).

The Chat server asks for one page of a running job with a read-only dispatch. The
PC answers with one frame (padiem_ai_core.pc_detached_page). This store keeps that
frame by its dispatch id, so the waiting read, or a later read of the same
dispatch, finds it. Only a page dispatch can hold a frame; the Chat server verifies
the frame against the page it asked for before it returns any byte.

A job the PC helper runs itself has no job folder on the PC: the helper reports its output
here as it appears (pc_helper_report_store). Its page is cut from what was reported and
answered at once, as the same frame, and nothing is asked of the PC.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from app.history import _iso
from padiem_ai_core.pc_detached_page import PAGE_COMMAND_TEXT, PAGE_MAX_BYTES, PART_PREFIX, valid_page_request

PAGE_METHODS = frozenset({"create_page_dispatch", "store_page_result", "read_page_result"})
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
#: A page request the PC has not taken within this time expires; the next read asks again.
PAGE_TTL_SECONDS = 60  # tier-limit-keep: 3 receiving-side reply window for one page request
#: One reply frame is the prefix, two decimal fields, the Base64 of one page and a line end.
_FRAME_MAX_BYTES = len(PART_PREFIX) + 2 * 20 + 2 + (PAGE_MAX_BYTES + 2) // 3 * 4 + 1  # tier-limit-keep: 4 one reply carries one page; the reply size is physical
_FRAME_MAX_TEXT = (_FRAME_MAX_BYTES + 2) // 3 * 4  # tier-limit-keep: 4 Base64 of the same reply


def _valid_frame(frame) -> bool:
    """A Base64 text of one reply frame, no larger than one page's frame."""
    if not isinstance(frame, str) or not 0 < len(frame) <= _FRAME_MAX_TEXT:  # tier-limit-keep: 4 one reply frame is physically bounded
        return False
    try:
        raw = base64.b64decode(frame.encode("ascii"), validate=True)
    except (UnicodeEncodeError, ValueError, binascii.Error):
        return False
    return 0 < len(raw) <= _FRAME_MAX_BYTES  # tier-limit-keep: 4 one reply frame is physically bounded


class PcPageStore:
    #: The helper's report inbox, set by the service: where a helper-run job's output already is.
    helper_reports = None

    def __init__(self, *, db, history=None):
        self.db = db
        self.history = history

    async def create_page_dispatch(self, *, user_id, job_id, offset, length):
        """One page request for a running detached shell job the owner started, or None.

        A job the PC helper runs is answered here instead: ``{"frame": <the page's frame>}``, or
        ``{"frame": None}`` while its output does not reach that offset. No request is staged.

        The request copies the job's own placement (run, device, node, account, workspace,
        root and path) and goes through the queue's normal create gate as a foreground,
        read-only command with no command text. None means the job is not a running
        detached shell of this owner, so nothing was staged.
        """
        if self.history is None or not isinstance(user_id, str) or not user_id:
            return None
        if not isinstance(job_id, str) or _DISPATCH.fullmatch(job_id) is None:
            return None
        if not valid_page_request(offset, length):
            return None
        job = await self.db.prepare(
            "SELECT d.run_id, d.device_id, d.node_ref, d.account_ref, d.workspace_ref, d.binding_ref, "
            "d.root_ref, d.path_relative, d.file_path, b.job_operation_json "
            "FROM oracle_mesh_dispatch AS d JOIN queue_background_dispatch AS b "
            "ON b.dispatch_id=d.dispatch_id "
            "WHERE d.dispatch_id=? AND d.user_id=? AND d.kind='command' AND b.background=1 "
            "AND d.state IN ('pending','received')"
        ).bind(job_id, user_id).first()
        if job is None:
            return None
        operation = json.loads(job["job_operation_json"]) if job["job_operation_json"] else {}
        if operation.get("op") != "shell" or operation.get("detached") is not True:
            return None
        if self.helper_reports is not None:
            reported = await self.helper_reports.direct_job_page(
                dispatch_id=job_id, offset=offset, length=length)
            if reported is not None:
                return reported
        token = secrets.token_hex(16)
        page = {"op": "output_page", "job_id": job_id, "offset": offset, "length": length}
        expires = datetime.now(timezone.utc) + timedelta(seconds=PAGE_TTL_SECONDS)
        created = await self.history.create_oracle_mesh_dispatch(
            user_id=user_id, run_id=job["run_id"], command_id="page_" + token,
            tool_call_ref="page_" + token, tool_request_ref="page_" + token, request_id="page_" + token,
            revision_ref="page_" + token, evidence_ref=None,
            request_fingerprint=hashlib.sha256((token + json.dumps(page, sort_keys=True)).encode("utf-8")).hexdigest(),
            account_ref=job["account_ref"], workspace_ref=job["workspace_ref"],
            device_id=job["device_id"], binding_ref=job["binding_ref"], node_ref=job["node_ref"],
            root_ref=job["root_ref"], path_relative=job["path_relative"], file_path=job["file_path"],
            expires_at=_iso(expires), kind="command", command_text=PAGE_COMMAND_TEXT, user_mode=False,
            read_only=True, background=False, job_operation=page,
        )
        return created["dispatch_id"] if isinstance(created, dict) else None

    async def store_page_result(self, *, dispatch_id, frame_base64):
        """Keep one frame for a page dispatch. The first frame stored is the one kept."""
        if not isinstance(dispatch_id, str) or _DISPATCH.fullmatch(dispatch_id) is None:
            raise ValueError("invalid page dispatch")
        if not _valid_frame(frame_base64):
            raise ValueError("invalid page frame")
        stored_at = datetime.now(timezone.utc).isoformat()
        await self.db.prepare(
            "INSERT OR IGNORE INTO oracle_mesh_page_result(dispatch_id, frame_base64, stored_at) "
            "SELECT d.dispatch_id, ?, ? FROM oracle_mesh_dispatch AS d "
            "JOIN queue_background_dispatch AS b ON b.dispatch_id=d.dispatch_id "
            # A PC may answer after its account was deleted: that answer is not kept.
            "WHERE d.dispatch_id=? AND d.user_id NOT LIKE 'deleted:%' "
            "AND d.kind='command' AND d.read_only=1 "
            "AND json_extract(b.job_operation_json,'$.op')='output_page'"
        ).bind(frame_base64, stored_at, dispatch_id).run()
        kept = await self.db.prepare(
            "SELECT frame_base64 FROM oracle_mesh_page_result WHERE dispatch_id=?"
        ).bind(dispatch_id).first()
        return kept is not None

    async def read_page_result(self, *, dispatch_id):
        """The kept frame of a page dispatch, or None while the PC has not answered."""
        if not isinstance(dispatch_id, str) or _DISPATCH.fullmatch(dispatch_id) is None:
            return None
        row = await self.db.prepare(
            "SELECT frame_base64 FROM oracle_mesh_page_result WHERE dispatch_id=?"
        ).bind(dispatch_id).first()
        return row["frame_base64"] if row is not None else None
