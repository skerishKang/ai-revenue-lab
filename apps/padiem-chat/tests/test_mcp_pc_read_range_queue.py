"""Drive the public MCP route through Engine signing and the real SQLite queue."""

from __future__ import annotations

import asyncio
from contextlib import closing, suppress
import hashlib
import json
import os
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
from _support.mcp_gateway_execution import DEVICE, harness
from _support.pc_read_dispatch import (
    CONVERSATION, OWNER, SECRET, SUBJECT, WORKSPACE, _History, _owner_link, _state,
)

REPO = Path(__file__).resolve().parents[3]
ENGINE = REPO / "apps/padiem-ai-engine"
QUEUE = REPO / "apps/padiem-mesh-queue"
SIGNED_PATH = "/internal/chat/engine-pc-files"
REGISTERED_ROOT = "E:/range-fixture"
BEARER = "mcp_" + "b" * 32
TOKEN_ID = "mcp_" + "c" * 32


class _TokenStore:
    async def authenticate(self, token):
        if token != BEARER:
            return None
        return {"user_id": OWNER, "device_id": DEVICE, "token_id": TOKEN_ID, "name": "Fixture"}

    async def audit(self, **_kwargs):
        pass

    async def consume_matching_approval(self, **_kwargs):
        return None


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

    def __init__(self, app, after_dispatch):
        self.app = app
        self.after_dispatch = after_dispatch
        self.dispatches = []
        self.callbacks = []
        self.diagnostics = ''

    async def request(self, *, method, url, headers, body):
        assert method == "POST" and url.endswith("/internal/v1/orchestrate")
        gateway = json.loads(body)["pc_gateway"]
        assert gateway["unbounded_wait"] is True and gateway["confirm_writes"] is False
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
            await child.wait()
            self.diagnostics = (await stderr).decode()


def _chat_app(monkeypatch, history, after_dispatch):
    harness(monkeypatch)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    link = _owner_link(DEVICE, root_path=REGISTERED_ROOT)
    state = _state(monkeypatch, history, links=[link])

    async def public_owner(request, user_id):
        session = await state.control_plane_identity_authority.resolve_current_auth_session(
            product_id="b62", product_user_id=user_id,
        )
        return session, SUBJECT, WORKSPACE

    async def link_for(*, user_id, mesh_node_id):
        return link if user_id == OWNER and mesh_node_id == DEVICE else None

    async def is_admin(*, user_id):
        return user_id == OWNER

    monkeypatch.setattr(mcp_gateway_execution, "_resolve_chat_owner", public_owner)
    state.pc_device_pairing_store.link_for = link_for
    app = Starlette(routes=[
        Route(MCP_GATEWAY_PATH, mcp_gateway_endpoint, methods=["POST"]),
        Route(SIGNED_PATH, oracle_mesh_engine_chat_files_call, methods=["POST"]),
    ])
    for name, value in vars(state).items():
        setattr(app.state, name, value)
    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=is_admin)
    app.state.mcp_gateway_store = _TokenStore()
    app.state.mcp_gateway_executor = mcp_gateway_execution.execute_mcp_pc_tool
    transport = _EngineTransport(app, after_dispatch)
    app.state.orchestration_bridge = B62EngineOrchestrationBridge(
        client=PadiemAiEngineClient(transport=transport, app_id="padiem-chat",
            caller_id="padiem-chat", credential="fixture" * 8), store=object(),
    )
    return app, transport


async def _accept_result(queue, dispatch_id, *, report, script_arguments):
    row = await queue.oldest_pending_oracle_mesh_dispatch(short_only=True)
    assert row and row["dispatch_id"] == dispatch_id and row["kind"] == "command"
    assert all(argument in row["command_text"] for argument in script_arguments)
    nonce = secrets.token_hex(32)
    assert await queue.claim_oracle_mesh_dispatch(
        dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest())
    assert await queue.consume_oracle_mesh_dispatch(
        dispatch_id=dispatch_id, nonce=nonce, node_ref=row["node_ref"])
    text = json.dumps(report)
    data = text.encode()
    digest = hashlib.sha256(data).hexdigest()
    assert await queue.record_oracle_mesh_first_result(dispatch_id=dispatch_id, content_sha256=digest,
        content_bytes=len(data), termination="exited", exit_code=0)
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
    monkeypatch, tmp_path, filename, selectors, report, script_arguments,
):
    monkeypatch.syspath_prepend(str(QUEUE))
    from background_history import QueueHistoryStore
    from schema import apply

    with closing(connect(str(tmp_path / "queue.sqlite"))) as connection:
        apply(connection)
        queue = QueueHistoryStore(SqliteD1(connection), full_context_bucket=LocalDiskR2(tmp_path / "results"),
                                  run_ownership=lambda run_id, user_id: user_id == OWNER and run_id in history.run_rows)
        history = _HistoryWithQueue(queue)

        async def after_dispatch(dispatch_id):
            await _accept_result(queue, dispatch_id, script_arguments=script_arguments,
                report={"ok": True, "eof": True, "partial": False, "truncated": False,
                        "truncation_reason": None, "has_more": False, "next_cursor": None,
                        "source_complete": True, **report})

        app, transport = _chat_app(monkeypatch, history, after_dispatch)
        async with client_for(app) as client:
            response = await client.post(MCP_GATEWAY_PATH, headers={
                "Authorization": "Bearer " + BEARER, "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "pc_read",
                     "arguments": {"path": f"{REGISTERED_ROOT}/{filename}", **selectors}}})
        assert response.status_code == 200, response.json().get("error")
        assert len(transport.dispatches) == 1, (transport.callbacks, transport.diagnostics)
        wire, claim, dispatch_status = transport.dispatches[0]
        assert dispatch_status == 200
        assert claim["requested"] == claim["admitted"] == "files_chunk"
        assert claim["ops"] == ["read_chunk"]
        assert wire["op"] == "read_chunk" and wire["path"] == "MeshCentralTrial/" + filename
        assert wire["device_id"] == DEVICE
        assert {key: wire[key] for key in selectors} == selectors
        outcome = response.json()["result"]["structuredContent"]
        assert outcome["status"] == "completed", (outcome.get("output"), transport.callbacks, transport.diagnostics)
        output = outcome["output"]
        assert output["execution_confirmed"] is True
        rows = connection.execute("SELECT dispatch_id, state, read_only FROM oracle_mesh_dispatch").fetchall()
        assert [tuple(row) for row in rows] == [(output["dispatch_id"], "done", 1)]
        actual = json.loads(output["output"])
        assert {key: actual[key] for key in report} == report


@pytest.mark.parametrize("selectors", [
    {"offset": 3500}, {"start_line": 2}, {"page_count": 1}, {"sheet": "Sheet2"},
    {"offset": 0, "length": 1, "start_line": 1, "line_count": 1},
    {"page": 1, "page_count": 1, "sheet": "Sheet2", "range": "B2:B2"},
    {"start_line": True, "line_count": 1},
])
def test_invalid_mcp_range_shape_is_refused_at_intake(selectors):
    assert not validate_tool_arguments("pc_read", {"path": "sample.md", **selectors})
