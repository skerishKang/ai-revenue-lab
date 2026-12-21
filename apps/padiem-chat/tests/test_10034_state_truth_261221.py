"""#10034 30차: 실패 턴 표시·PC 브라우저 실행 상태·러브트리 탈퇴 응답이 거짓으로 남지 않게.

- 실패 턴 상태/부분 답 갱신은 한 번 다시 시도하고, 끝내 실패하면 한 줄 기록한다.
  레거시 두 단계 부분 답 저장에서 상태를 못 찍으면 잘린 답을 완성으로 두지 않고
  실패 문구로 바꾼다. 갱신 실패는 저장 안내를 싣는다.
- PC 브라우저 명령 뒤 run 상태 "running" 기록은 한 번 다시 시도하고, 끝내 실패하면
  기록한다. 이미 디스패치한 명령의 응답 모양·상태 코드는 그대로다.
- 러브트리 삭제 응답은 계약 모양(신규 삭제·이미 삭제됨)만 성공으로 보고, 모르는
  모양은 기존처럼 503 재시도 안내와 기록을 남긴다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import account_deletion as ad
from app import chat_failed_turn as ft
from app import claw_pc_browser_routes as br
from app.chat_failed_turn import (
    COPY_GENERIC,
    COPY_INTERRUPTED,
    SAVE_FAILED_NOTICE_TEXTS,
    TurnSaveGuard,
    save_failed_exchange,
    save_partial_exchange,
)
from _support.swallowed_failure_evidence import BODY, only_entry, records, request_stub, returns

USER = "usr_" + "a" * 32
CHAT_ID = "chat_" + "a" * 32
DEVICE = "pc_" + "a" * 32
SUBJECT = "sub_" + "a" * 16


class _WriteStore:
    def __init__(self, *, failures=0):
        self.failures = failures
        self.calls = []

    async def _first(self, sql, conversation_id):
        self.calls.append(("first", sql, conversation_id))
        return {"id": "msg_1"}

    async def _run(self, sql, *params):
        self.calls.append(("run", sql, params))
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError(BODY)


async def test_mark_status_success_is_unchanged(caplog):
    store = _WriteStore()
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        ok = await ft._mark_last_assistant_status(store, CHAT_ID, "failed")
    assert ok is True
    assert [call[0] for call in store.calls] == ["first", "run"]
    assert store.calls[1][2] == ("failed", "msg_1", CHAT_ID)
    assert records(caplog, log) == []


async def test_mark_status_first_failure_retries_and_succeeds(caplog):
    store = _WriteStore(failures=1)
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        ok = await ft._mark_last_assistant_status(store, CHAT_ID, "failed")
    assert ok is True
    assert [call[0] for call in store.calls] == ["first", "run", "first", "run"]
    assert records(caplog, log) == []


async def test_mark_status_two_failures_log_once_and_return_false(caplog):
    store = _WriteStore(failures=2)
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        ok = await ft._mark_last_assistant_status(store, CHAT_ID, "failed")
    assert ok is False
    assert len(store.calls) == 4
    only_entry(caplog, log, event="chat_failed_turn",
               stage="mark_last_assistant_status", exception="RuntimeError")


async def test_refresh_partial_success_and_retry_are_unchanged(caplog):
    log = ft._LOG.name
    plain = _WriteStore()
    with caplog.at_level(logging.WARNING, logger=log):
        assert await ft._refresh_last_partial(plain, CHAT_ID, "part") is True
    assert plain.calls[1][2] == ("part", "msg_1", CHAT_ID)
    assert records(caplog, log) == []

    flaky = _WriteStore(failures=1)
    with caplog.at_level(logging.WARNING, logger=log):
        assert await ft._refresh_last_partial(flaky, CHAT_ID, "part") is True
    assert len(flaky.calls) == 4
    assert records(caplog, log) == []


async def test_refresh_partial_two_failures_log_once_and_return_false(caplog):
    store = _WriteStore(failures=2)
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        ok = await ft._refresh_last_partial(store, CHAT_ID, "part")
    assert ok is False
    assert len(store.calls) == 4
    only_entry(caplog, log, event="chat_failed_turn",
               stage="refresh_last_partial", exception="RuntimeError")


class _LegacyStore:
    def __init__(self):
        self.status_calls = 0
        self.content_updates = []

    async def append_exchange(self, user_id, conversation_id, user_text, assistant_text,
                              project_id=None, *, product_scope):
        return conversation_id or CHAT_ID

    async def _first(self, sql, conversation_id):
        return {"id": "msg_legacy"}

    async def _run(self, sql, *params):
        if sql.startswith("UPDATE messages SET status="):
            self.status_calls += 1
            raise RuntimeError(BODY)
        self.content_updates.append(params)


async def test_legacy_partial_mark_failure_never_stays_a_complete_answer(caplog):
    store = _LegacyStore()
    sink: dict[str, bool] = {}
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        saved = await save_partial_exchange(
            store, USER, None, "질문", "잘린 답", failure_sink=sink,
        )
    assert saved == CHAT_ID
    assert store.status_calls == 2
    assert store.content_updates == [(COPY_INTERRUPTED, "msg_legacy", CHAT_ID)]
    assert sink == {"failed": True}
    only_entry(caplog, log, event="chat_failed_turn",
               stage="mark_last_assistant_status", exception="RuntimeError")


async def test_legacy_partial_mark_success_is_unchanged(caplog):
    class WorkingLegacyStore(_LegacyStore):
        async def _run(self, sql, *params):
            if sql.startswith("UPDATE messages SET status="):
                self.status_calls += 1
                return
            self.content_updates.append(params)

    store = WorkingLegacyStore()
    sink: dict[str, bool] = {}
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        saved = await save_partial_exchange(
            store, USER, None, "질문", "잘린 답", failure_sink=sink,
        )
    assert saved == CHAT_ID
    assert store.status_calls == 1
    assert store.content_updates == []
    assert sink == {}
    assert records(caplog, log) == []


async def test_failed_turn_status_failure_still_returns_saved_failure_copy(caplog):
    class FailedStore(_LegacyStore):
        async def _run(self, sql, *params):
            self.status_calls += 1
            raise RuntimeError(BODY)

    store = FailedStore()
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        saved = await save_failed_exchange(store, USER, None, "질문", COPY_GENERIC)
    assert saved == CHAT_ID
    assert store.status_calls == 2
    only_entry(caplog, log, event="chat_failed_turn",
               stage="mark_last_assistant_status", exception="RuntimeError")


async def test_guard_partial_refresh_failure_carries_save_notice(caplog):
    class ExistingPartialStore:
        async def get_conversation(self, user_id, conversation_id, **kwargs):
            return {"messages": [
                {"role": "user", "content": "질문"},
                {"role": "assistant", "content": "예전 부분 답", "status": "partial"},
            ]}

        async def append_exchange(self, *args, **kwargs):
            raise AssertionError("existing partial turn must be refreshed, not appended")

        async def _first(self, sql, conversation_id):
            raise RuntimeError(BODY)

        async def _run(self, sql, *params):
            raise RuntimeError(BODY)

    guard = TurnSaveGuard(ExistingPartialStore(), USER, CHAT_ID, "질문", notice_language="ko")
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        saved = await guard.fail(COPY_INTERRUPTED, partial="늘어난 부분 답")
    assert saved == CHAT_ID
    assert guard.save_notice_fields == {"save_notice": SAVE_FAILED_NOTICE_TEXTS["ko"]}
    only_entry(caplog, log, event="chat_failed_turn",
               stage="refresh_last_partial", exception="RuntimeError")


async def test_guard_partial_refresh_success_has_no_notice(caplog):
    class RefreshingStore:
        def __init__(self):
            self.updates = []

        async def get_conversation(self, user_id, conversation_id, **kwargs):
            return {"messages": [
                {"role": "user", "content": "질문"},
                {"role": "assistant", "content": "예전 부분 답", "status": "partial"},
            ]}

        async def append_exchange(self, *args, **kwargs):
            raise AssertionError("existing partial turn must not append")

        async def _first(self, sql, conversation_id):
            return {"id": "msg_partial"}

        async def _run(self, sql, *params):
            self.updates.append(params)

    store = RefreshingStore()
    guard = TurnSaveGuard(store, USER, CHAT_ID, "질문", notice_language="ko")
    log = ft._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        saved = await guard.fail(COPY_INTERRUPTED, partial="늘어난 부분 답")
    assert saved == CHAT_ID
    assert store.updates == [("늘어난 부분 답", "msg_partial", CHAT_ID)]
    assert guard.save_notice_fields == {}
    assert records(caplog, log) == []


# --- claw_pc_browser_routes ---

CLAIM = {"ops": ["browser_screenshot"]}
RUNNING_PAYLOAD = {
    "subject_id": "sub_1", "run_id": "run-1", "mode": "dispatch", "device_id": DEVICE,
    "op": "browser_screenshot", "arguments": {}, "page_url": "https://example.test/page",
    "tool_call_ref": "ref1",
}


def _browser_harness(monkeypatch, update):
    raw = json.dumps(RUNNING_PAYLOAD).encode("utf-8")
    mesh = br.mesh
    store = SimpleNamespace(
        get_claw_run=returns({"run_id": "run-1", "conversation_id": CHAT_ID}),
        get_pc_run_scope=returns(dict(CLAIM)),
        pin_pc_run_scope=returns(None),
        update_claw_run_status=update,
    )
    monkeypatch.setattr(mesh, "_verify_engine_proof", returns((raw, None)))
    monkeypatch.setattr(br, "_claim", lambda request, raw, *, product: (CLAIM, None))
    monkeypatch.setattr(mesh, "_engine_pc_files_owner",
                        returns((USER, SimpleNamespace(session_id="sess"), None)))
    monkeypatch.setattr(br, "_device", returns((DEVICE, None)))
    monkeypatch.setattr(mesh, "_resolve_memory_workspace", returns("ws-1"))
    dispatch_response = SimpleNamespace(status_code=200, body=b'{"ok":true}')
    monkeypatch.setattr(mesh, "dispatch_oracle_mesh_command_intent", returns(dispatch_response))
    return request_stub(state=SimpleNamespace(history_store=store)), dispatch_response


async def test_browser_run_running_success_is_unchanged(monkeypatch, caplog):
    calls = []

    async def update(uid, run_id, status):
        calls.append((uid, run_id, status))
        return True

    request, dispatched = _browser_harness(monkeypatch, update)
    log = br._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await br._browser_call(request, product="chat")
    assert response is dispatched
    assert calls == [(USER, "run-1", "running")]
    assert records(caplog, log) == []


async def test_browser_run_running_first_failure_retries_and_succeeds(monkeypatch, caplog):
    calls = []

    async def update(uid, run_id, status):
        calls.append((uid, run_id, status))
        if len(calls) == 1:
            raise RuntimeError(BODY)
        return True

    request, dispatched = _browser_harness(monkeypatch, update)
    log = br._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await br._browser_call(request, product="chat")
    assert response is dispatched
    assert calls == [(USER, "run-1", "running"), (USER, "run-1", "running")]
    assert records(caplog, log) == []


async def test_browser_run_running_two_failures_log_once_and_keep_response(monkeypatch, caplog):
    calls = []

    async def update(uid, run_id, status):
        calls.append((uid, run_id, status))
        raise RuntimeError(BODY)

    request, dispatched = _browser_harness(monkeypatch, update)
    log = br._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await br._browser_call(request, product="chat")
    assert response is dispatched
    assert response.status_code == 200
    assert len(calls) == 2
    only_entry(caplog, log, event="claw_pc_browser_routes",
               stage="browser_call_run_running", exception="RuntimeError")


# --- account_deletion lovetree ---

def _lovetree_request(**settings):
    values = {"lovetree_account_delete_url": "https://lovetree.example/internal/account/delete"}
    values.update(settings)
    return request_stub(state=SimpleNamespace(settings=SimpleNamespace(**values)))


@pytest.mark.parametrize("shape", [
    {"ok": True, "deleted": True},
    {"ok": True, "deleted": True, "already_deleted": False},
    {"ok": True, "deleted": False, "already_deleted": True},
])
async def test_lovetree_delete_accepts_known_success_and_already_deleted_shapes(monkeypatch, caplog, shape):
    monkeypatch.setattr(ad, "_signed_rpc_post", returns(shape))
    log = ad._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ad._delete_lovetree_account(_lovetree_request(), SUBJECT)
    assert response is None
    assert records(caplog, log) == []


@pytest.mark.parametrize("shape", [
    {"ok": True, "deleted": False},
    {"ok": True, "deleted": False, "already_deleted": False},
    {"ok": True, "deleted": True, "already_deleted": True},
    {"ok": True, "deleted": True, "extra": 1},
    {"ok": False, "deleted": True},
])
async def test_lovetree_delete_unknown_shape_keeps_503_and_logs(monkeypatch, caplog, shape):
    monkeypatch.setattr(ad, "_signed_rpc_post", returns(shape))
    log = ad._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ad._delete_lovetree_account(_lovetree_request(), SUBJECT)
    assert response.status_code == 503
    error = json.loads(response.body)["error"]
    assert error["code"] == "shared_account_service_unavailable"
    assert error["message"] == "러브트리 데이터 삭제를 완료하지 못했습니다. 다시 시도해 주세요."
    only_entry(caplog, log, event="account_deletion",
               stage="account_delete_lovetree", exception="AccountDeleteRpcError")


async def test_lovetree_delete_missing_endpoint_is_unchanged(caplog):
    log = ad._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ad._delete_lovetree_account(
            _lovetree_request(lovetree_account_delete_url=None), SUBJECT,
        )
    assert response.status_code == 503
    error = json.loads(response.body)["error"]
    assert error["code"] == "shared_account_service_unavailable"
    assert error["message"] == "러브트리 삭제 연결이 준비되지 않았습니다. 데이터는 유지됩니다."
    assert records(caplog, log) == []


def _impl_patches(monkeypatch, shape):
    class Statement:
        def bind(self, *args):
            return self

        async def first(self):
            return None

    db = SimpleNamespace(prepare=lambda sql: Statement(), batch=returns([]))
    fields = {"db": db, "user_id": USER, "email": "member@example.test",
              "row": {"provider_subject": "shared:" + SUBJECT}}
    for name, value in {
        "_account_delete_identity": returns((None, fields)),
        "_account_link_subjects": returns([]),
        "_shadow_canonical_subject": returns(None),
        "_google_workspace_ref": returns(None),
        "collect_cleanup_targets": returns([]),
        "_active_product_links": returns([
            {"product_id": ad._LOVETREE_PRODUCT, "product_user_id": "usr_lovetree"},
            {"product_id": "b62", "product_user_id": USER},
        ]),
        "_signed_rpc_post": returns(shape),
        "_revoke_canonical_session": returns("stop_after_lovetree"),
    }.items():
        monkeypatch.setattr(ad, name, value)
    return request_stub(state=SimpleNamespace(settings=SimpleNamespace(
        lovetree_account_delete_url="https://lovetree.example/internal/account/delete",
    )))


async def test_full_delete_continues_after_lovetree_already_deleted(monkeypatch, caplog):
    request = _impl_patches(monkeypatch, {"ok": True, "deleted": False, "already_deleted": True})
    log = ad._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ad._account_delete_impl(
            request, delete_all_services=True, bookai_subject_id=None, preparation={},
        )
    assert json.loads(response.body)["error"]["code"] == "stop_after_lovetree"
    assert records(caplog, log) == []


async def test_full_delete_unknown_lovetree_shape_stops_with_503(monkeypatch, caplog):
    request = _impl_patches(monkeypatch, {"ok": True, "deleted": False})
    log = ad._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await ad._account_delete_impl(
            request, delete_all_services=True, bookai_subject_id=None, preparation={},
        )
    error = json.loads(response.body)["error"]
    assert response.status_code == 503
    assert error["code"] == "shared_account_service_unavailable"
    assert error["message"] == "러브트리 데이터 삭제를 완료하지 못했습니다. 다시 시도해 주세요."
    only_entry(caplog, log, event="account_deletion",
               stage="account_delete_lovetree", exception="AccountDeleteRpcError")
