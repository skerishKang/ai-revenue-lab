"""MCP receipt and replay through the HTTP gateway and durable queue."""
from __future__ import annotations

import asyncio
import base64
import base64
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(QUEUE_ROOT))

import schema
from service import create_app

from app import mcp_gateway_execution as execution
from app import mcp_gateway_shell as shell_gateway
from app import member_grade_access, pc_work_context
from app import oracle_mesh_read_return_routes as mesh
from app.claw_local_task_result_projection import result_message_id
from app.control_plane_identity_shadow import IdentityShadowRecord
from app.d1_sqlite import SqliteD1, connect
from app.history import D1HistoryStore
from app.local_r2 import LocalDiskR2
from app.mcp_gateway_store import D1McpGatewayStore
from app.mcp_gateway_transport import LEGACY_PROTOCOL_VERSION, MCP_GATEWAY_PATH, mcp_gateway_endpoint
from app.oracle_mesh_lease_renew_routes import ORACLE_MESH_READ_RENEW_PATH
from app.oracle_mesh_shell_input import SHELL_INPUT_PATH, fetch_shell_input, shell_input_ref
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueStoreClient
from padiem_control_plane.auth_sessions import AuthSessionSnapshot
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
DEVICE = "node//receipt-fixture"
WORKSPACE = "fixture-workspace"
SERVICE_PROOF = "fixture-queue-service-proof"
CHANNEL_PROOF = "fixture-mesh-channel-proof"
COMMAND = "Start-Sleep -Seconds 130; Write-Output 'receipt-complete'"
EXPECTED_OUTPUT = "receipt-complete"


SUBJECT = "sub_" + "c" * 32
SESSION = "fixture-session"
B54_SESSION = "fixture-b54-session"
B54_PRODUCT = "b54-padiem-claw"


class _Pairing:
    async def is_managed_link(self, *, user_id, mesh_node_id):
        return user_id == OWNER and mesh_node_id == DEVICE

    async def link_for(self, *, user_id, mesh_node_id):
        if user_id in {OWNER, OTHER} and mesh_node_id == DEVICE:
            return {"mesh_node_id": DEVICE}
        return None

    async def list_helper_update_preferences(self, *, user_id):
        """#9976: the owner's active PC link, read the way the strict check reads it."""
        if user_id != OWNER:
            return []
        return [{"link_id": "fixture-link", "mesh_node_id": DEVICE}]


class _Identity:
    """Canonical identity authority with the owner's active session per product."""

    async def resolve_connector_owner_scope(self, *, session_id):
        assert session_id in {SESSION, B54_SESSION}
        return {"account_ref": OWNER, "workspace_ref": WORKSPACE}

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        assert product_user_id == OWNER
        return _owner_snapshot(
            product_id=product_id,
            session_id=SESSION if product_id == "b62" else B54_SESSION,
        )

    async def resolve_auth_session(self, *, session_id):
        assert session_id in {SESSION, B54_SESSION}
        return _owner_snapshot(
            product_id="b62" if session_id == SESSION else B54_PRODUCT,
            session_id=session_id,
        )


def _owner_snapshot(*, product_id, session_id):
    now = datetime.now(timezone.utc)
    return AuthSessionSnapshot(
        session_id=session_id, product_id=product_id,
        subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
        issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1),
        tenant_id=WORKSPACE,
    )


class _IdentityShadowStore:
    """In-memory projection of the owner's active canonical session pointer."""

    def __init__(self):
        now = datetime.now(timezone.utc)
        self.record = IdentityShadowRecord(
            product_user_id=OWNER, canonical_subject_id=SUBJECT,
            auth_session_id=SESSION, session_revision=1, session_state="active",
            session_expires_at=now + timedelta(hours=1), observed_at=now,
        )

    async def save_projection(self, bridged):
        session = bridged.auth_session
        self.record = IdentityShadowRecord(
            product_user_id=bridged.product_user_id,
            canonical_subject_id=bridged.canonical_subject.subject_id,
            auth_session_id=session.session_id, session_revision=session.revision,
            session_state=session.state.value, session_expires_at=session.expires_at,
            observed_at=datetime.now(timezone.utc),
        )

    async def load_projection(self, product_user_id):
        if self.record.product_user_id == product_user_id:
            return self.record
        return None


@pytest.fixture(autouse=True)
def _short_shell_read_wait(monkeypatch):
    """Keep the running-read page request, without the 20s reply window in the test."""
    monkeypatch.setattr(shell_gateway, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.2)


