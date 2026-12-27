"""Drive the public MCP route through Engine signing and the real SQLite queue."""

from __future__ import annotations

import asyncio
import base64
from contextlib import closing, suppress
import hashlib
import io
import json
import os
import random
from pathlib import Path
import secrets
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from padiem_ai_engine_client import EngineTransportResponse, PadiemAiEngineClient
from starlette.applications import Starlette
from starlette.routing import Route

from app import mcp_gateway_execution, member_grade_access
from app.d1_sqlite import SqliteD1, connect
from app.local_r2 import LocalDiskR2
from app.mcp_gateway_transport import MCP_GATEWAY_PATH, mcp_gateway_endpoint, validate_tool_arguments
from app.oracle_mesh_engine_files import oracle_mesh_engine_chat_files_call, result_message_id
from app.orchestration_bridge import B62EngineOrchestrationBridge
from _support.account_selection import client_for
from _support.mcp_gateway_account import setup as setup_mcp_store
from _support.mcp_gateway_execution import DEVICE, harness
from _support.pc_read_dispatch import (
    CONVERSATION, OWNER, SECRET, SUBJECT, WORKSPACE, _History, _owner_link, _state,
)

REPO = Path(__file__).resolve().parents[3]
ENGINE = REPO / "apps/padiem-ai-engine"
QUEUE = REPO / "apps/padiem-mesh-queue"
SIGNED_PATH = "/internal/chat/engine-pc-files"
REGISTERED_ROOT = "E:/range-fixture"


class _HistoryWithQueue(_History):
    def __init__(self, queue):
        super().__init__()
        self.create_oracle_mesh_dispatch = queue.create_oracle_mesh_dispatch
        self.get_oracle_mesh_dispatch_for_owner = queue.get_oracle_mesh_dispatch_for_owner
        self.get_pc_output_dispatch_for_owner = queue.get_pc_output_dispatch_for_owner
        self.read_oracle_mesh_original = queue.read_oracle_mesh_original

    async def record_chat_pc_drive_run(self, *, user_id, run_id, workspace_id, **_kwargs):
        assert user_id == OWNER
        self.run_rows[run_id] = {"user_id": user_id, "run_id": run_id, "workspace_id": workspace_id,
                                "conversation_id": CONVERSATION, "status": "pending"}
        return CONVERSATION


class _EngineTransport:
    """Avoid importing the Engine's separate app package into the Chat interpreter."""

    def __init__(self, app, after_dispatch, *, admin):
        self.app = app
        self.after_dispatch = after_dispatch
        self.admin = admin
        self.dispatches = []
        self.callbacks = []
        self.diagnostics = ''

    async def request(self, *, method, url, headers, body):
        assert method == "POST" and url.endswith("/internal/v1/orchestrate")
        gateway = json.loads(body)["pc_gateway"]
        assert gateway["unbounded_wait"] is self.admin and gateway["confirm_writes"] is not self.admin
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": os.pathsep.join(map(str, (
            ENGINE, ENGINE / "clients/python", REPO / "packages/padiem-ai-core",
            REPO / "packages/padiem-control-plane", REPO / "apps/korean-ai-code-agent/src",
        )))}
        engine_script = Path(__file__).with_name("_support") / "pc_range_engine.py"
        child = await asyncio.create_subprocess_exec(
            sys.executable, str(engine_script), SECRET, cwd=ENGINE, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=1 << 20,
        )
        stderr = asyncio.create_task(child.stderr.read())
        try:
            async with asyncio.timeout(25), client_for(self.app) as chat:
                child.stdin.write(body + b"\n")
                await child.stdin.drain()
                while line := await child.stdout.readline():
                    reply = json.loads(line)
                    callback = reply.get("callback")
                    if callback is None:
                        return EngineTransportResponse(status=reply["status"], headers={},
                                                       body=json.dumps(reply["body"]).encode())
                    path = urlsplit(callback["url"]).path
                    assert path == SIGNED_PATH
                    request = json.loads(callback["body"])
                    response = await chat.post(path, content=callback["body"], headers=callback["headers"])
                    self.callbacks.append((request["mode"], response.status_code, response.json().get("error")))
                    if request["mode"] == "dispatch":
                        claim = json.loads(callback["headers"]["X-Claw-PC-Scope"])
                        self.dispatches.append((request, claim, response.status_code))
                        if response.status_code == 200:
                            await self.after_dispatch(response.json()["dispatch"]["dispatch_id"])
                    child.stdin.write(json.dumps({"status": response.status_code, "body": response.text}).encode() + b"\n")
                    await child.stdin.drain()
                raise AssertionError(f"Engine fixture exited before replying: {(await stderr).decode()[-1500:]}")
        except BaseException:
            if child.returncode is None:
                with suppress(ProcessLookupError):
                    child.kill()
            raise
        finally:
            child.stdin.close()
            try:
                await asyncio.wait_for(child.wait(), timeout=3)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    child.kill()
                await asyncio.wait_for(child.wait(), timeout=3)
                raise
            finally:
                self.diagnostics = (await asyncio.wait_for(stderr, timeout=3)).decode()


