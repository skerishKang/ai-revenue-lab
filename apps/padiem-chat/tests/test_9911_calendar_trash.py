"""#9911: deleting a calendar item moves it to a 30-day trash first.

The store runs against the real migrated D1 schema (migration 179). Route
tests call the real handlers with a signed-in fake identity; no app or server
process is started.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import calendar_routes, native_calendar_adapter, native_calendar_intent
from app.account_deletion import _USER_KEYED_TABLES, _delete_batch
from app.calendar_contracts import (
    AppointmentType,
    CalendarAppointment,
    CalendarContractError,
    CalendarWorkLog,
)
from app.calendar_projection import build_item_detail_projection, build_range_projection
from app.calendar_store import D1CalendarStore, InMemoryCalendarStore
from app.calendar_trash_purge import purge_expired_calendar_items
from app.d1_sqlite import SqliteD1
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
WS = "ws_shared"


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    stamp = "2026-01-01T00:00:00.000Z"
    try:
        for user_id in (OWNER, OTHER):
            connection.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
                "VALUES (?, 'google', ?, ?, ?, ?)",
                (user_id, "subject-" + user_id[-1], f"{user_id[-1]}@example.test", stamp, stamp))
        yield connection
    finally:
        connection.close()


@pytest.fixture
def store(db):
    return D1CalendarStore(SqliteD1(db))


@pytest.fixture(autouse=True)
def authority(monkeypatch, store):
    current = {"user": OWNER}

    async def workspace(_request, _uid):
        return WS

    monkeypatch.setattr(calendar_routes, "_get_calendar_store", lambda _request: store)
    monkeypatch.setattr(calendar_routes, "_require_owner", lambda _request: current["user"])
    monkeypatch.setattr(calendar_routes, "_resolve_memory_workspace", workspace)
    monkeypatch.setattr(native_calendar_adapter, "_require_owner", lambda _request: current["user"])
    monkeypatch.setattr(native_calendar_adapter, "_resolve_memory_workspace", workspace)
    return current


def _request(*, method="GET", path_params=None, query=b"", body=None):
    app = SimpleNamespace(state=SimpleNamespace())
    scope = {
        "type": "http", "method": method, "path": "/api/calendar",
        "path_params": path_params or {}, "headers": [], "query_string": query,
        "app": app,
    }
    if body is None:
        return Request(scope)
    raw = json.dumps(body).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope["headers"] = [(b"content-type", b"application/json")]
    return Request(scope, receive)


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


async def _appointment(store, title="계약 미팅", owner=OWNER, day="2026-12-20"):
    record = CalendarAppointment.create(
        workspace_id=WS, owner_id=owner, appointment_type=AppointmentType.DATE_ONLY,
        title=title, date_val=day,
    )
    return await store.add_appointment(record)


async def _work_log(store, title="업무 기록", owner=OWNER, day="2026-12-20"):
    record = CalendarWorkLog.create(
        workspace_id=WS, owner_id=owner, date_val=day, title=title, content="본문",
    )
    return await store.add_work_log(record)


def _old_stamp(days=31):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


async def test_delete_trashes_hides_and_restore_brings_back(store, db):
    apt = await _appointment(store, "지운 약속")
    log = await _work_log(store, "지운 기록")

    deleted_apt = await calendar_routes.calendar_appointment_manage(
        _request(method="DELETE", path_params={"appointment_id": apt.appointment_id}))
    assert deleted_apt.status_code == 200
    body = _json(deleted_apt)
    assert body["deleted"] is True and body["trashed"] is True
    assert _scalar(db, "SELECT deleted_at FROM padiem_calendar_appointment WHERE id=?",
                   apt.appointment_id)
    assert await store.get_appointment(WS, apt.appointment_id, owner_id=OWNER) is None

    deleted_log = await calendar_routes.calendar_work_log_manage(
        _request(method="DELETE", path_params={"log_id": log.log_id}))
    assert deleted_log.status_code == 200
    assert _json(deleted_log)["trashed"] is True
    assert _scalar(db, "SELECT deleted_at FROM padiem_calendar_work_log WHERE id=?",
                   log.log_id)

    live_apts = await calendar_routes.calendar_appointments_list(_request())
    assert _json(live_apts)["items"] == []
    live_logs = await calendar_routes.calendar_work_logs_list(_request())
    assert _json(live_logs)["items"] == []

    trashed_apts = await calendar_routes.calendar_appointments_list(
        _request(query=b"trashed=1"))
    trashed_apt_items = _json(trashed_apts)["items"]
    assert [item["calendar_item_id"] for item in trashed_apt_items] == [
        f"item_apt_{apt.appointment_id}"
    ]
    assert trashed_apt_items[0]["deleted_at"]
    trashed_logs = await calendar_routes.calendar_work_logs_list(
        _request(query=b"trashed=1"))
    assert [item["calendar_item_id"] for item in _json(trashed_logs)["items"]] == [
        f"item_log_{log.log_id}"
    ]

    restored = await calendar_routes.calendar_appointment_restore(
        _request(method="POST", path_params={"appointment_id": apt.appointment_id}))
    assert restored.status_code == 200
    assert _json(restored)["restored"] is True
    assert _json(restored)["appointment"]["title"] == "지운 약속"
    restored_log = await calendar_routes.calendar_work_log_restore(
        _request(method="POST", path_params={"log_id": log.log_id}))
    assert restored_log.status_code == 200
    assert _json(restored_log)["restored"] is True

    assert await store.get_appointment(WS, apt.appointment_id, owner_id=OWNER) is not None
    assert await store.get_work_log(WS, log.log_id, owner_id=OWNER) is not None
    again = await calendar_routes.calendar_appointment_restore(
        _request(method="POST", path_params={"appointment_id": apt.appointment_id}))
    assert again.status_code == 404


async def test_trashed_items_leave_card_search_and_chat_summary(store):
    kept = await _appointment(store, "남는 일정")
    gone = await _appointment(store, "지운 약속")
    gone_log = await _work_log(store, "지운 기록")
    assert await store.trash_appointment(WS, OWNER, gone.appointment_id) is True
    assert await store.trash_work_log(WS, OWNER, gone_log.log_id) is True

    projection = await build_range_projection(
        workspace_id=WS, start_date=date(2026, 12, 20), end_date=date(2026, 12, 20),
        tz_name="Asia/Seoul", calendar_store=store, user_id=OWNER,
    )
    titles = [item["title"] for item in projection["items"]]
    assert titles == ["남는 일정"]
    assert kept.title in titles and gone.title not in titles and gone_log.title not in titles

    with pytest.raises(CalendarContractError) as exc:
        await build_item_detail_projection(
            calendar_item_id=f"item_apt_{gone.appointment_id}", workspace_id=WS,
            tz_name="Asia/Seoul", calendar_store=store, user_id=OWNER,
        )
    assert exc.value.code == "calendar_item_not_found"

    chat = await native_calendar_intent.try_native_calendar_chat(
        _request(), store, OWNER,
        [{"role": "user", "content": "2026-12-20 일정 보여줘"}],
        timezone_name="Asia/Seoul", turn_key="trash-check",
    )
    assert chat is not None
    assert "남는 일정" in chat["answer"]
    assert "지운 약속" not in chat["answer"]


async def test_other_owner_cannot_delete_restore_or_permanently_delete(store, authority):
    apt = await _appointment(store, "내 일정")
    log = await _work_log(store, "내 기록")
    authority["user"] = OTHER
    assert (await calendar_routes.calendar_appointment_manage(
        _request(method="DELETE", path_params={"appointment_id": apt.appointment_id}))).status_code == 404
    assert (await calendar_routes.calendar_work_log_manage(
        _request(method="DELETE", path_params={"log_id": log.log_id}))).status_code == 404
    assert await store.trash_appointment(WS, OTHER, apt.appointment_id) is False
    assert await store.trash_work_log(WS, OTHER, log.log_id) is False

    authority["user"] = OWNER
    assert await store.trash_appointment(WS, OWNER, apt.appointment_id) is True
    assert await store.trash_work_log(WS, OWNER, log.log_id) is True
    authority["user"] = OTHER
    assert (await calendar_routes.calendar_appointment_restore(
        _request(method="POST", path_params={"appointment_id": apt.appointment_id}))).status_code == 404
    assert (await calendar_routes.calendar_work_log_restore(
        _request(method="POST", path_params={"log_id": log.log_id}))).status_code == 404
    assert (await calendar_routes.calendar_appointment_permanent_delete(
        _request(method="DELETE", path_params={"appointment_id": apt.appointment_id},
                 body={"name": "내 일정"}))).status_code == 404
    assert await store.restore_appointment(WS, OTHER, apt.appointment_id) is False
    assert await store.purge_work_log(WS, OTHER, log.log_id) is False
    assert await store.get_trashed_appointment(WS, apt.appointment_id, owner_id=OWNER) is not None


async def test_permanent_delete_requires_title_and_claim_refuses_restore(store, db, authority):
    apt = await _appointment(store, "영구 삭제 일정")
    log = await _work_log(store, "영구 삭제 기록")
    assert await store.trash_appointment(WS, OWNER, apt.appointment_id) is True
    assert await store.trash_work_log(WS, OWNER, log.log_id) is True

    wrong = await calendar_routes.calendar_appointment_permanent_delete(
        _request(method="DELETE", path_params={"appointment_id": apt.appointment_id},
                 body={"name": "다른 이름"}))
    assert wrong.status_code == 400
    assert _json(wrong)["error"]["code"] == "appointment_name_confirmation_failed"
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_appointment WHERE id=?",
                   apt.appointment_id) == 1

    purged = await calendar_routes.calendar_appointment_permanent_delete(
        _request(method="DELETE", path_params={"appointment_id": apt.appointment_id},
                 body={"name": "영구 삭제 일정"}))
    assert purged.status_code == 200
    assert _json(purged)["purged"] is True
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_appointment WHERE id=?",
                   apt.appointment_id) == 0

    wrong_log = await calendar_routes.calendar_work_log_permanent_delete(
        _request(method="DELETE", path_params={"log_id": log.log_id},
                 body={"name": "틀린 이름"}))
    assert wrong_log.status_code == 400
    assert await store.mark_work_log_purging(WS, OWNER, log.log_id) is True
    assert (await calendar_routes.calendar_work_log_restore(
        _request(method="POST", path_params={"log_id": log.log_id}))).status_code == 409
    assert (await calendar_routes.calendar_work_log_permanent_delete(
        _request(method="DELETE", path_params={"log_id": log.log_id},
                 body={"name": "영구 삭제 기록"}))).status_code == 409
    assert await store.unmark_work_log_purging(WS, OWNER, log.log_id) is True
    purged_log = await calendar_routes.calendar_work_log_permanent_delete(
        _request(method="DELETE", path_params={"log_id": log.log_id},
                 body={"name": "영구 삭제 기록"}))
    assert purged_log.status_code == 200
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_work_log WHERE id=?",
                   log.log_id) == 0


async def test_trashed_item_completion_is_refused(store, db):
    apt = await _appointment(store, "완료 금지 일정")
    log = await _work_log(store, "완료 금지 기록")
    assert await store.trash_appointment(WS, OWNER, apt.appointment_id) is True
    assert await store.trash_work_log(WS, OWNER, log.log_id) is True

    apt_done = await calendar_routes.calendar_appointment_completion(
        _request(method="POST", path_params={"appointment_id": apt.appointment_id},
                 body={"completed": True}))
    log_done = await calendar_routes.calendar_work_log_completion(
        _request(method="POST", path_params={"log_id": log.log_id},
                 body={"completed": True}))
    assert apt_done.status_code == 404
    assert log_done.status_code == 404
    assert await store.set_appointment_completed(
        WS, OWNER, apt.appointment_id, datetime.now(timezone.utc),
        now=datetime.now(timezone.utc)) is None
    assert _scalar(db, "SELECT completed_at FROM padiem_calendar_appointment WHERE id=?",
                   apt.appointment_id) is None
    assert _scalar(db, "SELECT completed_at FROM padiem_calendar_work_log WHERE id=?",
                   log.log_id) is None


async def test_expired_calendar_trash_is_purged_and_fresh_kept(store, db):
    old_apt = await _appointment(store, "오래된 일정")
    old_log = await _work_log(store, "오래된 기록")
    fresh = await _appointment(store, "최근 일정")
    for record, kind in ((old_apt, "appointment"), (old_log, "work_log"), (fresh, "appointment")):
        if kind == "appointment":
            assert await store.trash_appointment(WS, OWNER, record.appointment_id) is True
        else:
            assert await store.trash_work_log(WS, OWNER, record.log_id) is True
    db.execute("UPDATE padiem_calendar_appointment SET deleted_at=? WHERE id=?",
               (_old_stamp(), old_apt.appointment_id))
    db.execute("UPDATE padiem_calendar_work_log SET deleted_at=? WHERE id=?",
               (_old_stamp(), old_log.log_id))

    expired = await calendar_routes.calendar_appointment_restore(
        _request(method="POST", path_params={"appointment_id": old_apt.appointment_id}))
    assert expired.status_code == 409
    assert _json(expired)["error"]["code"] == "appointment_trash_expired"

    counts = await purge_expired_calendar_items(SqliteD1(db))
    assert counts == {"calendar_items": 2, "failed_keys": 0}
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_appointment WHERE id=?",
                   old_apt.appointment_id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_work_log WHERE id=?",
                   old_log.log_id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_appointment WHERE id=?",
                   fresh.appointment_id) == 1


async def test_account_deletion_removes_trashed_calendar_rows(store, db):
    owners = dict((table, where) for table, where in _USER_KEYED_TABLES)
    assert owners.get("padiem_calendar_appointment") == "owner_id = ?"
    assert owners.get("padiem_calendar_work_log") == "owner_id = ?"
    mine = await _appointment(store, "내 휴지통 일정")
    other = await _appointment(store, "남의 일정", owner=OTHER)
    assert await store.trash_appointment(WS, OWNER, mine.appointment_id) is True
    assert await store.trash_appointment(WS, OTHER, other.appointment_id) is True

    for statement in _delete_batch(SqliteD1(db), OWNER, include_pc_queue_data=False):
        await statement.run()

    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_appointment WHERE id=?",
                   mine.appointment_id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_appointment WHERE id=?",
                   other.appointment_id) == 1


async def test_store_without_trash_methods_answers_503_and_never_hard_deletes(
    store, db, monkeypatch
):
    apt = await _appointment(store, "남을 일정")
    log = await _work_log(store, "남을 기록")
    hard_deleted = []

    class LegacyStore:
        """A store that still offers the pre-#9911 hard delete and no trash move."""

        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            if name in ("delete_appointment", "delete_work_log"):
                async def _record(*args):
                    hard_deleted.append((name, args))
                return _record
            if name in ("trash_appointment", "trash_work_log"):
                raise AttributeError(name)
            return getattr(self._inner, name)

    monkeypatch.setattr(calendar_routes, "_get_calendar_store", lambda _request: LegacyStore(store))

    apt_response = await calendar_routes.calendar_appointment_manage(
        _request(method="DELETE", path_params={"appointment_id": apt.appointment_id}))
    assert apt_response.status_code == 503
    assert _json(apt_response)["error"]["code"] == "calendar_trash_unavailable"
    log_response = await calendar_routes.calendar_work_log_manage(
        _request(method="DELETE", path_params={"log_id": log.log_id}))
    assert log_response.status_code == 503
    assert _json(log_response)["error"]["code"] == "calendar_trash_unavailable"

    assert hard_deleted == []
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_appointment WHERE id=?",
                   apt.appointment_id) == 1
    assert _scalar(db, "SELECT deleted_at FROM padiem_calendar_appointment WHERE id=?",
                   apt.appointment_id) is None
    assert _scalar(db, "SELECT COUNT(*) FROM padiem_calendar_work_log WHERE id=?",
                   log.log_id) == 1
    assert _scalar(db, "SELECT deleted_at FROM padiem_calendar_work_log WHERE id=?",
                   log.log_id) is None