@pytest.fixture
def receipt_system(tmp_path, monkeypatch):
    async def admin(_request, _uid):
        return True

    async def system_admin(*, user_id):
        return user_id == OWNER

    async def owner(_request, uid):
        return SimpleNamespace(session_id="fixture-session", tenant_id="fixture-tenant"), uid, WORKSPACE

    async def context(_request, **kwargs):
        assert kwargs["selected_device_id"] == kwargs["execution_device_id"] == DEVICE
        return SimpleNamespace(selection_offline=False, selected_device_id=DEVICE,
                               selected_confirmed=True, tool_available=True, execution_device_id=DEVICE)

    async def grant(_request, _session, *, device_id, owner_ref, denied_reason):
        return device_id == DEVICE and owner_ref == OWNER

    monkeypatch.setattr(member_grade_access, "is_model_admin", admin)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    monkeypatch.setattr(execution, "_resolve_chat_owner", owner)
    monkeypatch.setattr(execution, "resolve_pc_work_context", context)
    monkeypatch.setattr(pc_work_context, "resolve_pc_work_context", context)
    monkeypatch.setattr(execution, "_check_mesh_grant", grant)

    with (
        closing(connect(str(tmp_path / "chat.db"))) as chat_db,
        closing(connect(str(tmp_path / "queue.db"))) as queue_db,
        ExitStack() as restarts,
    ):
        # Use the Chat schema without loading the local server and its crypto adapter.
        migrations = QUEUE_ROOT.parent / "padiem-chat" / "migrations"
        for migration in sorted(migrations.glob("*.sql")):
            chat_db.executescript(migration.read_text(encoding="utf-8"))
        now = "2026-01-01T00:00:00Z"
        chat_db.executemany(
            "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
            "VALUES (?, 'google', ?, ?, ?, ?)",
            [(uid, uid, "owner@example.invalid", now, now) for uid in (OWNER, OTHER)],
        )
        schema.apply(queue_db)
        ownership = [{
            "account_ref": OWNER, "device_id": DEVICE, "node_ref": DEVICE,
            "root_ref": "fixture-root", "path_relative": "fixture.txt",
            "file_path": "C:/fixture/fixture.txt", "command_exec": True,
        }]
        def queue_app(connection):
            return create_app(
                connection=connection, channel_secret=CHANNEL_PROOF, ownership_map=json.dumps(ownership),
                service_secret=SERVICE_PROOF, output_directory=str(tmp_path / "outputs"),
                mcp_pc_session_enabled=True,
            )

        queue = queue_app(queue_db)
        def queue_binding():
            return QueueStoreClient(
                origin="https://queue.invalid", service_secret=SERVICE_PROOF,
                client_factory=lambda **kwargs: httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=queue), **kwargs),
            )
        queue_client = queue_binding()
        db = SqliteD1(chat_db)
        history = D1HistoryStore(db, full_context_bucket=LocalDiskR2(tmp_path / "originals"))
        chat = Starlette(routes=[
            Route(MCP_GATEWAY_PATH, mcp_gateway_endpoint, methods=["POST"]),
            Route(SHELL_INPUT_PATH, fetch_shell_input, methods=["POST"]),
        ])
        chat.state.settings = SimpleNamespace(
            mcp_pc_shell_enabled=True, mcp_pc_shell_user_mode_enabled=True, mcp_pc_session_enabled=True,
            public_base_url="https://chat.example.invalid",
        )
        chat.state.queue_client = queue_client
        chat.state.history_store = QueueForwardingHistoryStore(history, queue_client)
        chat.state.mcp_gateway_store = D1McpGatewayStore(db)
        chat.state.mcp_gateway_executor = execution.execute_mcp_pc_tool
        chat.state.pc_device_pairing_store = _Pairing()
        chat.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=system_admin)
        chat.state.control_plane_identity_authority = _Identity()
        # #9976: the strict owner cross-check re-reads both canonical sessions.
        chat.state.identity_shadow_store = _IdentityShadowStore()
        chat.state.oracle_mesh_return_source = queue.state.oracle_mesh_return_source
        system = SimpleNamespace(chat=chat, queue=queue, chat_db=chat_db, queue_db=queue_db, history=history)

        def restart_queue():
            nonlocal queue
            system.queue_db.close()
            revived_db = restarts.enter_context(closing(connect(str(tmp_path / "queue.db"))))
            queue = queue_app(revived_db)
            system.queue, system.queue_db = queue, revived_db

        system.restart_queue = restart_queue
        yield system


async def _call(client, token, name, arguments, request_id):
    response = await client.post(MCP_GATEWAY_PATH, headers={
        "authorization": "Bearer " + token,
        "mcp-protocol-version": LEGACY_PROTOCOL_VERSION,
        "accept": "application/json, text/event-stream",
    }, json={
        "jsonrpc": "2.0", "method": "tools/call", "id": request_id,
        "params": {"name": name, "arguments": arguments},
    })
    assert response.status_code == 200, response.json()
    return response.json()["result"]["structuredContent"]


async def _claim(client):
    response = await client.post(mesh.ORACLE_MESH_READ_POLL_PATH,
                                 headers={mesh.ORACLE_MESH_CHANNEL_HEADER: CHANNEL_PROOF}, json={})
    assert response.status_code == 200, response.json()
    return response.json()["dispatch"]