def _chat_app(monkeypatch, history, after_dispatch, token_store, *, admin=True):
    harness(monkeypatch)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    link = _owner_link(DEVICE, root_path=REGISTERED_ROOT)
    state = _state(monkeypatch, history, links=[link])

    async def public_owner(request, user_id):
        if user_id != OWNER:
            return SimpleNamespace(session_id="other-fixture"), "other-subject", WORKSPACE
        session = await state.control_plane_identity_authority.resolve_current_auth_session(
            product_id="b62", product_user_id=user_id,
        )
        return session, SUBJECT, WORKSPACE

    async def link_for(*, user_id, mesh_node_id):
        return link if mesh_node_id == DEVICE else None

    async def is_admin(*, user_id):
        return admin and user_id == OWNER

    monkeypatch.setitem(vars(mcp_gateway_execution), "_resolve_chat_owner", public_owner)
    state.pc_device_pairing_store.link_for = link_for
    app = Starlette(routes=[
        Route(MCP_GATEWAY_PATH, mcp_gateway_endpoint, methods=["POST"]),
        Route(SIGNED_PATH, oracle_mesh_engine_chat_files_call, methods=["POST"]),
    ])
    for name, value in vars(state).items():
        setattr(app.state, name, value)
    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=is_admin)
    app.state.mcp_gateway_store = token_store
    app.state.mcp_gateway_executor = mcp_gateway_execution.execute_mcp_pc_tool
    transport = _EngineTransport(app, after_dispatch, admin=admin)
    app.state.orchestration_bridge = B62EngineOrchestrationBridge(
        client=PadiemAiEngineClient(transport=transport, app_id="padiem-chat",
            caller_id="padiem-chat", credential="fixture" * 8), store=object(),
    )
    return app, transport


@pytest.fixture
def pc_stores(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(QUEUE))
    from background_history import QueueHistoryStore
    from schema import apply

    db, _, other, tokens = setup_mcp_store()
    with closing(db.conn), closing(connect(str(tmp_path / "queue.sqlite"))) as connection:
        db.conn.execute("INSERT INTO users VALUES (?,?,?,?,?,?,?,?)",
                        (OWNER, "fixture", "fixture-owner", "owner@example.test", "Owner", "", "", ""))
        apply(connection)
        queue = QueueHistoryStore(
            SqliteD1(connection), full_context_bucket=LocalDiskR2(tmp_path / "results"),
            run_ownership=lambda run_id, user_id: user_id == OWNER and run_id in history.run_rows,
        )
        history = _HistoryWithQueue(queue)
        yield SimpleNamespace(db=db.conn, other=other, tokens=tokens, connection=connection,
                              queue=queue, history=history)


async def _token(stores, *, owner=OWNER):
    return (await stores.tokens.issue_token(user_id=owner, device_id=DEVICE, name="Fixture"))["token"]


