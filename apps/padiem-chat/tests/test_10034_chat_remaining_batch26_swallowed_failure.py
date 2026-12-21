"""#10034 chat batch 26: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import b66_quote_history_routes as history
from app import b66_quote_routes as quotes
from app import b66_template_source_routes as sources
from app import voice_stt_routes as voice
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
WORKSPACE = "owner:" + USER
ROW_ID = "b66quote_" + "a" * 32
TEMPLATE_SOURCE_ID = "b66tplsrc_" + "a" * 32
SESSION = SimpleNamespace(
    auth_session=SimpleNamespace(product_id="b62", session_id="sess_synthetic"))

pytestmark = pytest.mark.asyncio


def _answer(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


def _request(**kwargs):
    kwargs.setdefault("state", SimpleNamespace())
    return request_stub(**kwargs)


# --- voice_stt_routes: voice_transcribe -------------------------------------------

def _patch_voice_transcribe(monkeypatch, transport):
    async def session(request):
        return SESSION

    async def audio(request, *, max_bytes):
        return b"audio"

    monkeypatch.setattr(voice, "_canonical_session", session)
    monkeypatch.setattr(voice, "read_bounded_binary_upload", audio)
    return request_stub(
        state=SimpleNamespace(voice_stt_transport=transport),
        headers={
            "content-type": "application/octet-stream",
            "x-padiem-audio-type": "audio/webm",
        })


async def test_voice_transcribe_transport_failure_logs(monkeypatch, caplog):
    transport = SimpleNamespace(transcribe=broken)
    request = _patch_voice_transcribe(monkeypatch, transport)
    log = voice._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await voice.voice_transcribe(request)
    assert _answer(response) == (502, "voice_stt_failed")
    entry = only_entry(
        caplog, log, event="voice_stt_routes",
        stage="voice_transcribe_transport")
    assert entry["at"].endswith(":broken")


async def test_voice_transcribe_transport_success_is_silent(monkeypatch, caplog):
    payload = json.dumps({"text": "hello"}).encode("utf-8")
    transport = SimpleNamespace(transcribe=returns((200, payload)))
    request = _patch_voice_transcribe(monkeypatch, transport)
    log = voice._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await voice.voice_transcribe(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_voice_transcribe_parse_failure_logs(monkeypatch, caplog):
    transport = SimpleNamespace(transcribe=returns((200, b"not-json")))
    request = _patch_voice_transcribe(monkeypatch, transport)
    log = voice._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await voice.voice_transcribe(request)
    assert _answer(response) == (502, "voice_stt_failed")
    entry = only_entry(
        caplog, log, event="voice_stt_routes",
        stage="voice_transcribe_parse", exception="JSONDecodeError")
    assert entry["event"] == "voice_stt_routes"
    assert entry["stage"] == "voice_transcribe_parse"
    assert entry["exception"] == "JSONDecodeError"
    assert entry["at"].endswith(":raw_decode")
    assert entry["at"].split(":")[1].isdigit()


# --- voice_stt_routes: voice_live_token -------------------------------------------

def _patch_voice_live(monkeypatch, transport):
    async def session(request):
        return SESSION

    monkeypatch.setattr(voice, "_canonical_session", session)
    return request_stub(
        state=SimpleNamespace(voice_stt_transport=transport),
        headers={"content-type": "application/json"}, body=b"")


async def test_voice_live_transport_failure_logs(monkeypatch, caplog):
    transport = SimpleNamespace(live_token=broken)
    request = _patch_voice_live(monkeypatch, transport)
    log = voice._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await voice.voice_live_token(request)
    assert _answer(response) == (502, "voice_stt_failed")
    entry = only_entry(
        caplog, log, event="voice_stt_routes",
        stage="voice_live_token_transport")
    assert entry["at"].endswith(":broken")


async def test_voice_live_transport_success_is_silent(monkeypatch, caplog):
    payload = json.dumps({"token": "t", "expireTime": "2026-01-01T00:00:00Z"})
    transport = SimpleNamespace(live_token=returns((200, payload.encode())))
    request = _patch_voice_live(monkeypatch, transport)
    log = voice._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await voice.voice_live_token(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_voice_live_parse_failure_logs(monkeypatch, caplog):
    transport = SimpleNamespace(live_token=returns((200, b"not-json")))
    request = _patch_voice_live(monkeypatch, transport)
    log = voice._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await voice.voice_live_token(request)
    assert _answer(response) == (502, "voice_stt_failed")
    entry = only_entry(
        caplog, log, event="voice_stt_routes",
        stage="voice_live_token_parse", exception="JSONDecodeError")
    assert entry["event"] == "voice_stt_routes"
    assert entry["stage"] == "voice_live_token_parse"
    assert entry["exception"] == "JSONDecodeError"
    assert entry["at"].endswith(":raw_decode")
    assert entry["at"].split(":")[1].isdigit()


# --- b66_quote_history_routes -----------------------------------------------------

def _patch_history_scope(monkeypatch):
    async def scope(request):
        return USER, WORKSPACE

    monkeypatch.setattr(history, "_owner_and_workspace", scope)


def _history_request(store, **kwargs):
    request = _request(state=SimpleNamespace(b66_quote_history_store=store), **kwargs)
    return request


async def test_quote_history_list_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(list_quotes=broken)
    _patch_history_scope(monkeypatch)
    log = history._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await history.b66_quote_history_list(
            _history_request(store, query_params={"limit": "5"}))
    assert _answer(response) == (503, "quote_history_read_failed")
    entry = only_entry(
        caplog, log, event="b66_quote_history_routes",
        stage="quote_history_list")
    assert entry["at"].endswith(":broken")


async def test_quote_history_list_empty_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(list_quotes=returns([]))
    _patch_history_scope(monkeypatch)
    log = history._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await history.b66_quote_history_list(
            _history_request(store, query_params={"limit": "5"}))
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_quote_history_save_body_failure_logs(monkeypatch, caplog):
    _patch_history_scope(monkeypatch)
    request = _history_request(SimpleNamespace())

    async def invalid_json():
        raise ValueError("synthetic-private-failure-marker")

    request.json = invalid_json
    log = history._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await history.b66_quote_history_save(request)
    assert _answer(response) == (400, "invalid_snapshot")
    entry = only_entry(
        caplog, log, event="b66_quote_history_routes",
        stage="quote_history_save_body", exception="ValueError")
    assert entry["at"].endswith(":invalid_json")


async def test_quote_history_save_success_is_silent(monkeypatch, caplog):
    _patch_history_scope(monkeypatch)
    store = SimpleNamespace(save_quote=returns({"id": ROW_ID}))
    request = _history_request(store)

    async def valid_json():
        return {"ok": True}

    request.json = valid_json
    monkeypatch.setattr(history, "normalize_quote_draft_snapshot", lambda body: object())
    log = history._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await history.b66_quote_history_save(request)
    assert response.status_code == 201
    assert_silent(caplog, log)


async def test_quote_history_detail_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(get_quote=broken)
    _patch_history_scope(monkeypatch)
    monkeypatch.setattr(history, "validate_row_id", lambda value: ROW_ID)
    log = history._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await history.b66_quote_history_detail(
            _history_request(store, path_params={"quote_history_id": ROW_ID}))
    assert _answer(response) == (503, "quote_history_read_failed")
    entry = only_entry(
        caplog, log, event="b66_quote_history_routes",
        stage="quote_history_detail")
    assert entry["at"].endswith(":broken")


async def test_quote_history_detail_missing_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(get_quote=returns(None))
    _patch_history_scope(monkeypatch)
    monkeypatch.setattr(history, "validate_row_id", lambda value: ROW_ID)
    log = history._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await history.b66_quote_history_detail(
            _history_request(store, path_params={"quote_history_id": ROW_ID}))
    assert _answer(response) == (404, "quote_not_found")
    assert_silent(caplog, log)


# --- b66_template_source_routes ---------------------------------------------------

def _patch_source_scope(monkeypatch):
    async def scope(request):
        return USER, WORKSPACE

    monkeypatch.setattr(sources, "_owner_and_workspace", scope)


def _upload_request():
    return _request(headers={
        "content-type": "application/octet-stream",
        "x-padiem-template-filename": "a.xlsx",
        "x-padiem-template-media-type": (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    })


def _patch_upload_body(monkeypatch):
    async def body(request, *, max_bytes):
        return b"PK\x03\x04payload"

    monkeypatch.setattr(sources, "read_bounded_request_body", body)
    monkeypatch.setattr(sources, "sanitize_original_filename", lambda name: "a.xlsx")


async def test_template_source_upload_failure_logs(monkeypatch, caplog):
    _patch_source_scope(monkeypatch)
    _patch_upload_body(monkeypatch)
    store = SimpleNamespace(put_template_source=broken)
    request = _upload_request()
    request.app.state.b66_template_source_store = store
    log = sources._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await sources.b66_template_source_upload(request)
    assert _answer(response) == (503, "template_source_storage_failed")
    entry = only_entry(
        caplog, log, event="b66_template_source_routes",
        stage="template_source_upload")
    assert entry["at"].endswith(":broken")


async def test_template_source_upload_success_is_silent(monkeypatch, caplog):
    _patch_source_scope(monkeypatch)
    _patch_upload_body(monkeypatch)
    saved = SimpleNamespace(public_projection=lambda: {"id": TEMPLATE_SOURCE_ID})
    store = SimpleNamespace(put_template_source=returns(saved))
    request = _upload_request()
    request.app.state.b66_template_source_store = store
    log = sources._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await sources.b66_template_source_upload(request)
    assert response.status_code == 201
    assert_silent(caplog, log)


async def test_template_source_list_failure_logs(monkeypatch, caplog):
    _patch_source_scope(monkeypatch)
    store = SimpleNamespace(list_for_owner=broken)
    request = _request(
        state=SimpleNamespace(b66_template_source_store=store))
    log = sources._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await sources.b66_template_source_list(request)
    assert _answer(response) == (503, "template_source_read_failed")
    entry = only_entry(
        caplog, log, event="b66_template_source_routes",
        stage="template_source_list")
    assert entry["at"].endswith(":broken")


async def test_template_source_list_empty_is_silent(monkeypatch, caplog):
    _patch_source_scope(monkeypatch)
    store = SimpleNamespace(list_for_owner=returns([]))
    request = _request(
        state=SimpleNamespace(b66_template_source_store=store))
    log = sources._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await sources.b66_template_source_list(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- b66_quote_routes: b66_saved_skills -------------------------------------------

def _patch_quote_scope(monkeypatch):
    async def workspace(request, uid):
        return WORKSPACE

    monkeypatch.setattr(quotes, "_owner", lambda request: USER)
    monkeypatch.setattr(quotes, "_resolve_memory_workspace", workspace)


async def test_saved_skills_list_failure_logs(monkeypatch, caplog):
    _patch_quote_scope(monkeypatch)
    store = SimpleNamespace(list_skills=broken)
    request = _request(
        state=SimpleNamespace(b66_saved_quote_skill_store=store), query_params={})
    log = quotes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await quotes.b66_saved_skills(request)
    assert _answer(response) == (503, "saved_quote_skill_read_failed")
    entry = only_entry(
        caplog, log, event="b66_quote_routes",
        stage="saved_skills_list")
    assert entry["at"].endswith(":broken")


async def test_saved_skills_list_empty_is_silent(monkeypatch, caplog):
    _patch_quote_scope(monkeypatch)
    store = SimpleNamespace(list_skills=returns([]))
    request = _request(
        state=SimpleNamespace(b66_saved_quote_skill_store=store), query_params={})
    log = quotes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await quotes.b66_saved_skills(request)
    assert response.status_code == 200
    assert_silent(caplog, log)