async def _claim_pages_only(client):
    """Drain what the PC is handed now: only page requests that owner reads of a running job staged.

    A read of a running detached job asks the PC for one page of its output (#9124 item 11
    part 2). Such a request is read-only, carries its own page fields and never hands the job
    out again. Returns how many page requests were handed out.
    """
    handed = 0
    while (claim := await _claim(client)) is not None:
        assert claim["kind"] == "command" and claim["read_only"] is True, claim
        assert claim["tool_request_ref"].startswith("page_") and claim["page"]["job_id"], claim
        handed += 1
    return handed


async def _renew_while_running(queue_store, claim):
    while True:
        await asyncio.sleep(25)
        assert await queue_store.renew_oracle_mesh_claim(
            dispatch_id=claim["dispatch_id"],
            nonce_sha256=hashlib.sha256(claim["nonce"].encode()).hexdigest(),
        )


async def _run_command(queue_store, claim, material, released, record_property):
    if os.environ.get("PADIEM_SHELL_RECEIPT_RUN_COMMAND") != "1":
        # Keep the executor active during the replay in the fast CI test.
        await released.wait()
        return EXPECTED_OUTPUT

    # The CGI end-to-end timing run executes the delivered, silent command.
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        "powershell", "-NoProfile", "-NonInteractive", "-Command", material["command"],
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    process_output = asyncio.create_task(process.communicate())
    renewal = asyncio.create_task(_renew_while_running(queue_store, claim))
    try:
        async with asyncio.timeout(160):
            finished, _ = await asyncio.wait({process_output, renewal}, return_when=asyncio.FIRST_COMPLETED)
            if renewal in finished:
                renewal.result()
            stdout, stderr = process_output.result()
        assert process.returncode == 0 and not stderr
        elapsed = time.monotonic() - started
        assert elapsed >= 130
        record_property("silent_command_seconds", round(elapsed, 3))
        return stdout.decode().strip()
    finally:
        renewal.cancel()
        await asyncio.gather(renewal, return_exceptions=True)
        if process.returncode is None:
            process.kill()
        await process_output


async def _settle(system, claim, output, *, exit_code=0, action="pc_files_query"):
    queue = system.queue.state.history_store
    job_id = claim["dispatch_id"]
    accepted = await queue.consume_oracle_mesh_dispatch(dispatch_id=job_id, nonce=claim["nonce"])
    assert accepted["claim"] == "first"
    raw = output.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    assert await queue.record_oracle_mesh_first_result(
        dispatch_id=job_id, content_sha256=digest, content_bytes=len(raw), termination="exited", exit_code=exit_code,
    )
    run = await system.history.get_claw_run(OWNER, claim["run_id"])
    message_id = result_message_id(
        conversation_id=run["conversation_id"], command_id=claim["command_id"], revision_ref=claim["revision_ref"],
    )
    await system.history.store_oracle_mesh_command_result(
        user_id=OWNER, dispatch_id=job_id, conversation_id=run["conversation_id"], message_id=message_id,
        raw=output, expected_sha256=digest, expected_bytes=len(raw),
    )
    outcome = "failed" if exit_code else "done"
    assert await queue.finish_oracle_mesh_dispatch(dispatch_id=job_id, outcome=outcome)
    await system.history.record_claw_run(
        OWNER, claim["run_id"], "web", action, "Fixture command",
        "failed" if exit_code else "completed",
    )