async def _call_mcp(client, bearer, tool, arguments):
    headers = {"Authorization": "Bearer " + bearer, "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-11-25"}
    response = await asyncio.wait_for(client.post(MCP_GATEWAY_PATH, headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": tool, "arguments": arguments}}), timeout=10)
    body = response.json()
    assert response.status_code == 200 and "error" not in body, body.get("error")
    return body["result"]["structuredContent"]


async def _leave_pending(_dispatch_id):
    pass


def _dispatch_rows(stores):
    return [tuple(row) for row in stores.connection.execute(
        "SELECT dispatch_id, state, read_only FROM oracle_mesh_dispatch ORDER BY dispatch_id")]


def _job_callbacks(transport):
    return [call for call in transport.callbacks if call[0] != "context"]


async def _accept_result(queue, dispatch_id, *, report, script_arguments=(), kind="command", read_only=True,
                         content_is_image=None):
    row = await queue.oldest_pending_oracle_mesh_dispatch(short_only=read_only)
    assert row and row["dispatch_id"] == dispatch_id and row["kind"] == kind
    assert row["read_only"] == int(read_only)
    assert all(argument in row["command_text"] for argument in script_arguments)
    nonce = secrets.token_hex(32)
    assert await queue.claim_oracle_mesh_dispatch(
        dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest())
    text = report if isinstance(report, str) else json.dumps(report)
    data = text.encode()
    digest = hashlib.sha256(data).hexdigest()
    if content_is_image is None:
        assert await queue.consume_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce=nonce, node_ref=row["node_ref"])
        assert await queue.record_oracle_mesh_first_result(dispatch_id=dispatch_id, content_sha256=digest,
            content_bytes=len(data), termination="exited", exit_code=0)
    else:
        from app.oracle_mesh_result_receipt import receive_result_attempt
        wire = {"dispatch_id": dispatch_id, "nonce": nonce, "node_ref": row["node_ref"],
                "content_utf8": text, "content_sha256": digest, "content_bytes": len(data),
                "termination": "exited", "exit_code": 0, "content_is_image": content_is_image}
        error, attempt, raw = await receive_result_attempt(
            queue, wire, {"summary": "ok", "desktop_blob": None, "desktop_note": None})
        assert error is None and attempt is not None
        assert attempt["claim"] == "first" and raw == data
    message_id = result_message_id(conversation_id=CONVERSATION,
        command_id=row["command_id"], revision_ref=row["revision_ref"])
    await queue.store_oracle_mesh_command_result(user_id=OWNER, dispatch_id=dispatch_id,
        conversation_id=CONVERSATION, message_id=message_id, raw=text,
        expected_sha256=digest, expected_bytes=len(data))
    assert await queue.finish_oracle_mesh_dispatch(dispatch_id=dispatch_id, outcome="done")


@pytest.mark.asyncio
@pytest.mark.parametrize("filename, selectors, report, script_arguments", [
    pytest.param("sample.md", {"offset": 3500, "length": 20000},
        {"unit": "bytes", "size_bytes": 27000, "offset": 3500, "next_offset": 23500,
         "eof": False, "text": "b" * 20000},
        ("$offset=[int64]3500", "$length=[int64]20000"), id="bytes"),
    pytest.param("sample.txt", {"offset": 4000, "length": 1024},
        {"unit": "bytes", "size_bytes": 4000, "offset": 4000, "next_offset": 4000,
         "eof": True, "text": ""},
        ("$offset=[int64]4000", "$length=[int64]1024"), id="bytes-eof"),
    pytest.param("sample.md", {"start_line": 2, "line_count": 2},
        {"unit": "lines", "size_bytes": 40, "start_line": 2, "line_count": 2,
         "text": "second\nthird"},
        ("$startLine=[int64]2", "$lineCount=[int64]2"), id="lines"),
    pytest.param("sample.pdf", {"page": 2, "page_count": 1},
        {"unit": "pages", "size_bytes": 1200, "total_pages": 2, "page": 2, "page_count": 1,
         "pages": [{"page": 2, "text": "SECOND"}], "text": "[page 2]\nSECOND"},
        ("page=2;page_count=1",), id="pdf"),
    pytest.param("sample.xlsx", {"sheet": "Sheet2", "range": "B2:B2"},
        {"unit": "cells", "size_bytes": 4500, "sheet": "Sheet2", "range": "B2:B2", "cell_count": 1,
         "cells": [{"cell": "B2", "value": "TARGET"}], "text": "[Sheet2!B2] TARGET"},
        ("sheet='Sheet2';range='B2:B2'",), id="xlsx"),
])
async def test_each_mcp_range_creates_one_read_only_job_and_delivers_the_result(
    monkeypatch, pc_stores, filename, selectors, report, script_arguments,
):
    async def after_dispatch(dispatch_id):
        await _accept_result(pc_stores.queue, dispatch_id, script_arguments=script_arguments,
            report={"ok": True, "eof": True, "partial": False, "truncated": False,
                    "truncation_reason": None, "has_more": False, "next_cursor": None,
                    "source_complete": True, **report})

    app, transport = _chat_app(monkeypatch, pc_stores.history, after_dispatch, pc_stores.tokens)
    bearer = await _token(pc_stores)
    async with client_for(app) as client:
        accepted = await _call_mcp(client, bearer, "pc_read", {"path": f"{REGISTERED_ROOT}/{filename}", **selectors})
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        job_id = accepted["job_id"]
        outcome = await _call_mcp(client, bearer, "pc_read", {"job_id": job_id})
    assert len(transport.dispatches) == 1, (transport.callbacks, transport.diagnostics)
    wire, claim, dispatch_status = transport.dispatches[0]
    assert dispatch_status == 200
    assert claim["requested"] == claim["admitted"] == "files_chunk"
    assert claim["ops"] == ["read_chunk"]
    assert wire["op"] == "read_chunk" and wire["path"] == "MeshCentralTrial/" + filename
    assert wire["device_id"] == DEVICE
    assert {key: wire[key] for key in selectors} == selectors
    assert outcome["status"] == "completed", (outcome, transport.callbacks, transport.diagnostics)
    assert outcome["termination"] == "exited" and outcome["exit_code"] == 0
    assert _dispatch_rows(pc_stores) == [(job_id, "done", 1)]
    actual = json.loads(outcome["output"])
    assert {key: actual[key] for key in report} == report


@pytest.mark.asyncio
async def test_slow_read_replies_within_two_seconds_and_can_be_recovered(monkeypatch, pc_stores):
    app, transport = _chat_app(monkeypatch, pc_stores.history, _leave_pending, pc_stores.tokens)
    bearer = await _token(pc_stores)
    second_token = await _token(pc_stores)
    other_account = await _token(pc_stores, owner=pc_stores.other)
    arguments = {"path": f"{REGISTERED_ROOT}/whole.txt", "retry_key": "whole-read"}
    text = "complete file\n"
    async with client_for(app) as client:
        accepted = await asyncio.wait_for(_call_mcp(client, bearer, "pc_read", arguments), timeout=2)
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        job_id = accepted["job_id"]
        assert accepted["resume"] == {"tool": "pc_read", "argument": "job_id", "job_id": job_id}
        assert _job_callbacks(transport) == [("dispatch", 200, None)]
        assert _dispatch_rows(pc_stores) == [(job_id, "pending", 1)]
        for denied_bearer, tool in ((second_token, "pc_read"), (other_account, "pc_read"), (bearer, "pc_list")):
            refused = await _call_mcp(client, denied_bearer, tool, {"job_id": job_id})
            assert refused["status"] == "denied" and refused["code"] == "pc_job_not_owned"
        pending = await _call_mcp(client, bearer, "pc_read", {"job_id": job_id})
        assert pending["status"] == "running" and pending["job_id"] == job_id
        assert _job_callbacks(transport) == [("dispatch", 200, None), ("command_status", 200, None)]
        await _accept_result(pc_stores.queue, job_id, report=text, kind="read")
        result = await _call_mcp(client, bearer, "pc_read", {"job_id": job_id})
        assert result["status"] == "completed" and result["output"]["execution_confirmed"] is True
        assert result["output"]["output"] == text
        assert result["output"]["content_sha256"] == hashlib.sha256(text.encode()).hexdigest()

        # An audit write can fail after the queue commit. Retry can recover the receipt from that commit.
        pc_stores.db.execute("UPDATE padiem_mcp_audit SET job_receipt_sha256=NULL")
        repeated = await _call_mcp(client, bearer, "pc_read", arguments)
        assert repeated["status"] == "queued" and repeated["job_id"] == job_id
        collision = await _call_mcp(client, bearer, "pc_read", {**arguments, "path": f"{REGISTERED_ROOT}/other.txt"})
        assert collision["status"] == "denied" and collision["code"] == "pc_file_retry_conflict"
        assert len(transport.dispatches) == 1
        second_request = {**arguments, "retry_key": "second-read"}
        second, raced = await asyncio.gather(
            _call_mcp(client, bearer, "pc_read", second_request),
            _call_mcp(client, bearer, "pc_read", second_request),
        )
        assert second["status"] == "queued" and second["job_id"] != job_id
        assert raced["status"] == "queued" and raced["job_id"] == second["job_id"]
        await _accept_result(pc_stores.queue, second["job_id"], report=text, kind="read")
        assert (await _call_mcp(client, bearer, "pc_read", {"job_id": second["job_id"]}))["status"] == "completed"
        assert _dispatch_rows(pc_stores) == sorted([(job_id, "done", 1), (second["job_id"], "done", 1)])


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, extra, mode", [
    ("pc_search", {"recursive": True}, "name"),
    ("pc_search_contents", {}, "content"),
])
async def test_slow_search_replies_within_two_seconds_and_reads_the_final_page(
    monkeypatch, pc_stores, tool, extra, mode,
):
    app, transport = _chat_app(monkeypatch, pc_stores.history, _leave_pending, pc_stores.tokens)
    bearer = await _token(pc_stores)
    entry = {"path": "docs/needle.txt", "size_bytes": 12, "content_state": "matched",
             "modified_utc": "2026-11-01T00:00:00Z", "line": 2, "snippet": "needle", "reason": ""}
    report = {"ok": True, "engine": "bounded-stream", "office": "none", "count": 1, "entries": [entry],
              "status": "completed", "truncation_reason": "none", "has_more": False,
              "continuation_allowed": False, "next_cursor": None}
    async with client_for(app) as client:
        accepted = await asyncio.wait_for(_call_mcp(client, bearer, tool,
            {"query": "needle", "retry_key": "find-needle", **extra}), timeout=2)
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        job_id = accepted["job_id"]
        assert accepted["resume"] == {"tool": tool, "argument": "job_id", "job_id": job_id}
        assert _dispatch_rows(pc_stores) == [(job_id, "pending", 1)]
        assert _job_callbacks(transport) == [("dispatch", 200, None)]
        await _accept_result(pc_stores.queue, job_id, report=report)
        result = await _call_mcp(client, bearer, tool, {"job_id": job_id})
    assert result["status"] == "completed", (result, transport.callbacks, transport.diagnostics)
    output = result["output"]
    assert output["query"] == "needle" and output["mode"] == mode and output["entries"] == [entry]
    assert output["has_more"] is False and "next_cursor" not in output
    assert _dispatch_rows(pc_stores) == [(job_id, "done", 1)]


