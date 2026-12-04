"""Account-owned immutable skill version history and restore proposal helpers.

A restore always creates a new reviewed proposal against the current version;
the old rows are never overwritten or treated as approval.
"""
from __future__ import annotations

import json

from .account_skill_contract import SkillError, checked_document
from .d1_rows import rows_from_result
from .history_project_cursor import ProjectCursorError, encode_project_cursor, decode_project_cursor
from .saved_outputs import MAX_OUTPUT_LIST


def _changes(row):
    if row["previous_version"] is None:
        return ["created"]
    changes = []
    if row["name"] != row["prior_name"]:
        changes.append("name")
    if row["description"] != row["prior_description"]:
        changes.append("description")
    if row["steps_json"] != row["prior_steps_json"]:
        changes.append("steps")
    return changes or ["unchanged"]


async def list_versions(store, uid, sid, *, limits, raw_limit=None, cursor=None):
    """Return newest versions; only metadata and change kinds, never raw steps."""
    current = await store.detail(uid, sid)
    if current is None:
        raise SkillError("skill_not_found", 404)
    page_size = MAX_OUTPUT_LIST if raw_limit is None else int(raw_limit)
    if page_size < 1:
        raise SkillError("invalid_limit")
    if limits.saved_output_list is not None:
        page_size = min(page_size, limits.saved_output_list)
    before = current["version"] + 1
    if cursor:
        position, owner_skill = decode_project_cursor(cursor)
        if owner_skill != sid or not position.isascii() or not position.isdecimal():
            raise ProjectCursorError("invalid skill version cursor")
        before = int(position)
        if before < 1:
            raise ProjectCursorError("invalid skill version cursor")
    rows = rows_from_result(await store._statement(
        "SELECT v.version,v.previous_version,v.approved_at,v.name,v.description,v.steps_json,"
        "p.name AS prior_name,p.description AS prior_description,"
        "p.steps_json AS prior_steps_json "
        "FROM claw_account_skill_versions v "
        "JOIN claw_account_skills s ON s.id=v.skill_id AND s.user_id=v.user_id "
        "LEFT JOIN claw_account_skill_versions p "
        "ON p.skill_id=v.skill_id AND p.user_id=v.user_id "
        "AND p.version=v.previous_version "
        "WHERE v.skill_id=? AND v.user_id=? AND v.version<? "
        "ORDER BY v.version DESC LIMIT ?", sid, uid, before, page_size + 1,
    ).all())
    page = rows[:page_size]
    items = [
        {"version": row["version"], "approved_at": row["approved_at"],
         "changes": _changes(row),
         "current": row["version"] == current["version"]}
        for row in page
    ]
    next_cursor = (encode_project_cursor(str(page[-1]["version"]), sid)
                   if len(rows) > page_size else None)
    return {"versions": items, "next_cursor": next_cursor,
            "current_version": current["version"]}


async def restore_proposal(store, uid, workspace, sid, source_version, *, admin):
    """Prepare sanitized historical content; save only via existing approve."""
    current = await store.detail(uid, sid)
    if current is None:
        raise SkillError("skill_not_found", 404)
    if (type(source_version) is not int or source_version < 1
            or source_version >= current["version"]):
        raise SkillError("invalid_skill_version")
    previous = await store.detail(uid, sid, version=source_version)
    if previous is None:
        raise SkillError("skill_not_found", 404)
    document = checked_document(
        previous["name"], previous["description"], previous["steps"], admin=admin,
    )
    document.update(
        source_run_id=previous["source_run_id"],
        source_conversation_id=previous["source_conversation_id"],
    )
    return await store.create_proposal(
        uid, workspace, document,
        skill_id=sid, base_version=current["version"],
    )