async def test_in_memory_store_parity_for_trash_restore_and_purge():
    store = InMemoryCalendarStore()
    apt = await _appointment(store, "메모리 일정", day="2026-12-20")
    log = await _work_log(store, "메모리 기록", day="2026-12-20")
    assert await store.trash_appointment(WS, OWNER, apt.appointment_id) is True
    assert await store.trash_work_log(WS, OWNER, log.log_id) is True
    assert await store.get_appointment(WS, apt.appointment_id, owner_id=OWNER) is None
    assert await store.list_appointments(WS, owner_id=OWNER) == ()
    assert [item.appointment_id for item in await store.list_trashed_appointments(
        WS, owner_id=OWNER)] == [apt.appointment_id]
    assert await store.restore_appointment(WS, OWNER, apt.appointment_id) is True
    assert await store.get_appointment(WS, apt.appointment_id, owner_id=OWNER) is not None
    assert await store.mark_work_log_purging(WS, OWNER, log.log_id) is True
    assert await store.restore_work_log(WS, OWNER, log.log_id) is False
    assert await store.unmark_work_log_purging(WS, OWNER, log.log_id) is True
    assert await store.purge_work_log(WS, OWNER, log.log_id) is True
    assert await store.get_trashed_work_log(WS, log.log_id, owner_id=OWNER) is None
