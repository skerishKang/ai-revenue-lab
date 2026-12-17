"""GET /api/trash and every kind's ?trashed=1 list on the shared (deleted_at, id) cursor.

Every kind runs on its real migrated store. Each kind is seeded past its own
store page bound, with every three rows sharing one deletion time, so a walk
crosses store pages, list pages and same-time groups at once.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import conversation_routes, project_routes, trash_routes
from app.account_skill_store import AccountSkillStore
from app.approved_memory import MAX_APPROVED_MEMORIES, D1ApprovedMemoryStore
from app.byok_credentials import CUSTOM_PROVIDERS, D1CustomProviderCredentialStore
from app.calendar_contracts import MAX_CALENDAR_LIST_LIMIT
from app.calendar_store import D1CalendarStore
from app.claw_meeting_store import D1ClawMeetingStore
from app.d1_sqlite import SqliteD1
from app.document_convert_store import MAX_DOCUMENT_JOBS_PAGE, D1DocumentConvertStore
from app.document_convert_trash import Target
from app.history import MAX_PROJECTS, PRODUCT_SCOPE_CHAT, D1HistoryStore
from app.project_files import MAX_OWNER_FILES_PAGE, D1ProjectFileStore
from app.saved_outputs import MAX_OUTPUT_LIST, D1SavedOutputStore
from app.trash_cursor import trash_after
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
PROJECT = "proj_" + "c" * 32
OTHER_PROJECT = "proj_" + "d" * 32
WS = "ws_trash"
STAMP = "2026-12-01T00:00:00.000Z"
BASE = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)
CONVERSATION_PAGE = 50  # the conversation trash store's own page bound
MEETING_PAGE = 50  # the meeting store's own page bound

# How many owner rows each kind gets: past its store's page bound.
PAST_BOUND = {
    "project": MAX_PROJECTS + 3,
    "project_file": MAX_OWNER_FILES_PAGE + 3,
    "approved_memory": MAX_APPROVED_MEMORIES + 3,
    # One row per provider is the store's own bound; the other owner keeps the last two.
    "byok_key": len(CUSTOM_PROVIDERS) - 2,
    "document_convert_job": MAX_DOCUMENT_JOBS_PAGE + 3,
    "document_convert_item": MAX_DOCUMENT_JOBS_PAGE + 3,
    "calendar_appointment": MAX_CALENDAR_LIST_LIMIT + 3,
    "calendar_work_log": MAX_CALENDAR_LIST_LIMIT + 3,
    "saved_output": MAX_OUTPUT_LIST + 3,
    "conversation": CONVERSATION_PAGE + 3,
    "meeting_record": MEETING_PAGE + 3,
    "account_skill": MAX_OUTPUT_LIST + 3,
}


def _iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _stamp(index):
    """Every three rows share one deletion time, newest first."""
    return _iso(BASE - timedelta(minutes=index // 3))


def _hex(prefix, owner, index):
    return prefix + owner[-1] + f"{index:031x}"


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    try:
        for user_id in (OWNER, OTHER):
            connection.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
                "VALUES (?, 'google', ?, ?, ?, ?)",
                (user_id, "subject-" + user_id[-1], f"{user_id[-1]}@example.test", STAMP, STAMP))
        for project_id, owner in ((PROJECT, OWNER), (OTHER_PROJECT, OTHER)):
            connection.execute(
                "INSERT INTO projects (id, user_id, name, created_at, updated_at) VALUES (?,?,?,?,?)",
                (project_id, owner, "프로젝트 " + project_id[-1], STAMP, STAMP))
        yield connection
    finally:
        connection.close()


@pytest.fixture
def stores(db):
    d1 = SqliteD1(db)
    return SimpleNamespace(
        history_store=D1HistoryStore(d1),
        project_file_store=D1ProjectFileStore(d1),
        approved_memory_store=D1ApprovedMemoryStore(d1),
        saved_output_store=D1SavedOutputStore(d1),
        custom_credential_store=D1CustomProviderCredentialStore(d1, key_secret="k" * 64),
        document_convert_store=D1DocumentConvertStore(d1),
        calendar_store=D1CalendarStore(d1),
        claw_meeting_store=D1ClawMeetingStore(d1),
        account_data_db=d1,
    )


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    async def workspace(_request, _uid):
        return WS

    for module in (trash_routes, conversation_routes, project_routes):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(trash_routes, "_resolve_memory_workspace", workspace)


def _set_deleted(db, table, key, row_id, deleted_at):
    db.execute(f"UPDATE {table} SET deleted_at=? WHERE {key}=?", (deleted_at, row_id))


async def _seed(db, stores, kind, owner, count):
    """Trash ``count`` rows of one kind for one owner; return [(deleted_at, id)]."""
    rows = []
    for index in range(count):
        deleted_at = _stamp(index)
        if kind == "project":
            row_id = _hex("proj_", owner, index + 1)
            db.execute("INSERT INTO projects (id, user_id, name, created_at, updated_at, deleted_at) "
                       "VALUES (?,?,?,?,?,?)", (row_id, owner, f"지운 프로젝트 {index}", STAMP, STAMP, deleted_at))
        elif kind == "project_file":
            project = PROJECT if owner == OWNER else OTHER_PROJECT
            record = await stores.project_file_store.create_file(
                owner, project, f"파일 {index}.txt", "text/plain", "본문")
            row_id = record.id
            _set_deleted(db, "project_files", "id", row_id, deleted_at)
        elif kind == "approved_memory":
            from app.approved_memory import canonicalize_proposal
            proposal = canonicalize_proposal({"type": "organization_candidate", "name": f"메모 {index}",
                                              "note": "본문", "source_channel": "web"})
            created = await stores.approved_memory_store.approve_memory(
                user_id=owner, workspace_id=WS, proposal=proposal)
            row_id = created["memory_id"]
            _set_deleted(db, "claw_approved_memory", "id", row_id, deleted_at)
        elif kind == "byok_key":
            providers = sorted(CUSTOM_PROVIDERS)
            row_id = providers[index] if owner == OWNER else providers[-1 - index]
            db.execute("INSERT INTO chat_custom_provider_credentials (user_id, provider_id, key_last4, "
                       "sealed_credential, created_at, updated_at, deleted_at) VALUES (?,?,?,?,?,?,?)",
                       (owner, row_id, "ab12", "sealed", 1, 1, deleted_at))
        elif kind == "document_convert_job":
            row_id = _hex("job_", owner, index + 1)
            db.execute("INSERT INTO document_convert_jobs (id, user_id, mode, status, item_count, created_at, "
                       "updated_at, deleted_at) VALUES (?,?,'fast','done',0,?,?,?)",
                       (row_id, owner, STAMP, STAMP, deleted_at))
        elif kind == "document_convert_item":
            parent = _hex("job_", owner, 0)
            db.execute("INSERT OR IGNORE INTO document_convert_jobs (id, user_id, mode, status, item_count, "
                       "created_at, updated_at) VALUES (?,?,'fast','done',0,?,?)", (parent, owner, STAMP, STAMP))
            row_id = _hex("itm_", owner, index + 1)
            db.execute("INSERT INTO document_convert_items (id, job_id, user_id, name, status, original_key, "
                       "created_at, updated_at, deleted_at) VALUES (?,?,?,?,'failed','k',?,?,?)",
                       (row_id, parent, owner, f"문서 {index}.pdf", STAMP, STAMP, deleted_at))
        elif kind == "calendar_appointment":
            row_id = _hex("apt_", owner, index + 1)
            db.execute("INSERT INTO padiem_calendar_appointment (id, workspace_id, owner_id, appointment_type, "
                       "title, date, created_at, updated_at, deleted_at) VALUES (?,?,?,'date_only',?,?,?,?,?)",
                       (row_id, WS, owner, f"일정 {index}", "2026-12-01", STAMP, STAMP, deleted_at))
        elif kind == "calendar_work_log":
            row_id = _hex("log_", owner, index + 1)
            db.execute("INSERT INTO padiem_calendar_work_log (id, workspace_id, owner_id, date, title, "
                       "created_at, updated_at, deleted_at) VALUES (?,?,?,?,?,?,?,?)",
                       (row_id, WS, owner, "2026-12-01", f"기록 {index}", STAMP, STAMP, deleted_at))
        elif kind == "saved_output":
            project = PROJECT if owner == OWNER else OTHER_PROJECT
            saved = await stores.saved_output_store.create_output(owner, f"답변 {index}", "본문", None, project)
            row_id = saved.id
            _set_deleted(db, "saved_outputs", "id", row_id, deleted_at)
        elif kind == "conversation":
            row_id = _hex("chat_", owner, index + 1)
            db.execute("INSERT INTO conversations (id, user_id, title, created_at, updated_at, deleted_at) "
                       "VALUES (?,?,?,?,?,?)", (row_id, owner, f"대화 {index}", STAMP, STAMP, deleted_at))
        elif kind == "meeting_record":
            row_id = "mtg_" + _hex("", owner, index + 1)
            db.execute("INSERT INTO claw_meetings (meeting_ref, user_id, workspace_id, title, mode, status, "
                       "started_at, ended_at, created_at, updated_at, deleted_at) "
                       "VALUES (?,?,?,?,'record','ended',?,?,?,?,?)",
                       (row_id, owner, WS, f"회의 {index}", STAMP, STAMP, STAMP, STAMP, deleted_at))
        elif kind == "account_skill":
            row_id = "skl_" + _hex("", owner, index + 1)
            db.execute("INSERT INTO claw_account_skills (id, user_id, current_version, enabled, created_at, "
                       "updated_at, deleted_at) VALUES (?,?,1,1,?,?,?)", (row_id, owner, STAMP, STAMP, deleted_at))
            db.execute("INSERT INTO claw_account_skill_versions (id, skill_id, user_id, version, name, description, "
                       "steps_json, source_conversation_id, source_run_id, approved_at, approval_receipt_ref, "
                       "approval_digest) VALUES (?,?,?,1,?,'설명','[]','chat_src','run_src',?,?,'digest')",
                       ("skv_" + row_id[4:], row_id, owner, f"스킬 {index}", STAMP, "skp_" + row_id[4:]))
        else:
            raise AssertionError(kind)
        rows.append((deleted_at, row_id))
    return rows


def _request(stores, query=b"", path="/api/trash"):
    scope = {
        "type": "http", "method": "GET", "path": path, "path_params": {},
        "headers": [], "query_string": query, "app": SimpleNamespace(state=stores),
    }
    return Request(scope)


def _json(response):
    return json.loads(response.body.decode("utf-8"))


async def _walk(stores, query, limit):
    """Read GET /api/trash to the end; return every item and every page size."""
    items, sizes, cursor = [], [], None
    while True:
        tail = f"&cursor={cursor}" if cursor else ""
        response = await trash_routes.trash_collection(
            _request(stores, f"{query}&limit={limit}{tail}".encode("utf-8")))
        assert response.status_code == 200
        body = _json(response)
        assert body["partial"] is False, body["failures"]
        items.extend(body["items"])
        sizes.append(len(body["items"]))
        cursor = body["next_cursor"]
        if not cursor:
            return items, sizes


@pytest.mark.parametrize("kind", trash_routes.TRASH_TYPES)
async def test_each_kind_past_its_store_bound_walks_every_own_row_once_in_order(db, stores, kind):
    own = await _seed(db, stores, kind, OWNER, PAST_BOUND[kind])
    others = await _seed(db, stores, kind, OTHER, 2)
    expected = [row_id for _, row_id in sorted(own, reverse=True)]

    # A list page larger than some store pages (refills) and a small one that
    # cuts through the same-time groups.
    for limit in (trash_routes.TRASH_MAX_PAGE, 7):
        items, sizes = await _walk(stores, f"type={kind}", limit)
        ids = [item["id"] for item in items]
        assert ids == expected
        assert len(set(ids)) == len(ids)
        assert not {row_id for _, row_id in others} & set(ids)
        assert all(item["type"] == kind for item in items)
        assert all(size == limit for size in sizes[:-1])


async def test_all_kinds_merge_in_one_fixed_order_with_same_time_ties(db, stores):
    seeded = {}
    for kind in trash_routes.TRASH_TYPES:
        seeded[kind] = await _seed(db, stores, kind, OWNER, 4)
        await _seed(db, stores, kind, OTHER, 1)
    # Every kind deletes its rows at the same few moments: ties break on
    # (type, id), newest first, and never move between page sizes.
    expected = sorted(
        ((deleted_at, kind, row_id) for kind, rows in seeded.items() for deleted_at, row_id in rows),
        reverse=True,
    )
    one_by_one, _ = await _walk(stores, "type=all", 1)
    by_seven, _ = await _walk(stores, "type=all", 7)
    whole, sizes = await _walk(stores, "type=all", trash_routes.TRASH_MAX_PAGE)
    assert sizes == [len(expected)]
    for items in (one_by_one, by_seven, whole):
        assert [(item["deleted_at"], item["type"], item["id"]) for item in items] == expected
    first = _json(await trash_routes.trash_collection(_request(stores, b"type=all&limit=5")))
    again = _json(await trash_routes.trash_collection(_request(stores, b"type=all&limit=5")))
    assert first == again


async def test_restored_rows_leave_the_list_and_the_cursor_skips_nothing(db, stores):
    seeded = {kind: await _seed(db, stores, kind, OWNER, 3) for kind in trash_routes.TRASH_TYPES}
    first = _json(await trash_routes.trash_collection(_request(stores, b"limit=4")))
    shown = [item["id"] for item in first["items"]]

    restored = {}
    for kind, rows in seeded.items():
        row_id = rows[1][1]
        restored[kind] = row_id
        if kind == "project":
            assert await stores.history_store.restore_project(OWNER, row_id) is True
        elif kind == "project_file":
            assert await stores.project_file_store.restore_file(OWNER, PROJECT, row_id) is True
        elif kind == "approved_memory":
            assert await stores.approved_memory_store.restore_approved_memory(
                user_id=OWNER, workspace_id=WS, memory_id=row_id) is True
        elif kind == "byok_key":
            assert await stores.custom_credential_store.restore(OWNER, row_id) is True
        elif kind in ("document_convert_job", "document_convert_item"):
            target = Target.JOB if kind == "document_convert_job" else Target.ITEM
            assert await stores.document_convert_store.trash.restore(target, OWNER, row_id)
        elif kind == "calendar_appointment":
            assert await stores.calendar_store.restore_appointment(WS, OWNER, row_id) is True
        elif kind == "calendar_work_log":
            assert await stores.calendar_store.restore_work_log(WS, OWNER, row_id) is True
        elif kind == "saved_output":
            assert await stores.saved_output_store.restore_output(OWNER, row_id) is True
        elif kind == "conversation":
            assert await stores.history_store.restore_conversation(
                OWNER, row_id, product_scope=PRODUCT_SCOPE_CHAT) is True
        elif kind == "meeting_record":
            assert await stores.claw_meeting_store.restore(
                owner_id=OWNER, workspace_id=WS, meeting_ref=row_id) is True
        elif kind == "account_skill":
            assert await AccountSkillStore(stores.account_data_db).restore(OWNER, row_id) is True

    rest, _ = await _walk(stores, "type=all", 4)
    cursor = first["next_cursor"]
    tail, _ = [], None
    while cursor:
        page = _json(await trash_routes.trash_collection(
            _request(stores, f"limit=4&cursor={cursor}".encode("utf-8"))))
        tail.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]

    remaining = {row_id for rows in seeded.values() for _, row_id in rows} - set(restored.values())
    assert {item["id"] for item in rest} == remaining
    assert not set(restored.values()) & {item["id"] for item in rest}
    # Rows already shown stay shown once; every other row still comes once.
    continued = shown + tail
    assert len(set(continued)) == len(continued)
    assert remaining <= set(continued)


def _kind_cursor(token, kind):
    data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    return data[kind]


async def test_a_kinds_trashed_list_takes_the_same_cursor_as_the_combined_list(db, stores):
    own = await _seed(db, stores, "conversation", OWNER, CONVERSATION_PAGE + 3)
    await _seed(db, stores, "conversation", OTHER, 2)
    expected = [row_id for _, row_id in sorted(own, reverse=True)]

    # ?trashed=1 pages on its store's own bound and hands back next_cursor.
    walked, cursor = [], None
    while True:
        query = "trashed=1" + (f"&cursor={cursor}" if cursor else "")
        body = _json(await conversation_routes.api_conversations(
            _request(stores, query.encode("utf-8"), "/api/conversations")))
        walked.extend(row["id"] for row in body["conversations"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert walked == expected

    # The combined list's cursor carries exactly that kind cursor.
    first = _json(await trash_routes.trash_collection(_request(stores, b"type=conversation&limit=5")))
    token = _kind_cursor(first["next_cursor"], "conversation")
    assert trash_after(token) == (own_sorted := sorted(own, reverse=True))[4]
    body = _json(await conversation_routes.api_conversations(
        _request(stores, f"trashed=1&cursor={token}".encode("utf-8"), "/api/conversations")))
    assert [row["id"] for row in body["conversations"]][:5] == [row_id for _, row_id in own_sorted[5:10]]

    bad = await conversation_routes.api_conversations(
        _request(stores, b"trashed=1&cursor=not-a-cursor", "/api/conversations"))
    assert bad.status_code == 400
    assert _json(bad)["error"]["code"] == "invalid_cursor"


async def test_trashed_projects_keep_the_whole_list_unless_a_page_is_asked_for(db, stores):
    own = await _seed(db, stores, "project", OWNER, MAX_PROJECTS + 3)
    expected = [row_id for _, row_id in sorted(own, reverse=True)]

    whole = _json(await project_routes.projects_collection(
        _request(stores, b"trashed=1", "/api/projects")))
    assert [row["id"] for row in whole["projects"]] == expected
    assert whole["next_cursor"] is None

    walked, cursor = [], None
    while True:
        query = "trashed=1&limit=20" + (f"&cursor={cursor}" if cursor else "")
        body = _json(await project_routes.projects_collection(
            _request(stores, query.encode("utf-8"), "/api/projects")))
        assert len(body["projects"]) <= 20
        walked.extend(row["id"] for row in body["projects"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert walked == expected


async def test_a_bad_combined_cursor_is_refused(stores):
    for token in (b"not-a-cursor", base64.urlsafe_b64encode(b'{"nope":"x"}').rstrip(b"="),
                  base64.urlsafe_b64encode(b'["2026-12-01T00:00:00.000Z","project","x"]').rstrip(b"=")):
        response = await trash_routes.trash_collection(_request(stores, b"cursor=" + token))
        assert response.status_code == 400
        assert _json(response)["error"]["code"] == "invalid_cursor"
