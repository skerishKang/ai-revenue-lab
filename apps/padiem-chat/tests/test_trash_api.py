"""GET /api/trash — one owner-scoped trash list across every 30-day trash kind.

Real migrated stores cover projects, project files, approved memories, saved
outputs, meeting records and account skills; small fakes cover the key, PDF→MD
and calendar trash sources (their cursor paging is tested on the real stores in
test_trash_cursor_pages.py).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import trash_routes
from app.approved_memory import D1ApprovedMemoryStore, canonicalize_proposal
from app.claw_meeting_store import D1ClawMeetingStore
from app.calendar_store import trash_position
from app.d1_sqlite import SqliteD1
from app.history import PRODUCT_SCOPE_CHAT, D1HistoryStore
from app.project_files import D1ProjectFileStore
from app.saved_outputs import D1SavedOutputStore
from app.trash_cursor import trash_after
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
PROJECT = "proj_" + "c" * 32
OTHER_PROJECT = "proj_" + "d" * 32
TRASHED_PROJECT = "proj_" + "e" * 32
CONVERSATION = "chat_" + "f" * 32
TRASHED_CONVERSATION = "chat_" + "1" * 32
OTHER_CONVERSATION = "chat_" + "2" * 32
WS = "ws_trash"
STAMP = "2026-12-01T00:00:00.000Z"


def _after(rows, cursor, position):
    """What a store page returns after ``cursor``: every later row, newest first."""
    after = trash_after(cursor)
    ordered = sorted(rows, key=position, reverse=True)
    return [row for row in ordered if after is None or position(row) < after], None


class FakeByok:
    def __init__(self, rows=None, fail=False):
        self.rows = rows or {}
        self.fail = fail

    async def trashed_status_page(self, user_id, *, limit=None, cursor=None):
        if self.fail:
            raise RuntimeError("byok store is down")
        return _after(self.rows.get(user_id, []), cursor, lambda row: (row["deleted_at"], row["provider"]))


class FakeConversionTrash:
    def __init__(self, by_user=None):
        self.by_user = by_user or {}

    async def ready(self):
        return True

    async def page(self, target, user_id, limit, cursor=None):
        data = self.by_user.get(user_id, {})
        rows = data.get("jobs" if target.name == "JOB" else "items", [])
        return _after(rows, cursor, lambda row: (row["deleted_at"], row["id"]))


class FakeCalendarStore:
    def __init__(self, appointments=None, work_logs=None):
        self.appointments = appointments or {}
        self.work_logs = work_logs or {}

    async def list_trashed_appointments_page(self, workspace_id, *, owner_id, limit=None, cursor=None):
        rows = [
            SimpleNamespace(appointment_id=row[0], title=row[1], deleted_at=row[2])
            for row in self.appointments.get((workspace_id, owner_id), [])
        ]
        return _after(rows, cursor, lambda row: trash_position(row, "appointment_id"))

    async def list_trashed_work_logs_page(self, workspace_id, *, owner_id, limit=None, cursor=None):
        rows = [
            SimpleNamespace(log_id=row[0], title=row[1], deleted_at=row[2])
            for row in self.work_logs.get((workspace_id, owner_id), [])
        ]
        return _after(rows, cursor, lambda row: trash_position(row, "log_id"))


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    try:
        for user_id in (OWNER, OTHER):
            connection.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
                "VALUES (?, 'google', ?, ?, ?, ?)",
                (user_id, "subject-" + user_id[-1], f"{user_id[-1]}@example.test", STAMP, STAMP))
        for project_id, owner in ((PROJECT, OWNER), (OTHER_PROJECT, OTHER), (TRASHED_PROJECT, OWNER)):
            connection.execute(
                "INSERT INTO projects (id, user_id, name, created_at, updated_at) VALUES (?,?,?,?,?)",
                (project_id, owner, "프로젝트 " + project_id[-1], STAMP, STAMP))
        connection.execute(
            "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
            (CONVERSATION, OWNER, "대화", STAMP, STAMP))
        for conversation_id, owner, title, project_id in (
            (TRASHED_CONVERSATION, OWNER, "지운 대화", PROJECT),
            (OTHER_CONVERSATION, OTHER, "남의 대화", OTHER_PROJECT),
        ):
            connection.execute(
                "INSERT INTO conversations (id, user_id, title, project_id, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (conversation_id, owner, title, project_id, STAMP, STAMP))
        yield connection
    finally:
        connection.close()


@pytest.fixture
def history(db):
    return D1HistoryStore(SqliteD1(db))


@pytest.fixture
def files(db):
    return D1ProjectFileStore(SqliteD1(db))


@pytest.fixture
def memories(db):
    return D1ApprovedMemoryStore(SqliteD1(db))


@pytest.fixture
def outputs(db):
    return D1SavedOutputStore(SqliteD1(db))


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    current = {"user": OWNER, "ready": True}

    async def workspace(_request, _uid):
        return WS

    monkeypatch.setattr(trash_routes, "auth_ready", lambda request: current["ready"])
    monkeypatch.setattr(trash_routes, "current_user_id", lambda request: current["user"])
    monkeypatch.setattr(trash_routes, "_resolve_memory_workspace", workspace)
    return current


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _request(query=b""):
    scope = {
        "type": "http", "method": "GET", "path": "/api/trash", "path_params": {},
        "headers": [], "query_string": query, "app": SimpleNamespace(state=SimpleNamespace()),
    }
    return Request(scope)


def _state(history=None, files=None, memories=None, outputs=None, byok=None,
           conversions=None, calendar=None, db=None):
    return SimpleNamespace(
        history_store=history,
        project_file_store=files,
        approved_memory_store=memories,
        saved_output_store=outputs,
        custom_credential_store=byok if byok is not None else FakeByok(),
        document_convert_store=SimpleNamespace(
            trash=conversions if conversions is not None else FakeConversionTrash()),
        calendar_store=calendar if calendar is not None else FakeCalendarStore(),
        claw_meeting_store=D1ClawMeetingStore(SqliteD1(db)) if db is not None else None,
        account_data_db=SqliteD1(db) if db is not None else None,
    )


async def _meeting(db, title, owner=OWNER, deleted_at="2026-12-12T00:00:00.000Z"):
    store = D1ClawMeetingStore(SqliteD1(db))
    created = await store.create(owner_id=owner, workspace_id=WS, title=title, mode="record")
    assert await store.trash(owner_id=owner, workspace_id=WS, meeting_ref=created["meeting_ref"]) is True
    _set_deleted(db, "claw_meetings", "meeting_ref", created["meeting_ref"], deleted_at)
    return created["meeting_ref"]


def _skill(db, skill_id, name, owner=OWNER, deleted_at="2026-12-13T00:00:00.000Z"):
    db.execute(
        "INSERT INTO claw_account_skills (id, user_id, current_version, enabled, created_at, updated_at, deleted_at) "
        "VALUES (?,?,1,1,?,?,?)", (skill_id, owner, STAMP, STAMP, deleted_at))
    db.execute(
        "INSERT INTO claw_account_skill_versions (id, skill_id, user_id, version, name, description, steps_json, "
        "source_conversation_id, source_run_id, approved_at, approval_receipt_ref, approval_digest) "
        "VALUES (?,?,?,1,?,'설명','[]','chat_src','run_src',?,?,'digest')",
        ("skv_" + skill_id[4:], skill_id, owner, name, STAMP, "skp_" + skill_id[4:]))
    return skill_id


async def _memory(memories, name="회의 메모", owner=OWNER):
    proposal = canonicalize_proposal({
        "type": "organization_candidate", "name": name,
        "note": "본문", "source_channel": "web",
    })
    created = await memories.approve_memory(user_id=owner, workspace_id=WS, proposal=proposal)
    memory_id = created["memory_id"]
    assert await memories.trash_approved_memory(
        user_id=owner, workspace_id=WS, memory_id=memory_id) is True
    return memory_id


async def _output(outputs, title="저장 답변", owner=OWNER, project_id=PROJECT):
    saved = await outputs.create_output(owner, title, "본문 내용", CONVERSATION, project_id)
    assert await outputs.trash_output(owner, saved.id) is True
    return saved.id


def _set_deleted(db, table, column_id, row_id, deleted_at):
    db.execute(f"UPDATE {table} SET deleted_at=? WHERE {column_id}=?", (deleted_at, row_id))


async def _seed_all(db, history, files, memories, outputs):
    file = await files.create_file(OWNER, PROJECT, "회의.txt", "text/plain", "본문")
    assert await files.trash_file(OWNER, PROJECT, file.id) is True
    _set_deleted(db, "project_files", "id", file.id, "2026-12-01T00:00:00.000Z")

    assert await history.trash_project(OWNER, TRASHED_PROJECT) is True
    _set_deleted(db, "projects", "id", TRASHED_PROJECT, "2026-12-02T00:00:00.000Z")

    memory_id = await _memory(memories)
    _set_deleted(db, "claw_approved_memory", "id", memory_id, "2026-12-03T00:00:00.000Z")

    output_id = await _output(outputs)
    _set_deleted(db, "saved_outputs", "id", output_id, "2026-12-04T00:00:00.000Z")

    for conversation_id, owner in ((TRASHED_CONVERSATION, OWNER), (OTHER_CONVERSATION, OTHER)):
        assert await history.trash_conversation(
            owner, conversation_id, product_scope=PRODUCT_SCOPE_CHAT) is True
    _set_deleted(db, "conversations", "id", TRASHED_CONVERSATION, "2026-12-11T00:00:00.000Z")

    other_file = await files.create_file(OTHER, OTHER_PROJECT, "남의 파일.txt", "text/plain", "남의 본문")
    assert await files.trash_file(OTHER, OTHER_PROJECT, other_file.id) is True
    _set_deleted(db, "project_files", "id", other_file.id, "2026-12-05T00:00:00.000Z")
    other_project = await history.create_project(OTHER, "남의 프로젝트", "")
    assert await history.trash_project(OTHER, other_project.id) is True
    other_memory = await _memory(memories, name="남의 메모", owner=OTHER)
    other_output = await _output(outputs, title="남의 답변", owner=OTHER, project_id=OTHER_PROJECT)

    byok = FakeByok({
        OWNER: [{"provider": "openai", "key_last4": "ab12", "deleted_at": "2026-12-06T00:00:00.000Z"}],
        OTHER: [{"provider": "groq", "key_last4": "zz99", "deleted_at": "2026-12-06T00:00:00.000Z"}],
    })
    conversions = FakeConversionTrash({
        OWNER: {
            "jobs": [{"id": "job_owner", "mode": "pdfmd", "item_count": 1,
                      "deleted_at": "2026-12-07T00:00:00.000Z"}],
            "items": [{"id": "item_owner", "job_id": "job_owner", "name": "문서.pdf",
                       "deleted_at": "2026-12-08T00:00:00.000Z"}],
        },
        OTHER: {
            "jobs": [{"id": "job_other", "mode": "pdfmd", "item_count": 1,
                      "deleted_at": "2026-12-07T00:00:00.000Z"}],
            "items": [],
        },
    })
    calendar = FakeCalendarStore(
        appointments={
            (WS, OWNER): [("apt_owner", "일정 제목", datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc))],
            (WS, OTHER): [("apt_other", "남의 일정", datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc))],
        },
        work_logs={
            (WS, OWNER): [("log_owner", "작업 기록 제목", datetime(2026, 12, 10, tzinfo=timezone.utc))],
            (WS, OTHER): [("log_other", "남의 기록", datetime(2026, 12, 10, tzinfo=timezone.utc))],
        },
    )
    meeting = await _meeting(db, "주간 회의")
    other_meeting = await _meeting(db, "남의 회의", owner=OTHER)
    skill = _skill(db, "skl_" + "1" * 32, "보고서 스킬")
    other_skill = _skill(db, "skl_" + "2" * 32, "남의 스킬", owner=OTHER)
    return {
        "file": file, "memory": memory_id, "output": output_id,
        "byok": byok, "conversions": conversions, "calendar": calendar,
        "meeting": meeting, "skill": skill,
        "other_ids": {other_file.id, other_project.id, other_memory, other_output,
                      "job_other", "apt_other", "log_other", OTHER_CONVERSATION,
                      other_meeting, other_skill},
    }


async def test_lists_only_the_owners_trash_in_one_shape_newest_first(
        db, history, files, memories, outputs):
    seeded = await _seed_all(db, history, files, memories, outputs)
    request = _request()
    request.scope["app"] = SimpleNamespace(state=_state(
        history, files, memories, outputs, seeded["byok"], seeded["conversions"], seeded["calendar"], db))
    response = await trash_routes.trash_collection(request)
    assert response.status_code == 200
    body = _json(response)
    assert body["partial"] is False and body["failures"] == []

    items = body["items"]
    assert {item["type"] for item in items} == set(trash_routes.TRASH_TYPES)
    assert len(items) == len(trash_routes.TRASH_TYPES)
    assert not (seeded["other_ids"] & {item["id"] for item in items})
    assert [item["deleted_at"] for item in items] == sorted(
        (item["deleted_at"] for item in items), reverse=True)

    allowed = {"type", "id", "title", "deleted_at", "expires_at", "project_id", "confirm_name"}
    for item in items:
        assert set(item) <= allowed
        assert {"type", "id", "title", "deleted_at", "expires_at"} <= set(item)
        deleted = datetime.fromisoformat(item["deleted_at"].replace("Z", "+00:00"))
        expires = datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00"))
        assert expires - deleted == timedelta(days=30)

    by_type = {item["type"]: item for item in items}
    assert by_type["project"]["id"] == TRASHED_PROJECT
    assert by_type["project"]["confirm_name"] == "프로젝트 " + TRASHED_PROJECT[-1]
    assert by_type["project_file"]["project_id"] == PROJECT
    assert by_type["project_file"]["title"] == "회의.txt"
    assert "confirm_name" not in by_type["project_file"]
    assert by_type["approved_memory"]["confirm_name"] == "회의 메모"
    assert by_type["byok_key"]["id"] == "openai"
    assert by_type["byok_key"]["title"] == "OpenAI"
    assert by_type["byok_key"]["deleted_at"] == "2026-12-06T00:00:00.000Z"
    assert by_type["document_convert_job"]["id"] == "job_owner"
    assert by_type["document_convert_item"]["title"] == "문서.pdf"
    assert by_type["calendar_appointment"]["id"] == "apt_owner"
    assert by_type["calendar_appointment"]["confirm_name"] == "일정 제목"
    assert by_type["calendar_work_log"]["confirm_name"] == "작업 기록 제목"
    assert by_type["saved_output"]["project_id"] == PROJECT
    assert by_type["saved_output"]["confirm_name"] == "저장 답변"
    # #10006: its permanent delete takes the exact title, so the title is the confirm name.
    assert by_type["conversation"]["id"] == TRASHED_CONVERSATION
    assert by_type["conversation"]["title"] == "지운 대화"
    assert by_type["conversation"]["project_id"] == PROJECT
    assert by_type["conversation"]["confirm_name"] == "지운 대화"
    assert by_type["conversation"]["expires_at"] == "2027-01-10T00:00:00.000Z"
    # #9999 / #10000: both permanent deletes take the exact title or name.
    assert by_type["meeting_record"]["id"] == seeded["meeting"]
    assert by_type["meeting_record"]["confirm_name"] == "주간 회의"
    assert by_type["meeting_record"]["deleted_at"] == "2026-12-12T00:00:00.000Z"
    assert by_type["account_skill"]["id"] == seeded["skill"]
    assert by_type["account_skill"]["title"] == "보고서 스킬"
    assert by_type["account_skill"]["confirm_name"] == "보고서 스킬"


async def test_type_filter_selects_one_or_more_kinds_and_rejects_unknown(
        db, history, files, memories, outputs):
    seeded = await _seed_all(db, history, files, memories, outputs)
    state = _state(history, files, memories, outputs,
                   seeded["byok"], seeded["conversions"], seeded["calendar"], db)

    def call(query):
        request = _request(query)
        request.scope["app"] = SimpleNamespace(state=state)
        return trash_routes.trash_collection(request)

    only_projects = _json(await call(b"type=project"))
    assert [item["type"] for item in only_projects["items"]] == ["project"]
    assert only_projects["items"][0]["id"] == TRASHED_PROJECT

    two = _json(await call(b"type=project,byok_key"))
    assert {item["type"] for item in two["items"]} == {"project", "byok_key"}
    assert len(two["items"]) == 2

    unknown = await call(b"type=not_a_kind")
    assert unknown.status_code == 400
    assert _json(unknown)["error"]["code"] == "invalid_type"


async def test_cursor_pagination_walks_every_item_once(
        db, history, files, memories, outputs):
    seeded = await _seed_all(db, history, files, memories, outputs)
    state = _state(history, files, memories, outputs,
                   seeded["byok"], seeded["conversions"], seeded["calendar"], db)

    def call(query):
        request = _request(query)
        request.scope["app"] = SimpleNamespace(state=state)
        return trash_routes.trash_collection(request)

    first = _json(await call(b"limit=3"))
    assert len(first["items"]) == 3 and first["next_cursor"]

    collected = [item["id"] for item in first["items"]]
    cursor = first["next_cursor"]
    while cursor:
        page = _json(await call(f"limit=3&cursor={cursor}".encode("utf-8")))
        collected.extend(item["id"] for item in page["items"])
        assert len(page["items"]) <= 3
        cursor = page["next_cursor"]

    full = _json(await call(b"limit=100"))
    assert len(full["items"]) == len(trash_routes.TRASH_TYPES)
    assert collected == [item["id"] for item in full["items"]]
    assert len(collected) == len(set(collected))

    bad_cursor = await call(b"cursor=not-a-cursor")
    assert bad_cursor.status_code == 400
    assert _json(bad_cursor)["error"]["code"] == "invalid_cursor"
    for bad_limit in (b"limit=0", b"limit=x"):
        response = await call(bad_limit)
        assert response.status_code == 400
        assert _json(response)["error"]["code"] == "invalid_limit"


async def test_files_of_a_trashed_project_still_appear(
        db, history, files, memories, outputs):
    project = await history.create_project(OWNER, "지울 프로젝트", "")
    trashed_file = await files.create_file(OWNER, project.id, "지운 파일.txt", "text/plain", "본문")
    live_file = await files.create_file(OWNER, project.id, "살아 있는 파일.txt", "text/plain", "본문")
    assert await files.trash_file(OWNER, project.id, trashed_file.id) is True
    assert await history.trash_project(OWNER, project.id) is True

    request = _request(b"type=project_file")
    request.scope["app"] = SimpleNamespace(
        state=_state(history, files, memories, outputs))
    body = _json(await trash_routes.trash_collection(request))
    ids = {item["id"] for item in body["items"]}
    assert trashed_file.id in ids
    assert live_file.id not in ids
    row = next(item for item in body["items"] if item["id"] == trashed_file.id)
    assert row["project_id"] == project.id


async def test_expires_at_is_deleted_at_plus_30_days_in_utc(
        db, history, files, memories, outputs):
    file = await files.create_file(OWNER, PROJECT, "오래된 파일.txt", "text/plain", "본문")
    assert await files.trash_file(OWNER, PROJECT, file.id) is True
    _set_deleted(db, "project_files", "id", file.id, "2026-11-10T00:00:00.000Z")

    calendar = FakeCalendarStore(
        appointments={(WS, OWNER): [
            ("apt_tz", "시간대 일정", datetime(2026, 12, 15, 9, 0, tzinfo=timezone(timedelta(hours=9)))),
        ]},
    )
    request = _request(b"type=project_file,calendar_appointment")
    request.scope["app"] = SimpleNamespace(
        state=_state(history, files, memories, outputs, calendar=calendar))
    body = _json(await trash_routes.trash_collection(request))
    rows = {item["type"]: item for item in body["items"]}
    assert rows["project_file"]["deleted_at"] == "2026-11-10T00:00:00.000Z"
    assert rows["project_file"]["expires_at"] == "2026-12-10T00:00:00.000Z"
    assert rows["calendar_appointment"]["deleted_at"] == "2026-12-15T00:00:00.000Z"
    assert rows["calendar_appointment"]["expires_at"] == "2027-01-14T00:00:00.000Z"


async def test_one_failing_kind_reports_partial_and_keeps_the_others(
        db, history, files, memories, outputs):
    seeded = await _seed_all(db, history, files, memories, outputs)
    state = _state(history, files, memories, outputs,
                   FakeByok(fail=True), seeded["conversions"], seeded["calendar"], db)
    request = _request()
    request.scope["app"] = SimpleNamespace(state=state)
    response = await trash_routes.trash_collection(request)
    assert response.status_code == 200
    body = _json(response)
    assert body["partial"] is True
    assert body["failures"] == [{"type": "byok_key", "code": "trash_source_unavailable"}]
    assert {item["type"] for item in body["items"]} == set(trash_routes.TRASH_TYPES) - {"byok_key"}


async def test_a_restored_conversation_leaves_the_list_and_a_live_one_never_enters(
        db, history, files, memories, outputs):
    assert await history.trash_conversation(
        OWNER, TRASHED_CONVERSATION, product_scope=PRODUCT_SCOPE_CHAT) is True

    def call():
        request = _request(b"type=conversation")
        request.scope["app"] = SimpleNamespace(state=_state(history, files, memories, outputs))
        return trash_routes.trash_collection(request)

    before = _json(await call())
    assert [item["id"] for item in before["items"]] == [TRASHED_CONVERSATION]
    assert CONVERSATION not in {item["id"] for item in before["items"]}

    assert await history.restore_conversation(
        OWNER, TRASHED_CONVERSATION, product_scope=PRODUCT_SCOPE_CHAT) is True
    after = _json(await call())
    assert after["items"] == [] and after["partial"] is False


async def test_requires_ready_auth_and_a_signed_in_owner(signed_in):
    signed_in["ready"] = False
    request = _request()
    request.scope["app"] = SimpleNamespace(state=_state())
    unavailable = await trash_routes.trash_collection(request)
    assert unavailable.status_code == 503

    signed_in["ready"] = True
    signed_in["user"] = None
    request = _request()
    request.scope["app"] = SimpleNamespace(state=_state())
    denied = await trash_routes.trash_collection(request)
    assert denied.status_code == 401