def test_silent_shell_keeps_one_dispatch_after_lost_receipt(receipt_system, monkeypatch, record_property):
    system = receipt_system

    async def run():
        store = system.chat.state.mcp_gateway_store
        token = (await store.issue_token(user_id=OWNER, device_id=DEVICE, name="Primary"))["token"]
        other_token = (await store.issue_token(user_id=OTHER, device_id=DEVICE, name="Other owner"))["token"]
        second_token = (await store.issue_token(user_id=OWNER, device_id=DEVICE, name="Other connection"))["token"]
        first_acceptance = asyncio.Event()
        original_audit = store.audit
        reject_final_audit = False

        async def interrupt_first_receipt(**fields):
            if fields.get("job_receipt_id"):
                if not first_acceptance.is_set():
                    first_acceptance.set()
                    await asyncio.Future()
                if reject_final_audit:
                    raise OSError("final audit temporarily unavailable")
            return await original_audit(**fields)

        monkeypatch.setattr(store, "audit", interrupt_first_receipt)
        arguments = {"command": COMMAND, "mode": "user", "retry_key": "silent-command"}
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.invalid") as chat,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid") as queue,
        ):
            started = time.monotonic()
            first = asyncio.create_task(_call(chat, token, "pc_shell", {**arguments, "wait_seconds": 600}, 1))
            try:
                await asyncio.wait_for(first_acceptance.wait(), timeout=25)
                record_property("initial_receipt_ready_seconds", round(time.monotonic() - started, 3))
            finally:
                first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first

            claim = await _claim(queue)
            assert claim["background"] is True and claim["device_id"] == DEVICE
            material = json.loads(claim["command_text"])
            assert material["command"] == COMMAND and material["timeout_seconds"] == 0
            release = asyncio.Event()
            worker = asyncio.create_task(_run_command(
                system.queue.state.history_store, claim, material, release, record_property,
            ))
            try:
                started = time.monotonic()
                reply, concurrent = await asyncio.wait_for(asyncio.gather(
                    _call(chat, token, "pc_shell", {**arguments, "wait_seconds": 600}, 2),
                    _call(chat, token, "pc_shell_start", arguments, 3),
                ), timeout=25)
                record_property("retried_receipt_seconds", round(time.monotonic() - started, 3))
                job_id = claim["dispatch_id"]
                # #9124: the worker has claimed the job and is running it, so the retried pc_shell
                # says "running" like pc_shell_read below. Admission (pc_shell_start) stays "queued".
                assert (reply["status"], reply["job_id"]) == ("running", job_id)
                assert (concurrent["status"], concurrent["job_id"]) == ("queued", job_id)
                assert not worker.done()
                assert await _claim(queue) is None

                owner_read = await _call(chat, token, "pc_shell_read", {"job_id": job_id}, 4)
                assert (owner_read["status"], owner_read["output"]) == ("running", "")
                for index, stranger in enumerate((other_token, second_token), start=5):
                    refused = await _call(chat, stranger, "pc_shell_read", {"job_id": job_id}, index)
                    assert refused["status"] == "denied" and "output" not in refused
                conflict = await _call(
                    chat, token, "pc_shell_start", {**arguments, "command": "Write-Output 'different'"}, 7,
                )
                assert (conflict["status"], conflict["code"]) == ("denied", "pc_shell_retry_conflict")
                assert "job_id" not in conflict

                reject_final_audit = True
                unsettled = await _call(chat, token, "pc_shell_start", arguments, 11)
                reject_final_audit = False
                assert unsettled["code"] == "mcp_audit_final_failed" and "job_id" not in unsettled
                still_running = await _call(chat, token, "pc_shell_read", {"job_id": job_id}, 12)
                assert still_running["status"] == "running"
            finally:
                release.set()
                output = await worker

            await _settle(system, claim, output)
            final = await _call(chat, token, "pc_shell_read", {"job_id": job_id}, 8)
            assert (final["status"], final["job_id"], final["output"]) == ("completed", job_id, EXPECTED_OUTPUT)
            repeated = await _call(chat, token, "pc_shell", arguments, 9)
            assert (repeated["status"], repeated["job_id"], repeated["output"]) == (
                "completed", job_id, EXPECTED_OUTPUT,
            )
            # Two owner reads of the running job each staged one page request; the strangers'
            # reads staged none. The job itself is still the one dispatch that is not a page.
            assert await _claim_pages_only(queue) <= 2
            assert system.queue_db.execute(
                "SELECT COUNT(*) FROM oracle_mesh_dispatch WHERE tool_request_ref LIKE 'page_%'",
            ).fetchone()[0] == 2
            assert system.queue_db.execute(
                "SELECT COUNT(*) FROM oracle_mesh_dispatch WHERE tool_request_ref NOT LIKE 'page_%'",
            ).fetchone()[0] == 1
            assert system.chat_db.execute("SELECT COUNT(*) FROM messages WHERE role='user'").fetchone()[0] == 1
            assert (await system.history.get_claw_run(OWNER, claim["run_id"]))["status"] == "completed"

            started = time.monotonic()
            fresh = await asyncio.wait_for(_call(
                chat, token, "pc_shell", {**arguments, "retry_key": "fresh-command"}, 10,
            ), timeout=25)
            record_property("fresh_receipt_seconds", round(time.monotonic() - started, 3))
            assert fresh["status"] == "queued" and fresh["job_id"] != job_id
            assert (await _claim(queue))["dispatch_id"] == fresh["job_id"]

    asyncio.run(run())