@pytest.mark.asyncio
async def test_list_receipt_and_cursor_are_separate_continuations(monkeypatch, pc_stores):
    app, transport = _chat_app(monkeypatch, pc_stores.history, _leave_pending, pc_stores.tokens)
    bearer = await _token(pc_stores)
    cursor = "walk_" + "a" * 32
    arguments = {"path": REGISTERED_ROOT, "depth": 4}
    entries = [
        {"Name": name, "Length": 3, "relative_path": "a/b/c/" + name, "depth": 4}
        for name in ("first.txt", "second.txt")
    ]
    async with client_for(app) as client:
        accepted = await _call_mcp(client, bearer, "pc_list", arguments)
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        job_id = accepted["job_id"]
        await _accept_result(pc_stores.queue, job_id, report={
            "ok": True, "offset": 0, "has_more": True, "next_cursor": cursor, "items": entries[:1],
        })
        first = await _call_mcp(client, bearer, "pc_list", {"job_id": job_id})
        assert first["status"] == "completed" and first["output"]["next_cursor"] == cursor
        assert first["output"]["has_more"] is True
        following = await _call_mcp(client, bearer, "pc_list", {**arguments, "cursor": cursor})
        assert following["status"] == "queued" and following["job_id"] != job_id
        await _accept_result(pc_stores.queue, following["job_id"], report={
            "ok": True, "offset": 1, "has_more": False, "next_cursor": None, "items": entries[1:],
        })
        last = await _call_mcp(client, bearer, "pc_list", {"job_id": following["job_id"]})
    assert last["status"] == "completed" and last["output"]["has_more"] is False
    assert last["output"]["total"] == 2
    assert [row["name"] for page in (first, last) for row in page["output"]["items"]] == [
        "first.txt", "second.txt",
    ]
    assert transport.dispatches[1][0]["cursor"] == cursor


