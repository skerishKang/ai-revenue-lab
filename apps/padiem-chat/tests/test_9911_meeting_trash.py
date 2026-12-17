"""#9911 meeting record 30-day trash: store, routes, purge and account deletion.

Real D1-shaped SQL on SQLite plus the record API boundary. No Drive call, no
model call and no production database.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS as MEMBER_PC_TOOL_LIMITS

from app import claw_meeting_routes as api
from app.account_deletion import _delete_batch
from app.claw_meeting_store import D1ClawMeetingStore
from app.meeting_trash_purge import purge_expired_meetings

MIGRATIONS = (
    "055_claw_meetings.sql",
    "056_claw_meeting_artifacts.sql",
    "057_claw_meeting_actions.sql",
    "181_claw_meeting_trash.sql",
)
MIGRATION_DIR = Path(__file__).resolve().parents[1] / "migrations"
ORIGIN = "https://chat.example.test"
OWNER = "usr_" + "a" * 32
FOREIGN = "usr_" + "b" * 32
WORKSPACE = "workspace_own"
OTHER_WORKSPACE = "workspace_other"
NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
OLD = "2026-11-01T00:00:00+00:00"


class D1Sqlite:
    def __init__(self, conn):
        self.conn = conn

    def prepare(self, query):
        return Statement(self.conn, query, None)


class Statement:
    def __init__(self, conn, query, owner=None):
        self.conn, self.query, self.args, self.owner = conn, query, (), owner

    def bind(self, *args):
        self.args = args
        return self

    async def run(self):
        if self.owner is not None:
            self.owner.executed.append(self.query)
            if self.owner.fail_on and self.owner.fail_on in self.query:
                raise RuntimeError("synthetic purge failure")
        cursor = self.conn.execute(self.query, self.args)
        rows = [dict(row) for row in cursor.fetchall()]
        changes = self.conn.execute("SELECT CHANGES()").fetchone()[0]
        return {"results": rows, "meta": {"changes": changes}}

    async def first(self):
        row = self.conn.execute(self.query, self.args).fetchone()
        return dict(row) if row else None

    async def all(self):
        return [dict(row) for row in self.conn.execute(self.query, self.args).fetchall()]


class RecordingD1(D1Sqlite):
    def __init__(self, conn, fail_on=None):
        super().__init__(conn)
        self.executed = []
        self.fail_on = fail_on

    def prepare(self, query):
        return Statement(self.conn, query, self)


def connection():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL,"
                 " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    for seed in (OWNER, FOREIGN):
        conn.execute("INSERT INTO users (id,email,created_at,updated_at) "
                     "VALUES (?,?,datetime('now'),datetime('now'))",
                     (seed, seed.replace("usr_", "owner") + "@example.test"))
    for name in MIGRATIONS:
        conn.executescript((MIGRATION_DIR / name).read_text(encoding="utf-8"))
    return conn


def store(conn):
    return D1ClawMeetingStore(D1Sqlite(conn))


def make_request(payload=None, *, method="POST", path=api.MEETINGS_PATH,
                 origin=ORIGIN, meeting_store=None, signed=None,
                 query_string=b""):
    raw = b"" if payload is None else json.dumps(payload).encode()
    headers = [(b"origin", origin.encode())]
    if raw:
        headers.append((b"content-type", b"application/json"))
    state = SimpleNamespace(
        settings=SimpleNamespace(public_base_url=ORIGIN),
        claw_meeting_store=meeting_store,
    )
    param_name = "action_ref" if path.startswith("/api/claw/meeting-actions/") else "meeting_ref"
    scope = {
        "type": "http", "method": method, "path": path,
        "query_string": query_string, "headers": headers,
        "app": SimpleNamespace(state=state),
        "path_params": {param_name: signed} if signed else {},
    }

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    request = Request(scope, receive=receive)
    request._authed = True  # noqa: SLF001 - monkeypatch target below
    return request


@pytest.fixture
def patched(monkeypatch):
    monkeypatch.setattr(api, "auth_ready", lambda _: True)
    monkeypatch.setattr(api, "current_user_id", lambda _: OWNER)

    async def workspace_of(request, user_id):
        return WORKSPACE

    monkeypatch.setattr(api, "_resolve_memory_workspace", workspace_of)

    async def member_row(request, user_id):
        return MEMBER_PC_TOOL_LIMITS

    monkeypatch.setattr(api, "verified_pc_tool_limits", member_row)
    return monkeypatch


def json_body(response):
    return json.loads(response.body)


def count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


async def call(handler, request):
    return await handler(request)


async def seed(ledger, *, title="주간 회의", with_children=True):
    meeting = await ledger.create(owner_id=OWNER, workspace_id=WORKSPACE,
                                  title=title, mode="both")
    ref = meeting["meeting_ref"]
    if with_children:
        await ledger.put_artifact(
            owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref,
            kind="audio", state="drive_saved", drive_file_id="Dr1vF1leId0000000",
            filename="a.webm", mime_type="audio/webm", byte_size=1234)
        await ledger.add_action(owner_id=OWNER, workspace_id=WORKSPACE,
                                meeting_ref=ref, kind="decision", summary="예산 승인")
    return ref


# ── trash / restore ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_trash_hides_record_and_children_then_restore_returns_it(patched):
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger)

    trashed = await call(api.claw_meeting_detail,
                         make_request(method="DELETE", path=api.MEETING_PATH,
                                      meeting_store=ledger, signed=ref))
    body = json_body(trashed)
    assert trashed.status_code == 200
    assert body["record_trashed"] is True
    assert body["drive_files_deleted"] is False
    assert "Google Drive 파일은 사용자 Drive에 남아 있습니다" in body["drive_note"]

    listed = await call(api.claw_meetings, make_request(method="GET", meeting_store=ledger))
    assert json_body(listed)["meetings"] == []
    assert (await call(api.claw_meeting_detail,
                       make_request(method="GET", path=api.MEETING_PATH,
                                    meeting_store=ledger, signed=ref))).status_code == 404
    assert (await call(api.claw_meeting_detail,
                       make_request({"title": "바꾸기"}, method="PATCH", path=api.MEETING_PATH,
                                    meeting_store=ledger, signed=ref))).status_code == 404
    assert (await call(api.claw_meeting_end,
                       make_request({}, method="POST", path=api.MEETING_END_PATH,
                                    meeting_store=ledger, signed=ref))).status_code == 404
    assert (await call(api.claw_meeting_action_create,
                       make_request({"kind": "followup", "summary": "추가"},
                                    method="POST", path=api.MEETING_ACTIONS_PATH,
                                    meeting_store=ledger, signed=ref))).status_code == 404
    assert (await call(api.claw_meeting_artifact,
                       make_request({"kind": "audio", "state": "local_only",
                                     "filename": "b.webm"},
                                    method="POST", path=api.MEETING_ARTIFACT_PATH,
                                    meeting_store=ledger, signed=ref))).status_code == 404

    trashed_list = await call(api.claw_meetings,
                              make_request(method="GET", meeting_store=ledger,
                                           query_string=b"trashed=1"))
    trashed_rows = json_body(trashed_list)["meetings"]
    assert [row["meeting_ref"] for row in trashed_rows] == [ref]
    assert trashed_rows[0]["deleted_at"]
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 1
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_artifacts WHERE meeting_ref=?", ref) == 1
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE meeting_ref=?", ref) == 1

    restored = await call(api.claw_meeting_restore,
                          make_request({}, method="POST", path=api.MEETING_RESTORE_PATH,
                                       meeting_store=ledger, signed=ref))
    assert restored.status_code == 200
    assert json_body(restored)["restored"] is True
    detail = await call(api.claw_meeting_detail,
                        make_request(method="GET", path=api.MEETING_PATH,
                                     meeting_store=ledger, signed=ref))
    assert detail.status_code == 200
    assert len(json_body(detail)["artifacts"]) == 1
    assert len(json_body(detail)["actions"]) == 1
    listed = await call(api.claw_meetings, make_request(method="GET", meeting_store=ledger))
    assert [row["meeting_ref"] for row in json_body(listed)["meetings"]] == [ref]
    conn.close()


@pytest.mark.asyncio
async def test_permanent_delete_requires_title_and_removes_every_child(patched):
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger, title="완전 삭제 회의")
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True

    refused = await call(api.claw_meeting_permanent_delete,
                         make_request({"title": "다른 제목"}, method="DELETE",
                                      path=api.MEETING_PERMANENT_PATH,
                                      meeting_store=ledger, signed=ref))
    assert refused.status_code == 400
    assert json_body(refused)["error"]["code"] == "meeting_title_confirmation_failed"
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 1

    purged = await call(api.claw_meeting_permanent_delete,
                        make_request({"title": "완전 삭제 회의"}, method="DELETE",
                                     path=api.MEETING_PERMANENT_PATH,
                                     meeting_store=ledger, signed=ref))
    assert purged.status_code == 200
    body = json_body(purged)
    assert body["purged"] is True
    assert body["drive_files_deleted"] is False
    assert "Google Drive 파일은 사용자 Drive에 남아 있습니다" in body["drive_note"]
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_artifacts WHERE meeting_ref=?", ref) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE meeting_ref=?", ref) == 0
    conn.close()


@pytest.mark.asyncio
async def test_other_user_cannot_trash_restore_view_or_purge(patched):
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger, title="내 회의")
    action_ref = (await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE,
                                            meeting_ref=ref))[0]["action_ref"]
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True

    patched.setattr(api, "current_user_id", lambda _: FOREIGN)
    assert json_body(await call(api.claw_meetings,
                                make_request(method="GET", meeting_store=ledger)))["meetings"] == []
    assert json_body(await call(api.claw_meetings,
                                make_request(method="GET", meeting_store=ledger,
                                             query_string=b"trashed=1")))["meetings"] == []
    for path, handler, method, payload in (
        (api.MEETING_PATH, api.claw_meeting_detail, "GET", None),
        (api.MEETING_PATH, api.claw_meeting_detail, "DELETE", None),
        (api.MEETING_RESTORE_PATH, api.claw_meeting_restore, "POST", {}),
        (api.MEETING_PERMANENT_PATH, api.claw_meeting_permanent_delete, "DELETE", {"title": "내 회의"}),
        (api.MEETING_ACTION_PATH, api.claw_meeting_action, "DELETE", None),
        (api.MEETING_ACTION_RESTORE_PATH, api.claw_meeting_action_restore, "POST", {}),
    ):
        signed = action_ref if "meeting-actions" in path else ref
        answer = await call(handler, make_request(payload, method=method, path=path,
                                                  meeting_store=ledger, signed=signed))
        assert answer.status_code == 404, (path, method, answer.status_code)
    assert await ledger.get_trashed(owner_id=OWNER, workspace_id=WORKSPACE,
                                    meeting_ref=ref) is not None
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 1
    conn.close()


# ── actions inside a trashed meeting and on their own ───────────────────────

@pytest.mark.asyncio
async def test_trashed_meeting_hides_actions_and_blocks_action_mutations(patched):
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger)
    action_ref = (await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE,
                                            meeting_ref=ref))[0]["action_ref"]
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True

    assert await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) == []
    assert await ledger.get_live_action(owner_id=OWNER, workspace_id=WORKSPACE,
                                        action_ref=action_ref) is None
    assert (await call(api.claw_meeting_action,
                       make_request({"status": "confirmed"}, method="PATCH",
                                    path=api.MEETING_ACTION_PATH,
                                    meeting_store=ledger, signed=action_ref))).status_code == 404
    assert (await call(api.claw_meeting_action,
                       make_request(method="DELETE", path=api.MEETING_ACTION_PATH,
                                    meeting_store=ledger, signed=action_ref))).status_code == 404
    assert (await call(api.claw_meeting_action_create,
                       make_request({"kind": "followup", "summary": "추가"},
                                    method="POST", path=api.MEETING_ACTIONS_PATH,
                                    meeting_store=ledger, signed=ref))).status_code == 404
    assert await ledger.restore(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True
    assert len(await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE,
                                         meeting_ref=ref)) == 1
    conn.close()


@pytest.mark.asyncio
async def test_single_action_trash_and_restore(patched):
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger)
    action_ref = (await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE,
                                            meeting_ref=ref))[0]["action_ref"]

    trashed = await call(api.claw_meeting_action,
                         make_request(method="DELETE", path=api.MEETING_ACTION_PATH,
                                      meeting_store=ledger, signed=action_ref))
    assert trashed.status_code == 200
    assert json_body(trashed)["action_trashed"] is True
    assert await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) == []
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE action_ref=? "
                       "AND deleted_at IS NOT NULL", action_ref) == 1
    assert (await call(api.claw_meeting_action,
                       make_request({"status": "confirmed"}, method="PATCH",
                                    path=api.MEETING_ACTION_PATH,
                                    meeting_store=ledger, signed=action_ref))).status_code == 404

    restored = await call(api.claw_meeting_action_restore,
                          make_request({}, method="POST", path=api.MEETING_ACTION_RESTORE_PATH,
                                       meeting_store=ledger, signed=action_ref))
    assert restored.status_code == 200
    assert json_body(restored)["restored"] is True
    assert len(await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE,
                                         meeting_ref=ref)) == 1
    decided = await call(api.claw_meeting_action,
                         make_request({"status": "confirmed"}, method="PATCH",
                                      path=api.MEETING_ACTION_PATH,
                                      meeting_store=ledger, signed=action_ref))
    assert decided.status_code == 200
    conn.close()


@pytest.mark.asyncio
async def test_discarded_and_trash_are_separate_states(patched):
    conn = connection()
    ledger = store(conn)
    discarded = await ledger.create(owner_id=OWNER, workspace_id=WORKSPACE,
                                    title="버린 회의", mode="record")
    assert await ledger.finish(owner_id=OWNER, workspace_id=WORKSPACE,
                               meeting_ref=discarded["meeting_ref"], discard=True) is True
    row = conn.execute("SELECT status, deleted_at FROM claw_meetings WHERE meeting_ref=?",
                       (discarded["meeting_ref"],)).fetchone()
    assert row["status"] == "discarded" and row["deleted_at"] is None
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE,
                              meeting_ref=discarded["meeting_ref"]) is False
    assert await ledger.list_trashed(owner_id=OWNER, workspace_id=WORKSPACE) == []
    assert (await call(api.claw_meeting_detail,
                       make_request(method="DELETE", path=api.MEETING_PATH,
                                    meeting_store=ledger,
                                    signed=discarded["meeting_ref"]))).status_code == 404

    kept = await ledger.create(owner_id=OWNER, workspace_id=WORKSPACE,
                               title="지운 회의", mode="record")
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE,
                              meeting_ref=kept["meeting_ref"]) is True
    row = conn.execute("SELECT status, deleted_at FROM claw_meetings WHERE meeting_ref=?",
                       (kept["meeting_ref"],)).fetchone()
    assert row["status"] == "active" and row["deleted_at"]
    assert [item["meeting_ref"] for item in await ledger.list_trashed(
        owner_id=OWNER, workspace_id=WORKSPACE)] == [kept["meeting_ref"]]
    assert await ledger.finish(owner_id=OWNER, workspace_id=WORKSPACE,
                               meeting_ref=kept["meeting_ref"], discard=True) is False
    conn.close()


@pytest.mark.asyncio
async def test_restore_refuses_expired_or_purging_record(patched):
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger, with_children=False)
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True
    conn.execute("UPDATE claw_meetings SET deleted_at=? WHERE meeting_ref=?", (OLD, ref))
    assert await ledger.restore(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is False
    conn.execute("UPDATE claw_meetings SET deleted_at=datetime('now'), purging_at=datetime('now') "
                 "WHERE meeting_ref=?", (ref,))
    assert await ledger.restore(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is False
    conn.close()


# ── 503 when a store has no trash methods ───────────────────────────────────

class _NoTrashStore(D1ClawMeetingStore):
    trash = None
    delete = None
    list_trashed = None
    list_trashed_page = None
    get_trashed = None
    restore = None
    mark_meeting_purging = None
    unmark_meeting_purging = None
    purge_meeting = None
    trash_action = None
    restore_action = None


@pytest.mark.asyncio
async def test_store_without_trash_methods_refuses_with_503_and_keeps_rows(patched):
    conn = connection()
    ledger = _NoTrashStore(D1Sqlite(conn))
    ref = await seed(ledger)
    action_ref = (await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE,
                                            meeting_ref=ref))[0]["action_ref"]

    for path, handler, method, signed, payload in (
        (api.MEETING_PATH, api.claw_meeting_detail, "DELETE", ref, None),
        (api.MEETING_ACTION_PATH, api.claw_meeting_action, "DELETE", action_ref, None),
        (api.MEETING_RESTORE_PATH, api.claw_meeting_restore, "POST", ref, {}),
        (api.MEETING_PERMANENT_PATH, api.claw_meeting_permanent_delete, "DELETE", ref, {"title": "주간 회의"}),
        (api.MEETING_ACTION_RESTORE_PATH, api.claw_meeting_action_restore, "POST", action_ref, {}),
    ):
        answer = await call(handler, make_request(payload, method=method, path=path,
                                                  meeting_store=ledger, signed=signed))
        assert answer.status_code == 503, (path, answer.status_code)
        assert json_body(answer)["error"]["code"] == "meeting_trash_unavailable"
    listed = await call(api.claw_meetings,
                        make_request(method="GET", meeting_store=ledger,
                                     query_string=b"trashed=1"))
    assert listed.status_code == 503
    assert json_body(listed)["error"]["code"] == "meeting_trash_unavailable"
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 1
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_artifacts WHERE meeting_ref=?", ref) == 1
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE action_ref=?", action_ref) == 1
    conn.close()


# ── 30-day purge ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_expired_purge_removes_in_order_and_releases_claim_on_failure():
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger)
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True
    conn.execute("UPDATE claw_meetings SET deleted_at=? WHERE meeting_ref=?", (OLD, ref))

    failing = RecordingD1(conn, fail_on="DELETE FROM claw_meeting_artifacts")
    first = await purge_expired_meetings(failing, now=NOW)
    assert first["failed_keys"] == 1
    delete_sql = [sql for sql in failing.executed if sql.startswith("DELETE FROM claw_meeting")]
    assert any("DELETE FROM claw_meeting_actions" in sql for sql in delete_sql)
    assert any("DELETE FROM claw_meeting_artifacts" in sql for sql in delete_sql)
    assert not any("DELETE FROM claw_meetings" in sql for sql in delete_sql)
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE meeting_ref=?", ref) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_artifacts WHERE meeting_ref=?", ref) == 1
    row = conn.execute("SELECT deleted_at, purging_at FROM claw_meetings WHERE meeting_ref=?",
                       (ref,)).fetchone()
    assert row["deleted_at"] == OLD and row["purging_at"] is None

    second = RecordingD1(conn)
    result = await purge_expired_meetings(second, now=NOW)
    assert result["meetings"] == 1
    assert result["artifacts"] == 1
    delete_sql = [sql for sql in second.executed if sql.startswith("DELETE FROM claw_meeting")]
    actions_at = next(i for i, sql in enumerate(delete_sql)
                      if "DELETE FROM claw_meeting_actions WHERE meeting_ref" in sql)
    artifacts_at = next(i for i, sql in enumerate(delete_sql)
                        if "DELETE FROM claw_meeting_artifacts" in sql)
    meetings_at = next(i for i, sql in enumerate(delete_sql)
                       if "DELETE FROM claw_meetings" in sql)
    assert actions_at < artifacts_at < meetings_at
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_artifacts WHERE meeting_ref=?", ref) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE meeting_ref=?", ref) == 0
    conn.close()


@pytest.mark.asyncio
async def test_expired_purge_reclaims_stale_claim_and_skips_fresh_claim():
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger, with_children=False)
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True
    conn.execute("UPDATE claw_meetings SET deleted_at=? WHERE meeting_ref=?", (OLD, ref))

    fresh = (NOW - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("UPDATE claw_meetings SET purging_at=? WHERE meeting_ref=?", (fresh, ref))
    blocked = await purge_expired_meetings(D1Sqlite(conn), now=NOW)
    assert blocked["meetings"] == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 1

    stale = (NOW - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("UPDATE claw_meetings SET purging_at=? WHERE meeting_ref=?", (stale, ref))
    reclaimed = await purge_expired_meetings(D1Sqlite(conn), now=NOW)
    assert reclaimed["meetings"] == 1
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 0
    conn.close()


@pytest.mark.asyncio
async def test_expired_purge_purges_independently_trashed_action_and_dry_run():
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger)
    action_ref = (await ledger.list_actions(owner_id=OWNER, workspace_id=WORKSPACE,
                                            meeting_ref=ref))[0]["action_ref"]
    assert await ledger.trash_action(owner_id=OWNER, workspace_id=WORKSPACE,
                                     action_ref=action_ref) is True
    conn.execute("UPDATE claw_meeting_actions SET deleted_at=? WHERE action_ref=?",
                 (OLD, action_ref))
    dry = await purge_expired_meetings(D1Sqlite(conn), now=NOW, dry_run=True)
    assert dry["actions"] == 1
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE action_ref=?", action_ref) == 1
    result = await purge_expired_meetings(D1Sqlite(conn), now=NOW)
    assert result["actions"] == 1
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE action_ref=?", action_ref) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE meeting_ref=?", ref) == 1
    conn.close()


# ── account deletion removes trashed rows too ───────────────────────────────

@pytest.mark.asyncio
async def test_account_deletion_batch_removes_trashed_meeting_rows():
    conn = connection()
    ledger = store(conn)
    ref = await seed(ledger)
    assert await ledger.trash(owner_id=OWNER, workspace_id=WORKSPACE, meeting_ref=ref) is True
    statements = _delete_batch(D1Sqlite(conn), OWNER)
    meeting_statements = [s for s in statements
                          if s.query.startswith("DELETE FROM claw_meeting")]
    assert {s.query.split(" WHERE", 1)[0] for s in meeting_statements} == {
        "DELETE FROM claw_meetings",
        "DELETE FROM claw_meeting_artifacts",
        "DELETE FROM claw_meeting_actions",
    }
    for statement in meeting_statements:
        await statement.run()
    assert count(conn, "SELECT COUNT(*) FROM claw_meetings WHERE user_id=?", OWNER) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_artifacts WHERE user_id=?", OWNER) == 0
    assert count(conn, "SELECT COUNT(*) FROM claw_meeting_actions WHERE user_id=?", OWNER) == 0
    conn.close()


def test_migration_181_adds_trash_columns_and_indexes():
    conn = connection()
    meeting_columns = {row["name"] for row in conn.execute("PRAGMA table_info(claw_meetings)")}
    action_columns = {row["name"] for row in conn.execute("PRAGMA table_info(claw_meeting_actions)")}
    assert {"deleted_at", "purging_at"} <= meeting_columns
    assert {"deleted_at", "purging_at"} <= action_columns
    indexes = {row["name"] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_claw_meetings_deleted_at", "idx_claw_meeting_actions_deleted_at"} <= indexes
    conn.close()
