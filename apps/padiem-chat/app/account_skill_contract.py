"""Sanitized advisory text and verified source projection for #8981."""
from __future__ import annotations

import hashlib
import json
import re

from padiem_ai_core.sensitive_redaction import redact_skill_text

from .approved_memory import MAX_MEMORY_NAME_CHARS, MAX_MEMORY_NOTE_CHARS, _CONTROL_RE
from .saved_outputs import validate_output_content
from .history_constants import PRODUCT_SCOPE_CHAT


class SkillError(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def require_ref(value, prefix):
    if not isinstance(value, str) or not re.fullmatch(prefix + r"_[0-9a-f]{32}", value):
        raise SkillError("invalid_skill_reference")
    return value


def require_run_ref(value):
    # Existing run identities include different producer-specific suffixes.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise SkillError("invalid_skill_reference")
    return value


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def review_digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def safe_text(value, *, ceiling=None):
    if not isinstance(value, str) or _CONTROL_RE.search(value):
        raise SkillError("invalid_skill_text")
    clean = redact_skill_text(value.strip())
    if not clean or (ceiling is not None and len(clean) > ceiling):
        raise SkillError("invalid_skill_text")
    return clean


def checked_document(name, description, steps, *, admin):
    # Existing memory field lengths for members; admins only face physical
    # saved-output row/body limits. Do not truncate the displayed procedure.
    name = safe_text(name, ceiling=None if admin else MAX_MEMORY_NAME_CHARS)
    description = safe_text(description, ceiling=None if admin else MAX_MEMORY_NOTE_CHARS)
    if not isinstance(steps, list) or not steps:
        raise SkillError("invalid_skill_steps")
    document = {"name": name, "description": description, "steps": steps}
    try:
        validate_output_content(canonical_json(document))
    except ValueError:
        raise SkillError("skill_too_large", 413) from None
    return document


def edited_document(body, old, *, admin):
    if not isinstance(body, dict) or set(body) != {"name", "description", "steps"}:
        raise SkillError("invalid_skill_edit")
    if not isinstance(body["steps"], list):
        raise SkillError("invalid_skill_steps")
    # Client edits are direct user input, not execution evidence. Only exact
    # existing texts may retain a server-created receipt; all changed/new
    # texts are labelled user edits. No caller-supplied source fields accepted.
    remaining = list(old["steps"])
    steps = []
    for raw in body["steps"]:
        text = safe_text(raw)
        match = next((item for item in remaining if item["text"] == text), None)
        if match is None:
            steps.append({"text": text, "source": "user_edit"})
        else:
            remaining.remove(match)
            steps.append(match)
    return checked_document(body["name"], body["description"], steps, admin=admin)


_OPERATION_TEXT = {
    "command": "Run the requested PC command and check its result.",
    "read": "Read the requested PC file and check the result.",
    "list": "List the requested PC folder and check the result.",
    "write": "Write the requested PC file and check the result.",
    "read_chunk": "Read the requested document range and check the result.",
    "search": "Search the requested location and check the result.",
    "shell": "Run the requested shell command and check its result.",
    "info": "Inspect the requested file information.",
    "mkdir": "Create the requested folder and check the result.",
    "edit": "Edit the requested file and check the result.",
    "move": "Move the requested file and check the result.",
    "copy": "Copy the requested file and check the result.",
    "delete": "Delete the requested file and check the result.",
}


async def verified_run_steps(history, *, user_id, workspace_id, run_id, dispatch_ids):
    """Read only canonical owner-linked terminal receipts, never result text.

    The requested order is the proposed procedure order, not an assertion of
    chronological execution. The completion consumer may later supply the
    canonical ordered event list. Each receipt must independently be real.
    """
    run_id = require_run_ref(run_id)
    if not isinstance(dispatch_ids, list) or len(dispatch_ids) < 2:
        raise SkillError("multistep_evidence_required")
    refs = [require_ref(ref, "dsp") for ref in dispatch_ids]
    if len(refs) != len(set(refs)):
        raise SkillError("invalid_skill_evidence")
    run = await history.get_claw_run(user_id, run_id)
    if not isinstance(run, dict) or run.get("status") != "completed":
        raise SkillError("skill_source_not_found", 404)
    conversation_id = run.get("conversation_id")
    if not conversation_id or run.get("workspace_id") != workspace_id:
        raise SkillError("skill_source_not_found", 404)
    if not await history.conversation_exists(user_id, conversation_id, product_scope=PRODUCT_SCOPE_CHAT):
        raise SkillError("skill_source_not_found", 404)
    steps = []
    commands = set()
    for ref in refs:
        row = await history.get_oracle_mesh_dispatch_for_owner(user_id=user_id, dispatch_id=ref)
        if (not isinstance(row, dict) or row.get("user_id") != user_id
                or row.get("run_id") != run_id or row.get("dispatch_id") != ref
                or row.get("state") != "done" or row.get("termination") != "exited"
                or type(row.get("exit_code")) is not int or row["exit_code"] != 0
                or not row.get("result_sha256")):
            raise SkillError("skill_source_not_found", 404)
        command = row.get("command_id")
        if not isinstance(command, str) or not command or command in commands:
            raise SkillError("invalid_skill_evidence")
        commands.add(command)
        operation = row.get("job_operation")
        kind = operation.get("op") if isinstance(operation, dict) else None
        if not isinstance(kind, str) or kind not in _OPERATION_TEXT:
            kind = row.get("kind")
        if not isinstance(kind, str) or kind not in _OPERATION_TEXT:
            raise SkillError("unsupported_skill_evidence")
        steps.append({"text": _OPERATION_TEXT[kind], "source": "execution", "ref": ref})
    return conversation_id, steps