def test_short_output_lock_contention_returns_the_completed_result(receipt_system, monkeypatch):
    import threading
    system = receipt_system
    output_store = system.queue.state.pc_output_store
    held, waiting = threading.Event(), threading.Event()
    account_io = output_store._account_io
    pending = []
    monkeypatch.setattr(output_store, "_schedule_finish_receipts", lambda *args: pending.append(args))

    def observing_account_io(user_id, operation, *args, **kwargs):
        if held.is_set() and getattr(operation, "__name__", "") == "_begin":
            waiting.set()
        return account_io(user_id, operation, *args, **kwargs)

    def hold_lock():
        held.set()
        assert waiting.wait(5)
        time.sleep(0.2)

    monkeypatch.setattr(output_store, "_account_io", observing_account_io)

    async def scenario():
        token = (await system.chat.state.mcp_gateway_store.issue_token(
            user_id=OWNER, device_id=DEVICE, name="Primary"))["token"]
        arguments = {"command": COMMAND, "mode": "user", "retry_key": "lock-contention"}
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.invalid") as chat,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid") as queue,
        ):
            first = await _call(chat, token, "pc_shell_start", arguments, 1)
            claim = await _claim(queue)
            assert claim["dispatch_id"] == first["job_id"]
            await _settle(system, claim, EXPECTED_OUTPUT)
            final = await _call(chat, token, "pc_shell_read", {"job_id": first["job_id"]}, 2)
            assert (final["status"], final["output"]) == ("completed", EXPECTED_OUTPUT)
            assert pending
            holder = asyncio.create_task(asyncio.to_thread(account_io, OWNER, hold_lock))
            try:
                assert await asyncio.to_thread(held.wait, 5)
                retry = await _call(chat, token, "pc_shell", arguments, 3)
                assert (retry["status"], retry["job_id"], retry["output"]) == (
                    "completed", first["job_id"], EXPECTED_OUTPUT)
                assert await _claim(queue) is None
            finally:
                waiting.set()
                await holder

    asyncio.run(scenario())


async def _release_shell_console(client, claim, *, nonce=None):
    return await client.post(
        ORACLE_MESH_READ_RENEW_PATH,
        headers={mesh.ORACLE_MESH_CHANNEL_HEADER: CHANNEL_PROOF},
        json={"dispatch_id": claim["dispatch_id"], "nonce": nonce or claim["nonce"],
              "console_released": True},
    )


@pytest.mark.parametrize("mode", ["system", "user"])
def test_verified_detach_admits_three_short_shells_and_keeps_the_original_result(receipt_system, mode):
    system = receipt_system

    async def run():
        token = (await system.chat.state.mcp_gateway_store.issue_token(
            user_id=OWNER, device_id=DEVICE, name="Detached shell fixture",
        ))["token"]
        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.invalid") as chat,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid") as queue,
        ):
            accepted = await _call(chat, token, "pc_shell_start", {"command": COMMAND, "mode": mode}, 1)
            assert accepted["status"] == "queued"
            background = await _claim(queue)
            assert background["dispatch_id"] == accepted["job_id"]
            assert background["shell_detached"] is (mode == "user")
            assert background.get("system_shell_detached", False) is (mode == "system")

            jobs = []
            for index in range(3):
                reply = await _call(chat, token, "pc_shell", {
                    "command": "Write-Output short", "mode": mode, "wait_seconds": 1,
                }, index + 2)
                assert reply["status"] == "queued"
                jobs.append(reply["job_id"])
            assert len(set(jobs)) == 3
            assert await _claim(queue) is None

            wrong_nonce = ("0" if background["nonce"][0] != "0" else "1") + background["nonce"][1:]
            denied = await _release_shell_console(queue, background, nonce=wrong_nonce)
            assert denied.status_code == 409 and await _claim(queue) is None
            for _ in range(2):
                released = await _release_shell_console(queue, background)
                assert released.status_code == 200 and released.json()["console_released"] is True

            for index, job_id in enumerate(jobs):
                short = await _claim(queue)
                assert short["dispatch_id"] == job_id and short["shell_detached"] is (mode == "user")
                assert short.get("system_shell_detached", False) is (mode == "system")
                assert await _claim(queue) is None
                released_short = await _release_shell_console(queue, short)
                assert released_short.status_code == 200 and released_short.json()["console_released"] is True
                stamped = system.queue_db.execute(
                    "SELECT console_released_at FROM queue_background_dispatch WHERE dispatch_id=?",
                    (job_id,),
                ).fetchone()
                assert stamped is not None and stamped[0]
                output = "short fixture " + str(index)
                await _settle(system, short, output)
                answer = await _call(chat, token, "pc_shell_read", {"job_id": job_id}, 10 + index)
                assert (answer["status"], answer["output"], answer["exit_code"]) == ("completed", output, 0)
            during = await _call(chat, token, "pc_shell_read", {"job_id": accepted["job_id"]}, 20)
            assert (during["status"], during["output"]) == ("running", "")

            await _settle(system, background, EXPECTED_OUTPUT, exit_code=7)
            final = await _call(chat, token, "pc_shell_read", {"job_id": accepted["job_id"]}, 21)
            assert (final["status"], final["output"], final["exit_code"]) == ("failed", EXPECTED_OUTPUT, 7)
            assert final["termination"] == "exited"
            # The one read of the running job staged one page request, and nothing else is handed out.
            assert await _claim_pages_only(queue) <= 1

    asyncio.run(run())


