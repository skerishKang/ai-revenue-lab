"""#10034 chat batch 14 (1/2): 가입·비밀번호 재설정·엑셀 올리기 4곳의 삼킨 실패가 종류와 자리를 남긴다.

네 곳 모두 응답은 그대로다(가입은 되돌리지 않고, 재설정 링크는 열려 있고, 올리기는 "저장 불가"로 답한다).
실패 경로는 예외 종류와 자리를 한 줄 남기고(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import base64
import logging

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from app import auth_routes
from app import external_token_revoke
from app import shared_session_revoke
from app import tus_web_xlsx_upload as lane_module
from app.history import D1HistoryStore
from app.workspace_storage import XLSX_MEDIA_TYPE
from _support.password_change import (
    NEW_PASSWORD,
    build_app,
    call,
    seed_db,
)
from _support.password_reset import (
    RecordingDelivery,
    _token_from_mail,
    build_app as build_reset_app,
    confirm_reset,
    request_reset,
    seed_db as seed_reset_db,
)
from _support.swallowed_failure_evidence import (
    BODY,
    assert_silent,
    broken,
    only_entry,
    returns,
)

AUTH_LOG = auth_routes._LOG.name
TUS_LOG = lane_module.__name__
CHUNK = "application/offset+octet-stream"


# --- 1. auth_routes.password_register: 가입 뒤 정식 세션 연결 ---------------------------

def _register(monkeypatch, establish):
    monkeypatch.setattr(auth_routes, "establish_b54_canonical_session_after_login", establish)
    db, _ids = seed_db()
    app, settings, _authority = build_app(db)
    response = call(app, settings, "POST", "/api/auth/password/register", body={
        "email": "newcomer@example.test", "password": NEW_PASSWORD, "name": "Newcomer"})
    return response, db


def _registered(db):
    return db.conn.execute(
        "SELECT count(*) FROM users WHERE email=?", ("newcomer@example.test",)
    ).fetchone()[0]


def test_password_register_session_link_failure_logs_and_keeps_the_signup(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, db = _register(monkeypatch, broken)
    normal, normal_db = _register(monkeypatch, returns(None))
    assert response.status_code == normal.status_code
    assert response.status_code < 300, response.text
    assert set(response.json()) == set(normal.json())
    assert _registered(db) == _registered(normal_db) == 1
    entry = only_entry(
        caplog, AUTH_LOG, event="auth_routes", stage="password_register_b54_session")
    assert entry["at"].endswith(":broken")


def test_password_register_session_link_success_is_silent(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response, db = _register(monkeypatch, returns(None))
    assert response.status_code < 300, response.text
    assert _registered(db) == 1
    assert_silent(caplog, AUTH_LOG)


# --- 2. auth_routes.password_reset_confirm: 새 비밀번호 저장 -----------------------------

def _hash(db, user_id):
    return db.conn.execute(
        "SELECT password_hash FROM password_credentials WHERE user_id=?", (user_id,)
    ).fetchone()[0]


def _reset_state(monkeypatch):
    async def revoked(request, user_id):
        return True

    monkeypatch.setattr(shared_session_revoke, "revoke_after_credential_change", revoked)
    monkeypatch.setattr(external_token_revoke, "revoke_after_credential_change", revoked)
    db, ids = seed_reset_db()
    delivery = RecordingDelivery()
    app, _settings = build_reset_app(db, delivery=delivery)
    request_reset(app, ids["member_email"])
    return app, db, ids, _token_from_mail(delivery)


def test_password_reset_confirm_save_failure_logs_and_keeps_the_link(monkeypatch, caplog):
    app, db, ids, token = _reset_state(monkeypatch)
    before = _hash(db, ids["member"])
    original = D1HistoryStore.update_password_credential
    monkeypatch.setattr(D1HistoryStore, "update_password_credential", broken)
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response = confirm_reset(app, token)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_storage_error"
    assert _hash(db, ids["member"]) == before
    entry = only_entry(
        caplog, AUTH_LOG, event="auth_routes", stage="password_reset_confirm_update_credential")
    assert entry["at"].endswith(":broken")
    # 같은 링크로 다시 하면 저장소가 돌아왔을 때 끝까지 된다.
    monkeypatch.setattr(D1HistoryStore, "update_password_credential", original)
    retried = confirm_reset(app, token)
    assert retried.status_code == 200, retried.text
    assert _hash(db, ids["member"]) != before


def test_password_reset_confirm_success_is_silent(monkeypatch, caplog):
    app, db, ids, token = _reset_state(monkeypatch)
    before = _hash(db, ids["member"])
    with caplog.at_level(logging.WARNING, logger=AUTH_LOG):
        response = confirm_reset(app, token)
    assert response.status_code == 200, response.text
    assert _hash(db, ids["member"]) != before
    assert_silent(caplog, AUTH_LOG)


# --- 3·4. tus_web_xlsx_upload: 올리기를 마치고 파일을 저장할 때 ---------------------------

class _Store:
    def __init__(self):
        self.fail = False
        self.calls = []

    def _saved(self, filename, size):
        if self.fail:
            raise RuntimeError(BODY)
        return {"document_id": "doc_" + "a" * 32, "filename": filename,
                "size_bytes": size, "expires_at": "2026-11-02T00:00:00Z"}

    async def put_web_xlsx(self, **kwargs):
        self.calls.append("inline")
        return self._saved(kwargs["filename"], len(kwargs["body"]))

    async def put_web_xlsx_from_path(self, **kwargs):
        self.calls.append("path")
        return self._saved(kwargs["filename"], 6)


def _metadata():
    return ("filename " + base64.b64encode("보고서.xlsx".encode()).decode()
            + ",filetype " + base64.b64encode(XLSX_MEDIA_TYPE.encode()).decode())


@pytest.fixture()
def lane(tmp_path, monkeypatch):
    monkeypatch.setenv("PADIEM_TUS_UPLOAD_DIR", str(tmp_path / "tus"))
    store = _Store()

    async def workspace(request, owner):
        return "ws-a"

    monkeypatch.setattr(lane_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane_module, "current_user_id", lambda request: "owner-a")
    monkeypatch.setattr(lane_module, "_resolve_memory_workspace", workspace)
    app = Starlette(routes=[
        Route(lane_module.WEB_XLSX_TUS_COLLECTION_PATH,
              lane_module.web_xlsx_tus_collection, methods=["POST", "OPTIONS"]),
        Route(lane_module.WEB_XLSX_TUS_ITEM_PATH,
              lane_module.web_xlsx_tus_item, methods=["HEAD", "PATCH", "GET"]),
    ])
    app.state.workspace_document_store = store
    return TestClient(app), store


def _upload(client):
    """마지막 조각을 올린 뒤, 올리기가 끝난 결과(한 번만 읽힌다)를 돌려준다."""
    created = client.post(
        lane_module.WEB_XLSX_TUS_COLLECTION_PATH,
        headers={"Tus-Resumable": "1.0.0", "Upload-Length": "6",
                 "Upload-Metadata": _metadata()},
    )
    assert created.status_code == 201, created.text
    path = lane_module.WEB_XLSX_TUS_ITEM_PATH.replace("{upload_id}", created.json()["upload_id"])
    sent = client.patch(
        path,
        headers={"Tus-Resumable": "1.0.0", "Upload-Offset": "0", "Content-Type": CHUNK},
        content=b"abcdef",
    )
    assert sent.status_code == 204, sent.text
    return client.get(path)


def _large_upload_rule(monkeypatch):
    # 작은 파일로도 "큰 파일은 경로로 넘긴다" 가지를 타도록 문턱만 낮춘다.
    monkeypatch.setattr(lane_module, "WEB_XLSX_INLINE_MAX_BYTES", 4)


@pytest.mark.parametrize("large, stage, called", [
    (False, "finalize_put", "inline"),
    (True, "finalize_put_from_path", "path"),
])
def test_web_xlsx_upload_save_failure_logs_and_answers_unavailable(
    monkeypatch, caplog, lane, large, stage, called
):
    client, store = lane
    if large:
        _large_upload_rule(monkeypatch)
    store.fail = True
    with caplog.at_level(logging.WARNING, logger=TUS_LOG):
        response = _upload(client)
    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "web_xlsx_save_unavailable"
    assert store.calls == [called]
    entry = only_entry(caplog, TUS_LOG, event="tus_web_xlsx_upload", stage=stage)
    assert entry["at"].endswith(":_saved")


@pytest.mark.parametrize("large, called", [(False, "inline"), (True, "path")])
def test_web_xlsx_upload_save_success_is_silent(monkeypatch, caplog, lane, large, called):
    client, store = lane
    if large:
        _large_upload_rule(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=TUS_LOG):
        response = _upload(client)
    assert response.status_code == 201, response.text
    assert response.json()["file"]["size_bytes"] == 6
    assert store.calls == [called]
    assert_silent(caplog, TUS_LOG)