def _mutation_report(op):
    digest = hashlib.sha256(b"new").hexdigest()
    evidence = {"version": 1, "status": "observed", "source_exists": True,
                "target_exists": True, "target_is_file": True, "target_bytes": 3,
                "target_sha256": digest}
    account = {"op": op, "ok": True, "bytes": 3, "verification": evidence}
    if op == "edit":
        evidence.update(edit_verified=True, backup_exists=True, backup_is_file=True)
        account.update(replacement_count=1, line_start=1, line_end=1,
                       before_context="old", after_context="new", newline_converted=False,
                       truncated=False, backup="backup.txt", edit_expected_sha256=digest)
    return "PADIEM_PC_ACCOUNT=" + base64.b64encode(json.dumps(account).encode()).decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("admin, op", [
    pytest.param(False, "write", id="member-write-approval"),
    pytest.param(False, "edit", id="member-edit-48"),
    pytest.param(True, "edit", id="admin-edit-48"),
])
async def test_mutation_queue_requires_member_approval_and_preserves_edit_scope(
    monkeypatch, pc_stores, admin, op,
):
    app, transport = _chat_app(monkeypatch, pc_stores.history, _leave_pending, pc_stores.tokens, admin=admin)
    tool = "pc_" + op
    material = {"content": "new"} if op == "write" else {"old_text": "old", "new_text": "new"}
    arguments = {"path": f"{REGISTERED_ROOT}/notes.txt", "retry_key": "change-notes", **material}
    bearer = await _token(pc_stores)
    async with client_for(app) as client:
        if not admin:
            waiting = await _call_mcp(client, bearer, tool, arguments)
            assert waiting["status"] == "confirmation_required", (waiting, transport.diagnostics)
            assert "job_id" not in waiting and not _dispatch_rows(pc_stores)
            approval, = await pc_stores.tokens.list_approvals(user_id=OWNER)
            assert approval["id"] == waiting["approval_id"]
            assert await pc_stores.tokens.decide_approval(user_id=OWNER, approval_id=approval["id"],
                request_digest=approval["request_digest"], decision="approve")
        accepted = await _call_mcp(client, bearer, tool, arguments)
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        job_id = accepted["job_id"]
        assert accepted["resume"]["tool"] == tool
        replay = await _call_mcp(client, bearer, tool, arguments)
        assert replay["status"] == "queued" and replay["job_id"] == job_id
        assert _job_callbacks(transport) == [("dispatch", 200, None)]
        wire, claim, _ = transport.dispatches[0]
        assert wire["op"] == op and wire["mcp_job_result"] is True
        if op == "edit":
            assert claim["requested"] == claim["admitted"] == "files_edit"
            assert claim["ops"] == ["edit"]
        assert await pc_stores.tokens.list_approvals(user_id=OWNER) == []
        await _accept_result(pc_stores.queue, job_id, report=_mutation_report(op), read_only=False)
        result = await _call_mcp(client, bearer, tool, {"job_id": job_id})
    assert result["status"] == "completed", result
    assert result["action_verification"]["status"] == "verified"
    output = json.loads(result["output"])
    assert output["ok"] is True and output["op"] == op
    if op == "edit":
        assert output["replacement_count"] == 1 and output["after_context"] == "new"
    assert len(transport.dispatches) == 1