def test_system_shell_claim_survives_queue_restart_and_an_expired_claim_cannot_release(receipt_system):
    system = receipt_system

    async def run():
        token = (await system.chat.state.mcp_gateway_store.issue_token(
            user_id=OWNER, device_id=DEVICE, name="System shell fixture",
        ))["token"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.invalid") as chat:
            accepted = await _call(chat, token, "pc_shell", {"command": COMMAND, "mode": "system"}, 1)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid") as queue:
                claim = await _claim(queue)
                assert claim["dispatch_id"] == accepted["job_id"]
                assert claim["owner_ref"] == OWNER and claim["device_id"] == DEVICE
                assert claim["system_shell_detached"] is True and claim["shell_detached"] is False
                assert (await _release_shell_console(queue, claim)).status_code == 200
            system.restart_queue()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid") as queue:
                current = await _release_shell_console(queue, claim)
                assert current.status_code == 200 and current.json()["console_released"] is True
                assert await _claim(queue) is None
                await _settle(system, claim, EXPECTED_OUTPUT, exit_code=19)
                done = await _call(chat, token, "pc_shell_read", {"job_id": accepted["job_id"]}, 2)
                assert (done["output"], done["exit_code"]) == (EXPECTED_OUTPUT, 19)

                queued = await _call(chat, token, "pc_shell", {"command": COMMAND, "mode": "system"}, 3)
                expired = await _claim(queue)
                assert expired["dispatch_id"] == queued["job_id"]
                system.queue_db.execute(
                    "UPDATE oracle_mesh_dispatch SET claimed_until=created_at WHERE dispatch_id=?",
                    (expired["dispatch_id"],),
                )
                ordinary = await queue.post(
                    ORACLE_MESH_READ_RENEW_PATH, headers={mesh.ORACLE_MESH_CHANNEL_HEADER: CHANNEL_PROOF},
                    json={key: expired[key] for key in ("dispatch_id", "nonce")},
                )
                assert ordinary.status_code == 409
                assert (await _release_shell_console(queue, expired)).status_code == 409
                row = system.queue_db.execute(
                    "SELECT console_released, console_released_at FROM queue_background_dispatch WHERE dispatch_id=?",
                    (expired["dispatch_id"],),
                ).fetchone()
                assert tuple(row) == (0, None)
                assert await _claim(queue) is None

    asyncio.run(run())


def _large_shell_command():
    if sys.platform == "win32":
        return "powershell", "#" + "x" * 70_000 + "\n[Console]::WriteLine('recovered')"
    return "bash", "#" + "x" * 70_000 + "\nprintf 'recovered\\n'\n"


def _execute_recovered_shell(tmp_path, shell, command):
    if shell == "powershell":
        path = tmp_path / "recovered.ps1"
        path.write_text(command, encoding="utf-8-sig")
        argv = [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-File", str(path)]
    else:
        path = tmp_path / "recovered.sh"
        path.write_text(command, encoding="utf-8")
        argv = ["bash", str(path)]
    result = subprocess.run(argv, capture_output=True, timeout=15, check=True)
    assert result.stdout.strip() == b"recovered" and not result.stderr


@pytest.mark.parametrize("mode", ["system", "user"])
def test_large_shell_input_survives_queue_restart_and_executes_once(receipt_system, tmp_path, mode):
    system = receipt_system
    shell, command = _large_shell_command()

    async def run():
        async with asyncio.timeout(40), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.example.invalid",
        ) as client:
            token = (await system.chat.state.mcp_gateway_store.issue_token(
                user_id=OWNER, device_id=DEVICE, name="Fixture",
            ))["token"]
            args = {"command": command, "shell": shell, "mode": mode, "retry_key": "restart"}
            reply = await _call(client, token, "pc_shell_start", args, 1)
            assert reply["status"] == "queued", reply
            job_id = reply["job_id"]
            before = system.queue.state.pc_shell_input_store.directory
            original, = before.glob("*.json")
            row = system.queue_db.execute(
                "SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job_id,),
            ).fetchone()
            marker = shell_input_ref(row[0])
            assert marker is not None and command not in row[0]

            previous = system.queue
            system.restart_queue()
            assert system.queue is not previous and original.is_file()
            assert (await _call(client, token, "pc_shell_start", args, 2))["job_id"] == job_id
            assert list(before.glob("*.json")) == [original]
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid",
            ) as executor:
                claim = await _claim(executor)
            assert claim["dispatch_id"] == job_id and claim["shell_detached"] is (mode == "user")
            assert claim.get("system_shell_detached", False) is (mode == "system")
            transport = claim["command_text"]
            launcher = (json.loads(transport)["command"] if mode == "user" else
                        base64.b64decode(transport.split("'", 2)[1]).decode("utf-8"))
            assert command not in launcher and "https://chat.example.invalid" in launcher
            wire = json.loads(launcher.splitlines()[1].split("'", 2)[1])
            assert (await client.post(SHELL_INPUT_PATH, json={**wire, "nonce": "9" * 32})).status_code == 404
            assert original.is_file()
            content = await client.post(SHELL_INPUT_PATH, json=wire)
            assert content.status_code == 200
            assert content.json() == {"shell": shell, "command": command, "cwd": None}
            assert not original.exists()
            assert (await client.post(SHELL_INPUT_PATH, json=wire)).status_code == 404
            await asyncio.to_thread(_execute_recovered_shell, tmp_path, shell, content.json()["command"])
            await _settle(system, claim, "recovered")

    asyncio.run(run())


