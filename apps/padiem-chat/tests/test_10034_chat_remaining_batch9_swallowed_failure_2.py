"""#10034 chat remaining batch 9 (2/2): swallowed failures log kind and place only."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from app import conversation_routes
from app import feedback_routes
from app import project_routes
from app import saved_output_routes
from app import site_feedback_routes
from _support.swallowed_failure_evidence import (
    USER,
    assert_silent,
    broken,
    broken_sync,
    only_entry,
    request_stub,
    returns,
)

VALID_FEEDBACK_ID = "fb_" + "a" * 32
VALID_OUTPUT_ID = "out_" + "a" * 32
VALID_PROJECT_ID = "proj_" + "a" * 32
VALID_CONVERSATION_ID = "chat_" + "a" * 32


def _row(public=None, **extra):
    payload = public or {"id": "synthetic_row"}
    return SimpleNamespace(
        public=lambda **kwargs: dict(payload),
        **extra,
    )


# --- feedback_routes.feedback POST (screen and submit) --------------------------------

def _patch_feedback_user(monkeypatch):
    monkeypatch.setattr(feedback_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(feedback_routes, "current_user_id", lambda request: USER)


def _patch_feedback_admin(monkeypatch):
    monkeypatch.setattr(feedback_routes, "_central_admin", returns(None))
    monkeypatch.setattr(feedback_routes, "auth_ready", lambda request: False)


def _feedback_state(store):
    return SimpleNamespace(settings=SimpleNamespace(), feedback_store=store)


def _feedback_post_request(store, *, path_params=None):
    return request_stub(
        method="POST", headers={"content-type": "application/json"},
        path_params=path_params or {}, state=_feedback_state(store))


async def test_feedback_screen_failure_logs(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "read_bounded_request_body",
        returns(json.dumps({"body": "synthetic feedback", "screen": {}}).encode()))
    monkeypatch.setattr(feedback_routes, "_screen", broken_sync)
    store = SimpleNamespace()
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback(_feedback_post_request(store))
    assert response.status_code == 400
    only_entry(caplog, log, event="feedback_routes", stage="feedback_screen")


async def test_feedback_screen_success_is_silent(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "read_bounded_request_body",
        returns(json.dumps({"body": "synthetic feedback", "screen": {}}).encode()))
    monkeypatch.setattr(
        feedback_routes, "_screen",
        lambda request, screen: {
            "url": "https://chat.example.test/", "width": 390,
            "height": 844, "app_version": "synthetic-v1"})
    row = _row({"id": VALID_FEEDBACK_ID}, id=VALID_FEEDBACK_ID)
    store = SimpleNamespace(submit=returns(row))
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback(_feedback_post_request(store))
    assert response.status_code == 201
    assert_silent(caplog, log)


async def test_feedback_submit_failure_logs(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"body": "synthetic feedback"}, None)))
    store = SimpleNamespace(submit=broken)
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback(_feedback_post_request(store))
    assert response.status_code == 503
    only_entry(caplog, log, event="feedback_routes", stage="feedback_submit")


async def test_feedback_submit_success_is_silent(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"body": "synthetic feedback"}, None)))
    row = _row({"id": VALID_FEEDBACK_ID}, id=VALID_FEEDBACK_ID)
    store = SimpleNamespace(submit=returns(row))
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback(_feedback_post_request(store))
    assert response.status_code == 201
    assert_silent(caplog, log)


# --- feedback_routes.feedback_read / feedback_reply -----------------------------------

async def test_feedback_read_failure_logs(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"fixed_version": 1}, None)))
    store = SimpleNamespace(mark_read=broken, get_record=returns(None))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback_read(request)
    assert response.status_code == 503
    only_entry(caplog, log, event="feedback_routes", stage="feedback_read")


async def test_feedback_read_success_is_silent(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"fixed_version": 1}, None)))
    row = _row({"id": VALID_FEEDBACK_ID})
    store = SimpleNamespace(mark_read=returns(row), get_record=returns(None))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback_read(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_feedback_reply_failure_logs(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"body": "synthetic reply"}, None)))
    store = SimpleNamespace(add_reply=broken, get_record=returns(None))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback_reply(request)
    assert response.status_code == 503
    only_entry(caplog, log, event="feedback_routes", stage="feedback_reply")


async def test_feedback_reply_success_is_silent(monkeypatch, caplog):
    _patch_feedback_user(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"body": "synthetic reply"}, None)))
    reply = _row({"id": "reply_synthetic"})
    record = _row({"id": VALID_FEEDBACK_ID})
    store = SimpleNamespace(add_reply=returns(reply), get_record=returns(record))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.feedback_reply(request)
    assert response.status_code == 201
    assert_silent(caplog, log)


# --- feedback_routes.admin_feedback / admin_feedback_reply ----------------------------

async def test_admin_feedback_failure_logs(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    store = SimpleNamespace(list_entries=broken)
    request = request_stub(state=_feedback_state(store))
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback(request)
    assert response.status_code == 503
    only_entry(caplog, log, event="feedback_routes", stage="admin_feedback")


async def test_admin_feedback_success_is_silent(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    store = SimpleNamespace(
        list_entries=returns(([], None)), count_entries=returns(0))
    request = request_stub(state=_feedback_state(store))
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_admin_feedback_reply_failure_logs(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"body": "synthetic reply"}, None)))
    store = SimpleNamespace(add_reply=broken, get_record=returns(None))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback_reply(request)
    assert response.status_code == 503
    only_entry(
        caplog, log, event="feedback_routes", stage="admin_feedback_reply")


async def test_admin_feedback_reply_success_is_silent(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"body": "synthetic reply"}, None)))
    reply = _row({"id": "reply_synthetic"})
    record = _row({"id": VALID_FEEDBACK_ID})
    store = SimpleNamespace(add_reply=returns(reply), get_record=returns(record))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback_reply(request)
    assert response.status_code == 201
    assert_silent(caplog, log)


# --- feedback_routes.admin_feedback_ai_tester / admin_feedback_status -----------------

async def test_admin_feedback_ai_tester_failure_logs(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"ai_tester": True}, None)))
    store = SimpleNamespace(set_ai_tester=broken)
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback_ai_tester(request)
    assert response.status_code == 503
    only_entry(
        caplog, log, event="feedback_routes", stage="admin_feedback_ai_tester")


async def test_admin_feedback_ai_tester_success_is_silent(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"ai_tester": True}, None)))
    row = _row({"id": VALID_FEEDBACK_ID})
    store = SimpleNamespace(set_ai_tester=returns(row))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback_ai_tester(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_admin_feedback_status_failure_logs(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"status": "fixed"}, None)))
    store = SimpleNamespace(set_status=broken)
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback_status(request)
    assert response.status_code == 503
    only_entry(
        caplog, log, event="feedback_routes", stage="admin_feedback_status")


async def test_admin_feedback_status_success_is_silent(monkeypatch, caplog):
    _patch_feedback_admin(monkeypatch)
    monkeypatch.setattr(
        feedback_routes, "_body", returns(({"status": "fixed"}, None)))
    row = _row({"id": VALID_FEEDBACK_ID})
    store = SimpleNamespace(set_status=returns(row), get_record=returns(row))
    request = _feedback_post_request(store, path_params={"feedback_id": VALID_FEEDBACK_ID})
    log = feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await feedback_routes.admin_feedback_status(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- site_feedback_routes._site_daily_limit / _body ----------------------------------

def test_site_daily_limit_failure_logs(caplog):
    request = request_stub(
        state=SimpleNamespace(settings=SimpleNamespace(
            site_feedback_daily_limit=object())))
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert site_feedback_routes._site_daily_limit(
            request) == site_feedback_routes._SITE_DAILY_LIMIT
    only_entry(
        caplog, log, event="site_feedback_routes", stage="_site_daily_limit",
        exception="TypeError")


def test_site_daily_limit_success_is_silent(caplog):
    request = request_stub(
        state=SimpleNamespace(settings=SimpleNamespace(site_feedback_daily_limit=7)))
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert site_feedback_routes._site_daily_limit(request) == 7
    assert_silent(caplog, log)


async def test_site_feedback_body_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(site_feedback_routes, "read_bounded_request_body", broken)
    request = request_stub(headers={"content-type": "application/json"})
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        value, denied = await site_feedback_routes._body(request)
    assert value is None and denied.status_code == 400
    only_entry(caplog, log, event="site_feedback_routes", stage="_body")


async def test_site_feedback_body_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        site_feedback_routes, "read_bounded_request_body",
        returns(b'{"site":"synthetic"}'))
    request = request_stub(headers={"content-type": "application/json"})
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        value, denied = await site_feedback_routes._body(request)
    assert value == {"site": "synthetic"} and denied is None
    assert_silent(caplog, log)


# --- saved_output_routes read-only sites ----------------------------------------------

def _patch_saved_auth(monkeypatch):
    monkeypatch.setattr(saved_output_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(saved_output_routes, "current_user_id", lambda request: USER)


def _saved_state(store):
    return SimpleNamespace(history_store=object(), saved_output_store=store)


async def test_saved_outputs_trashed_list_failure_logs(monkeypatch, caplog):
    _patch_saved_auth(monkeypatch)
    store = SimpleNamespace(list_trashed_outputs_page=broken)
    request = request_stub(
        query_params={"trashed": "1"}, state=_saved_state(store))
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await saved_output_routes.outputs_collection(request)
    assert response.status_code == 503
    only_entry(
        caplog, log, event="saved_output_routes", stage="outputs_trashed_list")


async def test_saved_outputs_trashed_list_success_is_silent(monkeypatch, caplog):
    _patch_saved_auth(monkeypatch)
    store = SimpleNamespace(list_trashed_outputs_page=returns(([], None)))
    request = request_stub(
        query_params={"trashed": "1"}, state=_saved_state(store))
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await saved_output_routes.outputs_collection(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_saved_outputs_list_failure_logs(monkeypatch, caplog):
    _patch_saved_auth(monkeypatch)
    monkeypatch.setattr(saved_output_routes, "verified_pc_tool_limits", returns(None))
    monkeypatch.setattr(
        saved_output_routes, "for_pc_limits",
        lambda verified: SimpleNamespace(saved_output_list=100))
    store = SimpleNamespace(list_outputs=broken)
    request = request_stub(state=_saved_state(store))
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await saved_output_routes.outputs_collection(request)
    assert response.status_code == 503
    only_entry(caplog, log, event="saved_output_routes", stage="outputs_list")


async def test_saved_outputs_list_success_is_silent(monkeypatch, caplog):
    _patch_saved_auth(monkeypatch)
    monkeypatch.setattr(saved_output_routes, "verified_pc_tool_limits", returns(None))
    monkeypatch.setattr(
        saved_output_routes, "for_pc_limits",
        lambda verified: SimpleNamespace(saved_output_list=100))
    store = SimpleNamespace(list_outputs=returns([]))
    request = request_stub(state=_saved_state(store))
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await saved_output_routes.outputs_collection(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_saved_output_detail_failure_logs(monkeypatch, caplog):
    _patch_saved_auth(monkeypatch)
    store = SimpleNamespace(get_output=broken)
    request = request_stub(
        path_params={"output_id": VALID_OUTPUT_ID}, state=_saved_state(store))
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await saved_output_routes.output_detail(request)
    assert response.status_code == 503
    only_entry(caplog, log, event="saved_output_routes", stage="output_detail_get")


async def test_saved_output_detail_success_is_silent(monkeypatch, caplog):
    _patch_saved_auth(monkeypatch)
    saved = SimpleNamespace(detail_dict=lambda: {"id": VALID_OUTPUT_ID})
    store = SimpleNamespace(get_output=returns(saved))
    request = request_stub(
        path_params={"output_id": VALID_OUTPUT_ID}, state=_saved_state(store))
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await saved_output_routes.output_detail(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- project_routes read-only sites ---------------------------------------------------

def _patch_project_auth(monkeypatch):
    monkeypatch.setattr(project_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(project_routes, "current_user_id", lambda request: USER)


def _history_request(store, *, path_params=None, query_params=None):
    return request_stub(
        path_params=path_params or {}, query_params=query_params or {},
        state=SimpleNamespace(history_store=store))


async def test_projects_list_failure_logs(monkeypatch, caplog):
    _patch_project_auth(monkeypatch)
    store = SimpleNamespace(list_projects=broken)
    log = project_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_routes.projects_collection(_history_request(store))
    assert response.status_code == 503
    only_entry(caplog, log, event="project_routes", stage="projects_list")


async def test_projects_list_success_is_silent(monkeypatch, caplog):
    _patch_project_auth(monkeypatch)
    store = SimpleNamespace(list_projects=returns([]))
    log = project_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_routes.projects_collection(_history_request(store))
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_project_detail_failure_logs(monkeypatch, caplog):
    _patch_project_auth(monkeypatch)
    store = SimpleNamespace(get_project=broken)
    request = _history_request(
        store, path_params={"project_id": VALID_PROJECT_ID})
    log = project_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_routes.project_detail(request)
    assert response.status_code == 503
    only_entry(caplog, log, event="project_routes", stage="project_detail_get")


async def test_project_detail_success_is_silent(monkeypatch, caplog):
    _patch_project_auth(monkeypatch)
    project = SimpleNamespace(public_dict=lambda: {"id": VALID_PROJECT_ID})
    store = SimpleNamespace(
        get_project=returns(project), list_project_conversations=returns([]))
    request = _history_request(
        store, path_params={"project_id": VALID_PROJECT_ID})
    log = project_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await project_routes.project_detail(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


# --- conversation_routes read-only sites ----------------------------------------------

def _patch_conversation_auth(monkeypatch):
    monkeypatch.setattr(conversation_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(conversation_routes, "current_user_id", lambda request: USER)


async def test_conversations_trashed_list_failure_logs(monkeypatch, caplog):
    _patch_conversation_auth(monkeypatch)
    store = SimpleNamespace(list_trashed_conversations_page=broken)
    request = _history_request(store, query_params={"trashed": "1"})
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversations(request)
    assert response.status_code == 503
    only_entry(
        caplog, log, event="conversation_routes",
        stage="conversations_trashed_list")


async def test_conversations_trashed_list_success_is_silent(monkeypatch, caplog):
    _patch_conversation_auth(monkeypatch)
    store = SimpleNamespace(list_trashed_conversations_page=returns(([], None)))
    request = _history_request(store, query_params={"trashed": "1"})
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversations(request)
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_conversations_list_failure_logs(monkeypatch, caplog):
    _patch_conversation_auth(monkeypatch)
    store = SimpleNamespace(list_conversations=broken)
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversations(_history_request(store))
    assert response.status_code == 503
    only_entry(caplog, log, event="conversation_routes", stage="conversations_list")


async def test_conversations_list_success_is_silent(monkeypatch, caplog):
    _patch_conversation_auth(monkeypatch)
    store = SimpleNamespace(list_conversations=returns([]))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversations(_history_request(store))
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_conversation_page_failure_logs(caplog):
    store = SimpleNamespace(list_conversations_page=broken)
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes._conversation_page(
            store, store.list_conversations_page, USER, {"limit": "5"})
    assert response.status_code == 503
    only_entry(caplog, log, event="conversation_routes", stage="conversation_page")


async def test_conversation_page_success_is_silent(caplog):
    store = SimpleNamespace(list_conversations_page=returns(([], None)))
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes._conversation_page(
            store, store.list_conversations_page, USER, {"limit": "5"})
    assert response.status_code == 200
    assert_silent(caplog, log)


async def test_conversation_detail_failure_logs(monkeypatch, caplog):
    _patch_conversation_auth(monkeypatch)
    store = SimpleNamespace(get_conversation=broken)
    request = _history_request(
        store, path_params={"conversation_id": VALID_CONVERSATION_ID})
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_detail(request)
    assert response.status_code == 503
    only_entry(caplog, log, event="conversation_routes", stage="conversation_detail")


async def test_conversation_detail_success_is_silent(monkeypatch, caplog):
    _patch_conversation_auth(monkeypatch)
    store = SimpleNamespace(get_conversation=returns(
        {"id": VALID_CONVERSATION_ID, "messages": []}))
    request = _history_request(
        store, path_params={"conversation_id": VALID_CONVERSATION_ID})
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await conversation_routes.api_conversation_detail(request)
    assert response.status_code == 200
    assert_silent(caplog, log)