@pytest.mark.parametrize("selectors", [
    {"offset": 3500}, {"start_line": 2}, {"page_count": 1}, {"sheet": "Sheet2"},
    {"offset": 0, "length": 1, "start_line": 1, "line_count": 1},
    {"page": 1, "page_count": 1, "sheet": "Sheet2", "range": "B2:B2"},
    {"start_line": True, "line_count": 1},
])
def test_invalid_mcp_range_shape_is_refused_at_intake(selectors):
    assert not validate_tool_arguments("pc_read", {"path": "sample.md", **selectors})


@pytest.mark.asyncio
@pytest.mark.parametrize("side, fail_decode, content_is_image", [
    (512, False, None), (836, False, None), (512, True, True),
    (512, False, True), (836, False, True),
])
async def test_png_queue_to_full_mcp_response(monkeypatch, pc_stores, side, fail_decode, content_is_image):
    from PIL import Image
    from padiem_ai_core.pc_tool_limits import IMAGE_BYTE_CAP_MEMBER

    image = Image.frombytes("RGB", (side, side), random.Random(side).randbytes(side * side * 3))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    png = stream.getvalue()
    if fail_decode:
        def fail(*args, **kwargs):
            raise OSError("synthetic decoder failure")
        monkeypatch.setattr(Image, "open", fail)
    app, transport = _chat_app(monkeypatch, pc_stores.history, _leave_pending, pc_stores.tokens, admin=False)
    bearer = await _token(pc_stores)
    async with client_for(app) as client:
        accepted = await _call_mcp(client, bearer, "pc_read", {"path": f"{REGISTERED_ROOT}/picture.png"})
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        envelope = "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(png).decode("ascii")
        await _accept_result(pc_stores.queue, accepted["job_id"], report=envelope, kind="read",
                             content_is_image=content_is_image)
        response = await client.post(MCP_GATEWAY_PATH, headers={
            "Authorization": "Bearer " + bearer, "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "pc_read", "arguments": {"job_id": accepted["job_id"]}}})
    assert response.status_code == 200, (response.text[:1000], transport.diagnostics[-1000:])
    result = response.json()["result"]
    images = [item for item in result["content"] if item["type"] == "image"]
    if fail_decode:
        assert result["isError"] is True
        assert not images
        assert "보내지 못" in json.dumps(result["content"], ensure_ascii=False)
    else:
        assert result["isError"] is False, (result, transport.callbacks, transport.diagnostics[-1000:])
        assert len(images) == 1
        decoded = base64.b64decode(images[0]["data"], validate=True)
        assert len(decoded) <= IMAGE_BYTE_CAP_MEMBER
        assert len(decoded) < len(png)
        from app.oracle_mesh_engine_output import _pc_image_projection
        _, expected = _pc_image_projection(envelope)
        assert images[0]["mimeType"] == expected["mimeType"] == "image/jpeg"
        assert images[0]["data"] == expected["data"]
        with Image.open(io.BytesIO(decoded)) as delivered:
            assert delivered.size == image.size
            delivered.verify()
        assert images[0]["data"] not in json.dumps(result["structuredContent"])
        print(f"queued_png={len(png)} image_bytes={len(decoded)} base64_bytes={len(images[0]['data'])} mcp_bytes={len(response.content)}")


@pytest.mark.asyncio
@pytest.mark.parametrize("envelope", ["PADIEM_IMAGE_CONTENT:image/png:not!base64", "PADIEM_IMAGE_CONTENT:image/png:", "PADIEM_IMAGE_CONTENT:image/unknown:YWJj"])
async def test_malformed_image_envelope_is_not_a_success(monkeypatch, pc_stores, envelope):
    app, transport = _chat_app(monkeypatch, pc_stores.history, _leave_pending, pc_stores.tokens, admin=False)
    bearer = await _token(pc_stores)
    async with client_for(app) as client:
        accepted = await _call_mcp(client, bearer, "pc_read", {"path": f"{REGISTERED_ROOT}/picture.png"})
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        await _accept_result(pc_stores.queue, accepted["job_id"], report=envelope, kind="read",
                             content_is_image=True)
        response = await client.post(MCP_GATEWAY_PATH, headers={
            "Authorization": "Bearer " + bearer, "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "pc_read", "arguments": {"job_id": accepted["job_id"]}}})
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is True
    assert not any(item["type"] == "image" for item in result["content"])
    assert "보내지 못" in result["content"][0]["text"]
    assert envelope not in json.dumps(result, ensure_ascii=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("tagged", [False, True])
async def test_text_file_starting_with_image_prefix_is_preserved(monkeypatch, pc_stores, tagged):
    if tagged:
        from PIL import Image
        stream = io.BytesIO()
        Image.new("RGB", (8, 8)).save(stream, format="PNG")
        text = "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(stream.getvalue()).decode("ascii")
    else:
        text = "PADIEM_IMAGE_CONTENT:image/png:not!base64"
    app, transport = _chat_app(monkeypatch, pc_stores.history, _leave_pending, pc_stores.tokens, admin=False)
    bearer = await _token(pc_stores)
    async with client_for(app) as client:
        accepted = await _call_mcp(client, bearer, "pc_read", {"path": f"{REGISTERED_ROOT}/notes.txt"})
        assert accepted["status"] == "queued", (accepted, transport.callbacks, transport.diagnostics)
        await _accept_result(pc_stores.queue, accepted["job_id"], report=text, kind="read",
                             content_is_image=False if tagged else None)
        response = await client.post(MCP_GATEWAY_PATH, headers={
            "Authorization": "Bearer " + bearer, "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25"}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "pc_read", "arguments": {"job_id": accepted["job_id"]}}})
    result = response.json()["result"]
    assert result["isError"] is False
    assert not any(item["type"] == "image" for item in result["content"])
    assert result["structuredContent"]["status"] == "completed"
    assert result["structuredContent"]["output"]["content"] == text
