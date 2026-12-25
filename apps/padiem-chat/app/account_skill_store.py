"""Account skill storage; drafts are never visible as approved skills."""
from __future__ import annotations

import json
import time
import uuid

from .account_skill_contract import SkillError, canonical_json, review_digest
from .claw_execute_receipt_store import PENDING_LEASE_SECONDS
from .d1_rows import rows_from_result
from .history_rows import _changed_rows, _row_to_dict
from .history_project_cursor import decode_project_cursor, encode_project_cursor
from .history_text import _now_iso
from .project_files import project_file_trash_expired
from .saved_outputs import validate_output_content


class AccountSkillStore:
    def __init__(self, db):
        self.db = db

    def _statement(self, sql, *args):
        return self.db.prepare(sql).bind(*args)

    async def _first(self, sql, *args):
        return _row_to_dict(await self._statement(sql, *args).first())

    @staticmethod
    def _now_ms():
        return int(time.time() * 1000)

    @staticmethod
    def _deadline(now):
        return now + int(PENDING_LEASE_SECONDS * 1000)

    @staticmethod
    def _proposal(row):
        return {**json.loads(row["body_json"]), "proposal_id": row["id"],
                "skill_id": row["skill_id"], "base_version": row["base_version"],
                "digest": row["digest"]}

    async def get_proposal(self, uid, workspace, pid):
        row = await self._first(
            "SELECT * FROM claw_account_skill_proposals WHERE id=? AND user_id=? "
            "AND workspace_id=? AND expires_at_ms>?", pid, uid, workspace, self._now_ms())
        return self._proposal(row) if row else None

    async def create_proposal(self, uid, workspace, document, *, skill_id=None, base_version=None):
        pid = "skp_" + uuid.uuid4().hex
        sid = skill_id or "skl_" + uuid.uuid4().hex
        now = self._now_ms()
        content = canonical_json(document)
        digest = review_digest([pid, sid, uid, workspace, base_version, document])
        validate_output_content(canonical_json([pid, sid, uid, workspace, base_version, digest, content]))
        await self._statement(
            "DELETE FROM claw_account_skill_proposals WHERE user_id=? AND expires_at_ms<=?",
            uid, now).run()
        result = await self._statement(
            "INSERT INTO claw_account_skill_proposals "
            "(id,user_id,workspace_id,skill_id,base_version,body_json,digest,expires_at_ms,created_at) "
            "SELECT ?,?,?,?,?,?,?,?,? WHERE EXISTS(SELECT 1 FROM users WHERE id=?) "
            "AND (? IS NULL OR EXISTS(SELECT 1 FROM claw_account_skills "
            "WHERE id=? AND user_id=? AND current_version=? AND deleted_at IS NULL))",
            pid, uid, workspace, sid, base_version, content, digest,
            self._deadline(now), _now_iso(), uid, base_version, sid, uid, base_version).run()
        if _changed_rows(result) != 1:
            raise SkillError("skill_proposal_conflict", 409)
        return await self.get_proposal(uid, workspace, pid)

    async def edit_proposal(self, uid, workspace, old, document):
        pid, sid, base = old["proposal_id"], old["skill_id"], old["base_version"]
        digest = review_digest([pid, sid, uid, workspace, base, document])
        content = canonical_json(document)
        validate_output_content(canonical_json([pid, sid, uid, workspace, base, digest, content]))
        now = self._now_ms()
        result = await self._statement(
            "UPDATE claw_account_skill_proposals SET body_json=?,digest=?,expires_at_ms=? "
            "WHERE id=? AND user_id=? AND workspace_id=? AND digest=? AND expires_at_ms>?",
            content, digest, self._deadline(now), pid, uid, workspace, old["digest"], now).run()
        if _changed_rows(result) != 1:
            raise SkillError("skill_proposal_conflict", 409)
        return await self.get_proposal(uid, workspace, pid)

    async def reject(self, uid, workspace, pid):
        result = await self._statement(
            "DELETE FROM claw_account_skill_proposals WHERE id=? AND user_id=? AND workspace_id=?",
            pid, uid, workspace).run()
        return _changed_rows(result) == 1

    async def receipt(self, uid, pid, digest):
        row = await self._first(
            "SELECT v.skill_id,v.version,v.approval_digest FROM claw_account_skill_versions v "
            "JOIN claw_account_skills s ON s.id=v.skill_id AND s.user_id=v.user_id "
            "WHERE v.user_id=? AND v.approval_receipt_ref=? AND s.deleted_at IS NULL",
            uid, pid)
        if row is None:
            return None
        if row["approval_digest"] != digest:
            raise SkillError("skill_proposal_conflict", 409)
        return await self.detail(uid, row["skill_id"], version=row["version"])

    async def approve(self, uid, workspace, draft):
        pid, sid, base = draft["proposal_id"], draft["skill_id"], draft["base_version"]
        digest = draft["digest"]
        version = 1 if base is None else base + 1
        now = _now_iso()
        validate_output_content(canonical_json([sid, uid, version, base, draft["name"],
            draft["description"], canonical_json(draft["steps"]), draft["source_conversation_id"],
            draft["source_run_id"], now, pid, digest]))
        guard = ("SELECT 1 FROM claw_account_skill_proposals p JOIN users u ON u.id=p.user_id "
                 "WHERE p.id=? AND p.user_id=? AND p.workspace_id=? AND p.digest=? "
                 "AND p.expires_at_ms>?")
        args = (pid, uid, workspace, digest, self._now_ms())
        statements = []
        if base is None:
            statements.append(self._statement(
                "INSERT INTO claw_account_skills (id,user_id,current_version,created_at,updated_at) "
                "SELECT ?,?,?,?,? WHERE EXISTS(" + guard + ")",
                sid, uid, version, now, now, *args))
        # A version is inserted only under the same live review and current
        # version guard. The entire batch rolls back on any constraint error.
        statements.append(self._statement(
            "INSERT INTO claw_account_skill_versions "
            "(id,skill_id,user_id,version,previous_version,name,description,steps_json,"
            "source_conversation_id,source_run_id,approved_at,approval_receipt_ref,approval_digest) "
            "SELECT ?,?,?,?,?,?,?,?,?,?,?,?,? WHERE EXISTS(" + guard + ") "
            "AND EXISTS(SELECT 1 FROM claw_account_skills "
            "WHERE id=? AND user_id=? AND current_version=? AND deleted_at IS NULL)",
            "skv_" + uuid.uuid4().hex, sid, uid, version, base, draft["name"], draft["description"],
            canonical_json(draft["steps"]), draft["source_conversation_id"], draft["source_run_id"],
            now, pid, digest, *args, sid, uid, version if base is None else base))
        statements.append(self._statement(
            "UPDATE claw_account_skills SET current_version=?,updated_at=? "
            "WHERE id=? AND user_id=? AND current_version=? AND deleted_at IS NULL "
            "AND EXISTS(" + guard + ") "
            "AND EXISTS(SELECT 1 FROM claw_account_skill_versions WHERE skill_id=? AND user_id=? "
            "AND version=? AND approval_receipt_ref=?)",
            version, now, sid, uid, version if base is None else base,
            *args, sid, uid, version, pid))
        statements.append(self._statement(
            "DELETE FROM claw_account_skill_proposals WHERE id=? AND user_id=? AND workspace_id=? "
            "AND digest=? AND EXISTS(SELECT 1 FROM claw_account_skill_versions "
            "WHERE skill_id=? AND user_id=? AND approval_receipt_ref=?)",
            pid, uid, workspace, digest, sid, uid, pid))
        await self.db.batch(statements)
        approved = await self.receipt(uid, pid, digest)
        if approved is None:
            raise SkillError("skill_proposal_conflict", 409)
        return approved

    @staticmethod
    def _public(row):
        return {"skill_id": row["skill_id"], "version": row["version"],
                "previous_version": row["previous_version"], "enabled": bool(row["enabled"]),
                "name": row["name"], "description": row["description"],
                "steps": json.loads(row["steps_json"]),
                "source_conversation_id": row["source_conversation_id"],
                "source_run_id": row["source_run_id"], "approved_at": row["approved_at"]}

    async def detail(self, uid, sid, *, version=None):
        row = await self._first(
            "SELECT v.*,s.enabled FROM claw_account_skills s JOIN claw_account_skill_versions v "
            "ON v.skill_id=s.id AND v.user_id=s.user_id "
            "WHERE s.id=? AND s.user_id=? AND s.deleted_at IS NULL "
            "AND v.version=COALESCE(?,s.current_version)",
            sid, uid, version)
        return self._public(row) if row else None

    async def list_skills(self, uid, *, page_size, cursor=None):
        where = "s.user_id=? AND s.deleted_at IS NULL"
        args = [uid]
        if cursor:
            updated, sid = decode_project_cursor(cursor)
            where += " AND (s.updated_at<? OR (s.updated_at=? AND s.id<?))"
            args.extend([updated, updated, sid])
        rows = rows_from_result(await self._statement(
            "SELECT v.skill_id,v.version,v.previous_version,v.name,v.description,"
            "v.source_conversation_id,v.source_run_id,v.approved_at,s.enabled,s.updated_at "
            "FROM claw_account_skills s "
            "JOIN claw_account_skill_versions v ON v.skill_id=s.id AND v.user_id=s.user_id "
            "AND v.version=s.current_version WHERE " + where +
            " ORDER BY s.updated_at DESC,s.id DESC LIMIT ?", *args, page_size + 1).all())
        page = rows[:page_size]
        next_cursor = None
        if len(rows) > page_size:
            next_cursor = encode_project_cursor(page[-1]["updated_at"], page[-1]["skill_id"])
        return [{**{key: row[key] for key in (
            "skill_id", "version", "previous_version", "name", "description",
            "source_conversation_id", "source_run_id", "approved_at")},
            "enabled": bool(row["enabled"])} for row in page], next_cursor

    async def auto_reference_enabled(self, uid):
        """Read the account row first; an absent preference means enabled."""
        row = await self._first(
            "SELECT p.auto_reference_enabled AS configured "
            "FROM users u LEFT JOIN claw_account_skill_preferences p "
            "ON p.user_id=u.id WHERE u.id=?", uid,
        )
        if row is None:
            return None
        return row["configured"] is None or bool(row["configured"])

    async def reference_state(self, uid):
        """Read the preference and whether any saved skill exists in one query."""
        row = await self._first(
            "SELECT (SELECT p.auto_reference_enabled FROM claw_account_skill_preferences p "
            "WHERE p.user_id=u.id) AS configured, "
            "(SELECT 1 FROM claw_account_skills s WHERE s.user_id=u.id "
            "AND s.deleted_at IS NULL LIMIT 1) AS saved "
            "FROM users u WHERE u.id=?", uid,
        )
        if row is None:
            return None
        return {"auto_reference_enabled": row["configured"] is None or bool(row["configured"]),
                "has_saved_skills": row["saved"] is not None}

    async def set_auto_reference_enabled(self, uid, enabled):
        """Upsert only under an existing canonical user, not browser identity."""
        result = await self._statement(
            "INSERT INTO claw_account_skill_preferences "
            "(user_id,auto_reference_enabled,updated_at) "
            "SELECT id,?,? FROM users WHERE id=? "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "auto_reference_enabled=excluded.auto_reference_enabled,"
            "updated_at=excluded.updated_at",
            int(enabled), _now_iso(), uid,
        ).run()
        return _changed_rows(result) == 1

    async def set_enabled(self, uid, sid, enabled):
        """Toggle advisory availability only; never change or execute the steps."""
        result = await self._statement(
            "UPDATE claw_account_skills SET enabled=?,updated_at=? "
            "WHERE id=? AND user_id=? AND deleted_at IS NULL", int(enabled), _now_iso(), sid, uid,
        ).run()
        return _changed_rows(result) == 1

    async def trash(self, uid, sid, now=None):
        """Move one live skill to the 30-day trash; rows stay for restore."""
        stamp = now or _now_iso()
        result = await self._statement(
            "UPDATE claw_account_skills SET deleted_at=?,updated_at=? "
            "WHERE id=? AND user_id=? AND deleted_at IS NULL",
            stamp, stamp, sid, uid,
        ).run()
        if _changed_rows(result) != 1:
            return False
        # A pending review cannot save into a trashed skill.
        await self._statement(
            "DELETE FROM claw_account_skill_proposals WHERE user_id=? AND skill_id=?",
            uid, sid,
        ).run()
        trashed = await self.get_trashed(uid, sid)
        return bool(trashed and trashed.get("deleted_at") == stamp)

    async def delete(self, uid, sid, now=None):
        """Compatibility name for trash: deletion never hard-deletes a skill."""
        return await self.trash(uid, sid, now=now)

    async def list_trashed(self, uid, *, page_size, cursor=None):
        where = "s.user_id=? AND s.deleted_at IS NOT NULL"
        args = [uid]
        if cursor:
            deleted, sid = decode_project_cursor(cursor)
            where += " AND (s.deleted_at<? OR (s.deleted_at=? AND s.id<?))"
            args.extend([deleted, deleted, sid])
        rows = rows_from_result(await self._statement(
            "SELECT v.skill_id,v.version,v.previous_version,v.name,v.description,"
            "v.source_conversation_id,v.source_run_id,v.approved_at,s.enabled,s.deleted_at "
            "FROM claw_account_skills s "
            "JOIN claw_account_skill_versions v ON v.skill_id=s.id AND v.user_id=s.user_id "
            "AND v.version=s.current_version WHERE " + where +
            " ORDER BY s.deleted_at DESC,s.id DESC LIMIT ?", *args, page_size + 1).all())
        page = rows[:page_size]
        next_cursor = None
        if len(rows) > page_size:
            next_cursor = encode_project_cursor(page[-1]["deleted_at"], page[-1]["skill_id"])
        return [{**{key: row[key] for key in (
            "skill_id", "version", "previous_version", "name", "description",
            "source_conversation_id", "source_run_id", "approved_at", "deleted_at")},
            "enabled": bool(row["enabled"])} for row in page], next_cursor

    async def get_trashed(self, uid, sid):
        row = await self._first(
            "SELECT v.*,s.enabled,s.deleted_at,s.purging_at "
            "FROM claw_account_skills s JOIN claw_account_skill_versions v "
            "ON v.skill_id=s.id AND v.user_id=s.user_id "
            "WHERE s.id=? AND s.user_id=? AND s.deleted_at IS NOT NULL "
            "AND v.version=s.current_version", sid, uid)
        if row is None:
            return None
        payload = self._public(row)
        payload["deleted_at"] = row.get("deleted_at")
        payload["purging_at"] = row.get("purging_at")
        return payload

    async def restore(self, uid, sid):
        trashed = await self.get_trashed(uid, sid)
        if trashed is None or trashed.get("purging_at"):
            return False
        deleted_at = str(trashed.get("deleted_at") or "")
        if not deleted_at or project_file_trash_expired(deleted_at):
            return False
        await self._statement(
            "UPDATE claw_account_skills SET deleted_at=NULL WHERE id=? AND user_id=? "
            "AND deleted_at=? AND purging_at IS NULL", sid, uid, deleted_at,
        ).run()
        return await self.detail(uid, sid) is not None

    async def mark_skill_purging(self, uid, sid, now=None):
        stamp = now or _now_iso()
        await self._statement(
            "UPDATE claw_account_skills SET purging_at=? WHERE id=? AND user_id=? "
            "AND deleted_at IS NOT NULL AND purging_at IS NULL", stamp, sid, uid,
        ).run()
        trashed = await self.get_trashed(uid, sid)
        return stamp if trashed and trashed.get("purging_at") == stamp else None

    async def unmark_skill_purging(self, uid, sid, purging_at=None):
        if purging_at is None:
            await self._statement(
                "UPDATE claw_account_skills SET purging_at=NULL WHERE id=? AND user_id=? "
                "AND purging_at IS NOT NULL", sid, uid,
            ).run()
        else:
            await self._statement(
                "UPDATE claw_account_skills SET purging_at=NULL WHERE id=? AND user_id=? "
                "AND purging_at=?", sid, uid, purging_at,
            ).run()
        trashed = await self.get_trashed(uid, sid)
        return bool(trashed and not trashed.get("purging_at"))

    async def purge_skill(self, uid, sid, purging_at):
        """Hard-delete one claimed trashed skill in usage -> proposals -> versions -> skill order."""
        trashed = await self.get_trashed(uid, sid)
        if trashed is None or trashed.get("purging_at") != purging_at:
            return False
        result = await self.db.batch([
            self._statement("DELETE FROM claw_account_skill_usage WHERE user_id=? AND skill_id=?", uid, sid),
            self._statement("DELETE FROM claw_account_skill_proposals WHERE user_id=? AND skill_id=?", uid, sid),
            self._statement("DELETE FROM claw_account_skill_versions WHERE user_id=? AND skill_id=?", uid, sid),
            self._statement(
                "DELETE FROM claw_account_skills WHERE user_id=? AND id=? "
                "AND deleted_at IS NOT NULL AND purging_at=?", uid, sid, purging_at),
        ])
        return _changed_rows(result[-1]) == 1