@pytest.mark.parametrize("close", ["cancel", "finish", "lease_expired"])
def test_unread_large_shell_input_is_removed_when_the_job_closes(receipt_system, close):
    system = receipt_system

    async def run():
        async with asyncio.timeout(10), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.example.invalid",
        ) as client:
            token = (await system.chat.state.mcp_gateway_store.issue_token(
                user_id=OWNER, device_id=DEVICE, name="Fixture",
            ))["token"]
            shell, command = _large_shell_command()
            reply = await _call(client, token, "pc_shell_start", {"command": command, "shell": shell}, 1)
            assert reply["status"] == "queued", reply
            root = system.queue.state.pc_shell_input_store.directory
            original, = root.glob("*.json")
            if close == "cancel":
                row = system.queue_db.execute(
                    "SELECT run_id FROM oracle_mesh_dispatch WHERE dispatch_id=?", (reply["job_id"],),
                ).fetchone()
                assert await system.queue.state.history_store.cancel_oracle_mesh_dispatches_for_run(
                    user_id=OWNER, run_id=row[0],
                ) == 1
            else:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid",
                ) as executor:
                    claim = await _claim(executor)
                    if close == "lease_expired":
                        system.queue_db.execute(
                            "UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?",
                            ("2020-01-01T00:00:00.000Z", claim["dispatch_id"]),
                        )
                        assert await _claim(executor) is None
                if close == "finish":
                    await _settle(system, claim, "spawn refused", exit_code=1)
            assert not original.exists()

    asyncio.run(run())


async def _next_session_claim(client):
    while True:
        claim = await _claim(client)
        if claim is not None:
            return claim
        await asyncio.sleep(0.01)


def _session_output(op, session_job, text):
    size = len(text.encode("utf-8"))
    return json.dumps({"v": 1, "ok": True, "op": op, "session": session_job[4:],
                       "alive": True, "offset": 0, "next_offset": size, "end_offset": size}) + "\n" + text


def test_lost_session_input_reply_is_recovered_with_one_queue_delivery(receipt_system, monkeypatch):
    system = receipt_system

    async def scenario():
        store = system.chat.state.mcp_gateway_store
        token = (await store.issue_token(user_id=OWNER, device_id=DEVICE, name="Session fixture"))["token"]
        second_token = (await store.issue_token(user_id=OWNER, device_id=DEVICE, name="Other session token"))["token"]
        async with (
            asyncio.timeout(20),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.invalid") as chat,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid") as queue,
            asyncio.TaskGroup() as tasks,
        ):
            opening = tasks.create_task(_call(chat, token, "pc_shell_start",
                                              {"interactive": True, "mode": "user"}, 1))
            start = await _next_session_claim(queue)
            job_id = start["dispatch_id"]
            await _settle(system, start, _session_output("start", job_id, "Ready"))
            assert (await opening)["job_id"] == job_id

            lookup = {"job_id": job_id, "retry_key": "send-once"}
            missing = await _call(chat, token, "pc_shell_input", lookup, 2)
            assert missing["code"] == "pc_session_input_not_found" and await _claim(queue) is None

            delivered = asyncio.Event()
            original_audit = store.audit

            async def lose_reply(**fields):
                if fields.get("job_receipt_id") and not delivered.is_set():
                    delivered.set()
                    await asyncio.Future()
                return await original_audit(**fields)

            monkeypatch.setattr(store, "audit", lose_reply)
            value = "한글 😀"
            pending = tasks.create_task(_call(chat, token, "pc_shell_input", {**lookup, "text": value}, 3))
            claim = await _next_session_claim(queue)
            operation = json.loads(base64.b64decode(json.loads(claim["command_text"])["command"]))
            assert operation["op"] == "input" and operation["session"] == job_id[4:]
            assert claim["session_input_text"] == value
            assert await _claim(queue) is None
            await _settle(system, claim, _session_output("input", job_id, "received " + value), action="pc_session")
            await delivered.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            monkeypatch.setattr(store, "audit", original_audit)

            system.restart_queue()
            retry, replay = await asyncio.gather(
                _call(chat, token, "pc_shell_input", lookup, 4),
                _call(chat, token, "pc_shell_input", {**lookup, "text": value}, 5),
            )
            for result in (retry, replay):
                assert result["status"] == "completed" and result["output"] == "received " + value
                assert result["job_id"] == job_id and result["run_id"] == claim["run_id"]
                assert result["committed_bytes"] == len(result["output"].encode())
            conflict = await _call(chat, token, "pc_shell_input", {**lookup, "text": "changed"}, 6)
            assert conflict["code"] == "pc_session_input_retry_conflict"
            denied = await _call(chat, second_token, "pc_shell_input", lookup, 7)
            assert denied["status"] == "denied" and "output" not in denied
            assert system.queue_db.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0] == 2
            assert system.chat_db.execute("SELECT COUNT(*) FROM messages WHERE role='user'").fetchone()[0] == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("delay_receipts", [False, True])
