"""Server-evidenced revision suggestions for an actually used account skill.

Never infer execution from answer prose or browser-submitted status. No tool
output or external page content becomes a step. Original approved steps remain
reference data until the owner edits and explicitly approves a new version.
"""
from __future__ import annotations

import re

from .account_skill_contract import (
    SkillError, checked_document, require_ref, require_run_ref,
)
from .account_skill_store import AccountSkillStore
from .auth_routes import auth_ready, current_user_id
from .history_constants import PRODUCT_SCOPE_CHAT
from .history_text import _now_iso
import logging
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

_CORRECTION = re.compile(
    r"(?:수정|고쳐|바꿔).*(?:다시|재실행)"
    r"|(?:다시|재실행).*(?:수정|고쳐|바꿔)"
    r"|(?:correct|fix|change).*(?:again|rerun|retry)",
    re.IGNORECASE | re.DOTALL,
)


async def record_used_skill(request, selected, run_id, direct_request):
    """Best-effort record after canonical run creation, never a task grant."""
    if not selected:
        return
    state = request.app.state
    if (getattr(state, "account_data_db", None) is None
            or getattr(state, "settings", None) is None
            or getattr(state, "history_store", None) is None):
        return
    try:
        uid = current_user_id(request) if auth_ready(request) else None
        if not uid:
            return
        store = AccountSkillStore(state.account_data_db)
        is_correction = bool(_CORRECTION.search(direct_request))
        await store._statement(
            "INSERT INTO claw_account_skill_usage "
            "(user_id,run_id,skill_id,used_version,corrective_request,created_at) "
            "SELECT ?,?,s.id,v.version,?,? FROM claw_account_skills s "
            "JOIN claw_account_skill_versions v "
            "ON v.skill_id=s.id AND v.user_id=s.user_id "
            "AND v.version=s.current_version "
            "WHERE s.id=? AND s.user_id=? AND s.enabled=1 AND s.deleted_at IS NULL "
            "AND v.version=? "
            "AND NOT EXISTS(SELECT 1 FROM claw_account_skill_usage "
            "WHERE user_id=? AND run_id=?)",
            uid, run_id, int(is_correction), _now_iso(),
            selected["id"], uid, selected["version"], uid, run_id,
        ).run()
    except Exception as exc:
        # Optional metadata must never turn a real user task into a retryable
        # execution failure. Without this owner row, no revision is offered.
        log_swallowed_failure(
            _LOG, event="account_skill_revision", stage="usage_record", exc=exc)
        return


async def verify_used_revision(store, history, uid, workspace, sid, run_id, refs):
    """Check an owner-bound used skill, terminal run and actual PC receipts."""
    sid = require_ref(sid, "skl")
    run_id = require_run_ref(run_id)
    if not isinstance(refs, list) or not refs:
        raise SkillError("skill_revision_evidence_required")
    ids = [require_ref(ref, "dsp") for ref in refs]
    if len(set(ids)) != len(ids):
        raise SkillError("invalid_skill_evidence")
    usage = await store._first(
        "SELECT used_version,corrective_request FROM claw_account_skill_usage "
        "WHERE user_id=? AND run_id=? AND skill_id=?",
        uid, run_id, sid,
    )
    current = await store.detail(uid, sid)
    if usage is None or current is None or usage["used_version"] != current["version"]:
        raise SkillError("skill_source_not_found", 404)
    run = await history.get_claw_run(uid, run_id)
    if (not isinstance(run, dict) or not run.get("conversation_id")
            or run.get("workspace_id") != workspace
            or run.get("status") not in ("failed", "completed")):
        raise SkillError("skill_source_not_found", 404)
    if not await history.conversation_exists(
        uid, run["conversation_id"], product_scope=PRODUCT_SCOPE_CHAT,
    ):
        raise SkillError("skill_source_not_found", 404)
    failed_receipt = False
    successful_receipt = False
    commands = set()
    for ref in ids:
        row = await history.get_oracle_mesh_dispatch_for_owner(
            user_id=uid, dispatch_id=ref,
        )
        if (not isinstance(row, dict) or row.get("user_id") != uid
                or row.get("run_id") != run_id or row.get("dispatch_id") != ref
                or row.get("state") not in ("done", "failed")
                or row.get("termination") not in ("exited", "failed")
                or type(row.get("exit_code")) is not int
                or not row.get("result_sha256")):
            raise SkillError("skill_source_not_found", 404)
        command = row.get("command_id")
        if not isinstance(command, str) or not command or command in commands:
            raise SkillError("invalid_skill_evidence")
        commands.add(command)
        successful_receipt |= row["state"] == "done" and row["exit_code"] == 0
        failed_receipt |= row["state"] == "failed" or row["exit_code"] != 0
    if run["status"] == "failed":
        if not failed_receipt:
            raise SkillError("skill_revision_evidence_required")
        reason = "failed"
    else:
        if not usage["corrective_request"] or not successful_receipt or failed_receipt:
            raise SkillError("skill_revision_evidence_required")
        reason = "corrected"
    return current, run["conversation_id"], reason


async def revision_proposal(store, history, uid, workspace, data, *, admin):
    """Create a candidate only; do not mutate the approved version."""
    current, conversation_id, reason = await verify_used_revision(
        store, history, uid, workspace,
        data["skill_id"], data["run_id"], data["dispatch_ids"],
    )
    doc = checked_document(
        current["name"], current["description"], current["steps"], admin=admin,
    )
    doc.update(
        source_run_id=data["run_id"],
        source_conversation_id=conversation_id,
        source_revision_dispatch_ids=data["dispatch_ids"],
        source_revision_reason=reason,
    )
    draft = await store.create_proposal(
        uid, workspace, doc, skill_id=current["skill_id"],
        base_version=current["version"],
    )
    return draft


async def reverify_revision(store, history, uid, workspace, draft):
    """A reviewed draft must still have the same actual owner evidence."""
    current_snapshot = await store.detail(uid, draft["skill_id"])
    if current_snapshot is None:
        raise SkillError("skill_not_found", 404)
    if current_snapshot["version"] != draft["base_version"]:
        raise SkillError("skill_proposal_conflict", 409)
    current, conversation, reason = await verify_used_revision(
        store, history, uid, workspace, draft["skill_id"],
        draft["source_run_id"], draft["source_revision_dispatch_ids"],
    )
    if (current["version"] != draft["base_version"]
            or conversation != draft["source_conversation_id"]
            or reason != draft["source_revision_reason"]):
        raise SkillError("skill_proposal_conflict", 409)
    if (current["name"] == draft["name"]
            and current["description"] == draft["description"]
            and current["steps"] == draft["steps"]):
        raise SkillError("skill_revision_unchanged", 409)