def test_large_command_original_is_exported_once_without_loading_its_r2_body(receipt_system, tmp_path, monkeypatch, delay_receipts):
    from app.oracle_mesh_engine_output import _engine_pc_result_body
    from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
    from padiem_ai_core.pc_output_cursor import iter_verified_output
    from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS

    system = receipt_system

    async def scenario():
        total = 8_000_001
        first = b"x" * (PC_OUTPUT_PART_BYTES - 1)
        middle = "한글😀".encode()
        block = b"y" * PC_OUTPUT_PART_BYTES
        rest = total - len(first) - len(middle)
        original = tmp_path / "command.part"
        with original.open("wb") as stream:
            stream.write(first)
            stream.write(middle)
            for _ in range(rest // len(block)):
                stream.write(block)
            stream.write(block[:rest % len(block)])
        with original.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()

        history = system.chat.state.history_store
        bucket = system.history.full_context_bucket
        queue_store = system.queue.state.history_store
        pending_receipts = []
        output_store = system.queue.state.pc_output_store
        schedule_receipts = output_store._schedule_finish_receipts
        if delay_receipts:
            monkeypatch.setattr(output_store, "_schedule_finish_receipts", lambda *args: pending_receipts.append(args))
        store = system.chat.state.mcp_gateway_store
        token = (await store.issue_token(user_id=OWNER, device_id=DEVICE, name="Large output fixture"))["token"]
        async with (
            asyncio.timeout(45),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.chat), base_url="https://chat.invalid") as chat,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=system.queue), base_url="https://queue.invalid") as queue,
        ):
            job = await _call(chat, token, "pc_shell_start", {"command": "Write-Output fixture"}, 1)
            claim = await _claim(queue)
            assert job["job_id"] == claim["dispatch_id"]
            did, run_id = claim["dispatch_id"], claim["run_id"]
            accepted = await queue_store.consume_oracle_mesh_dispatch(dispatch_id=did, nonce=claim["nonce"])
            assert accepted["claim"] == "first"
            assert await queue_store.record_oracle_mesh_first_result(
                dispatch_id=did, content_sha256=digest, content_bytes=total, termination="exited", exit_code=0,
            )
            run = await history.get_claw_run(OWNER, run_id)
            cid = run["conversation_id"]
            message_id = result_message_id(
                conversation_id=cid, command_id=claim["command_id"], revision_ref=claim["revision_ref"])
            bucket.put_stream(system.history._context_key(cid, message_id), original)
            assert await queue_store.finish_oracle_mesh_dispatch(dispatch_id=did, outcome="done")
            dispatch = await history.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=did)
            payload = {"subject_id": "fixture-subject", "run_id": run_id}

            def full_read_is_unexpected(*_args):
                raise AssertionError("Original must be consumed in bounded parts")

            monkeypatch.setattr(bucket, "get", full_read_is_unexpected)
            result, error = await _engine_pc_result_body(
                history, uid=OWNER, payload=payload, dispatch=dispatch, run=run, device_id=DEVICE,
                mode="result", limits=ADMIN_LIMITS,
            )
            assert error is None and result["content_bytes"] == total
            ref = result["output_ref"]
            assert ref["truncated"] is True and result["content_sha256"] == digest

            async def fetch(page):
                return await history.read_pc_output(user_id=OWNER, device_id=DEVICE, **payload, **page)

            restored = hashlib.sha256()
            size = 0
            async for text in iter_verified_output(ref, fetch=fetch, sha256=digest):
                part = text.encode()
                size += len(part)
                restored.update(part)
            assert size == total and restored.hexdigest() == digest
            monkeypatch.setattr(bucket, "iter_object_parts", full_read_is_unexpected)
            replay, error = await _engine_pc_result_body(
                history, uid=OWNER, payload=payload, dispatch=dispatch, run=run, device_id=DEVICE,
                mode="job_output", limits=ADMIN_LIMITS,
            )
            assert error is None and replay["output_ref"] == ref
            if delay_receipts:
                assert pending_receipts
                for args in pending_receipts:
                    schedule_receipts(*args)
                await asyncio.gather(*tuple(output_store._receipt_tasks))

    asyncio.run(scenario())
