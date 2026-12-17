"""#4139 — sovereign Oracle Mesh dispatch: full leg wiring and its refusals.

No live Broker, Identity or MeshCentral: the deployment ownership map, the
Identity consent and the official-client read port are all injected, so these
tests exercise the real route wiring, the real dispatch state machine and the
real executor loop rather than a stand-in.
"""
from __future__ import annotations

from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_execution as mesh_execution

import asyncio
import hashlib
import hmac
import inspect
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from _support.app_factory_modules import factory_area_source
from _support.mesh_dispatch import fixture as mesh_store
from _support.pc_owner_crosscheck import attach_owner_identity, verified_4139_owner  # noqa: F401
from app import oracle_mesh_read_return_routes as routes
from app.history import HistoryError, HistoryForbidden
from app.claw_local_task_result_projection import result_message_id
from padiem_control_plane.auth_sessions import AuthSessionSnapshot, AuthSessionState
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

NOW = datetime(2026, 10, 17, 6, 0, tzinfo=timezone.utc)
TEXT = (
    "PADIEM MESHCENTRAL SINGLE-PC TXT TEST\nDATE=2026-10-16\nHOST=COM1\n"
    "TEST_CASE=mesh-agent-read-and-return\nEND_OF_FILE\n"
)
TEXT_BYTES = TEXT.encode("utf-8")
SHA = hashlib.sha256(TEXT_BYTES).hexdigest()
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
FILE_PATH = "C:\\Users\\limone\\AppData\\Local\\Padiem\\MeshCentralTrial\\meshcentral-padiem-trial.txt"
SECRET = "deployment-channel-secret-value-261017"
CONVERSATION = "chat_" + "a" * 32

OWNER = "product-user-1"
ACCOUNT = "account-oracle-1"
WORKSPACE = "connector-ws-1"
TENANT_WS = "tenant-ws-1"
DEVICE = "device-oracle-1"
RUN = "run-oracle-1"


def _mapping(account: str = ACCOUNT, device: str = DEVICE, node: str = NODE) -> list[dict]:
    return [{
        "account_ref": account, "device_id": device, "node_ref": node,
        "root_ref": "meshcentral_private_trial",
        "path_relative": "meshcentral-padiem-trial.txt",
        "file_path": FILE_PATH,
    }]


class Request:
    def __init__(self, data, state, *, secret: str | None = None):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {"content-type": "application/json", "content-length": str(len(raw))}
        if secret is not None:
            self.headers[routes.ORACLE_MESH_CHANNEL_HEADER] = secret
        self._data = raw

    async def body(self):
        return self._data


def call(handler, request):
    response = asyncio.run(handler(request))
    return response.status_code, json.loads(response.body), response.headers


async def _verified(request):
    del request
    return SimpleNamespace(session_id="session.canonical.owner.1"), None


async def _workspace(request, uid):
    del request, uid
    return TENANT_WS


def setup_auth(monkeypatch, user: str = OWNER):
    monkeypatch.setattr(routes, "current_user_id", lambda request: user)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: user)
    monkeypatch.setattr(mesh_execution, "_verified_owner_request", _verified)
    monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", _verified)
    monkeypatch.setattr(routes, "_resolve_memory_workspace", _workspace)
    monkeypatch.setattr(mesh_dispatch, "_resolve_memory_workspace", _workspace)


def consent(device: str = DEVICE, account: str = ACCOUNT) -> dict:
    return {
        "consent_id": "consent-1", "device_id": device,
        "owner_subject_id": "subject.canonical.owner.1",
        "account_ref": account, "workspace_ref": WORKSPACE,
        "granted_at": (NOW - timedelta(days=1)).isoformat(),
        "withdrawn_at": None,
    }


class Identity:
    def __init__(self, granted: dict | None):
        self._granted = granted
    async def resolve_connector_enrollment_consent_for_device(self, *, session_id, device_id):
        del session_id
        if self._granted is None:
            from app.control_plane_identity import IdentityBridgeError
            raise IdentityBridgeError(
                403, "enrollment_consent_required", "no consent established")
        if self._granted.get("device_id") != device_id:
            raise RuntimeError("consent names another device")
        return dict(self._granted)
    async def resolve_connector_owner_scope(self, *, session_id):
        del session_id
        account = (self._granted or {}).get("account_ref", ACCOUNT)
        return {"account_ref": account, "workspace_ref": WORKSPACE}


class History:
    """The dispatch state machine under test, backed by real guard semantics."""

    def __init__(self, *, broker_correlation: dict | None = None, append_fails: int = 0,
                 record_fails: int = 0):
        self.rows: dict[str, dict] = {}
        self.appended: list[dict] = []
        self.consume_calls: list[str] = []
        self.originals: dict[str, bytes] = {}
        self._append_fails = append_fails
        self._record_fails = record_fails
        self._correlation = broker_correlation
        self._seq = 0

    async def get_claw_run(self, user_id, run_id):
        if user_id != OWNER or run_id != RUN:
            return None
        return {"run_id": RUN, "conversation_id": CONVERSATION,
                "workspace_id": TENANT_WS, "status": "waiting"}

    async def get_local_task_correlation(self, user_id, run_id):
        del user_id, run_id
        return dict(self._correlation) if self._correlation else None

    async def create_oracle_mesh_dispatch(self, **fields):
        self._seq += 1
        dispatch_id = f"dsp-{self._seq}"
        row = {**fields, "dispatch_id": dispatch_id, "state": "pending",
               # Mirror the production store's default kind: the browser read
               # intent stages the kind=read download lane.
               "kind": fields.get("kind") or "read",
               # Mirror the production column (`COALESCE(user_mode,0) AS user_mode`):
               # every real SELECT of this row answers the mode, so the poll can
               # never read a missing key as the SYSTEM lane.
               "user_mode": 1 if fields.get("user_mode") is True else 0,
               "nonce_sha256": None, "result_sha256": None, "result_bytes": None,
               "created_at": NOW.isoformat()}
        self.rows[dispatch_id] = row
        return dict(row)

    async def oldest_pending_oracle_mesh_dispatch(self):
        for row in self.rows.values():
            if row["state"] == "pending" and row["nonce_sha256"] is None:
                return dict(row)
        return None

    async def claim_oracle_mesh_dispatch(self, *, dispatch_id, nonce_sha256):
        row = self.rows.get(dispatch_id)
        if row is None or row["state"] != "pending" or row["nonce_sha256"] is not None:
            return False
        row["nonce_sha256"] = nonce_sha256
        return True

    async def consume_oracle_mesh_dispatch(self, *, dispatch_id, nonce, node_ref=None):
        self.consume_calls.append(dispatch_id)
        row = self.rows.get(dispatch_id)
        if row is None or not row.get("nonce_sha256"):
            return None
        if node_ref is not None and row.get("node_ref") != node_ref:
            return None
        if hashlib.sha256(nonce.encode("utf-8")).hexdigest() != row["nonce_sha256"]:
            return None
        if row["state"] == "store_failed":
            row["state"] = "received"
            return {**dict(row), "claim": "retry"}
        if row["state"] != "pending":
            return None
        row["state"] = "received"
        return {**dict(row), "claim": "first"}

    async def mark_oracle_mesh_store_failed(self, *, dispatch_id):
        row = self.rows.get(dispatch_id)
        if row is None or row["state"] != "received":
            return False
        row["state"] = "store_failed"
        return True

    async def record_oracle_mesh_first_result(self, *, dispatch_id, content_sha256, content_bytes):
        if self._record_fails > 0:
            self._record_fails -= 1
            raise RuntimeError("result pin store temporarily unavailable")
        # Mirror the production pin guard: an empty digest is rejected.
        for name, value in (("dispatch_id", dispatch_id),
                            ("content_sha256", content_sha256)):
            if not isinstance(value, str) or not value:
                raise HistoryError(f"{name} is required")
        if isinstance(content_bytes, bool) or not isinstance(content_bytes, int):
            raise HistoryError("content_bytes must be an integer")
        row = self.rows.get(dispatch_id)
        if row is None:
            return False
        pinned = row.get("result_sha256")
        if pinned is None:
            row["result_sha256"] = content_sha256
            row["result_bytes"] = content_bytes
            return True
        return pinned == content_sha256 and row["result_bytes"] == content_bytes

    async def finish_oracle_mesh_dispatch(self, *, dispatch_id, outcome):
        row = self.rows.get(dispatch_id)
        if row is None or row["state"] != "received":
            return False
        row["state"] = outcome
        return True

    async def append_local_task_result(self, **fields):
        if self._append_fails > 0:
            self._append_fails -= 1
            raise RuntimeError("conversation store temporarily unavailable")
        self.appended.append(dict(fields))
        return True

    async def store_oracle_mesh_original(self, *, user_id, dispatch_id,
                                         conversation_id, message_id,
                                         raw, expected_sha256, expected_bytes):
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            raise HistoryForbidden("mesh dispatch is not owned by current user")
        if (row.get("result_sha256") != expected_sha256
                or row.get("result_bytes") != expected_bytes):
            raise HistoryError("mesh original does not match the pinned result")
        data = raw.encode("utf-8")
        if (len(data) != expected_bytes
                or hashlib.sha256(data).hexdigest() != expected_sha256):
            raise HistoryError("mesh original bytes do not match the pinned result")
        self.originals[dispatch_id] = data
        return "claw-model-context/v1/%s/%s.utf8" % (conversation_id, message_id)

    async def read_oracle_mesh_original(self, *, user_id, dispatch_id,
                                        conversation_id, message_id):
        del conversation_id, message_id
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            return None
        data = self.originals.get(dispatch_id)
        if data is None:
            if row.get("result_sha256"):
                raise HistoryError("mesh original missing from store")
            return None
        return data, row["result_sha256"]

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            return None
        return dict(row)

    async def oracle_mesh_dispatch_cancellation(self, *, dispatch_id, active_only=False):
        if active_only:
            row = self.rows.get(dispatch_id)
            if not (row and row["state"] == "pending" and
                    datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00")) > datetime.now(timezone.utc)):
                return None
        if getattr(self, "cancellation_raises", False):
            raise HistoryError("the store will not answer")
        return dispatch_id in getattr(self, "cancelled_flags", set())

    async def oracle_mesh_node_live_claims(self, *, node_ref, except_dispatch_id=""):
        if getattr(self, "live_claims_raises", False):
            raise HistoryError("the store will not answer")
        return getattr(self, "live_claims", 0)

    async def oracle_mesh_lane_status(self, *, node_limit=8):
        if getattr(self, "lane_status_raises", False):
            raise HistoryError("the store will not answer")
        return getattr(self, "lane_status", {
            "unclaimed": {"count": 0, "oldest_seconds": None},
            "claimed": {"count": 0, "oldest_seconds": None},
            "nodes": [],
        })


def _active_links(*devices):
    async def rows_for(*, user_id):
        if user_id != OWNER:
            return []
        return [{"link_id": "link-" + device, "mesh_node_id": device} for device in devices]

    return SimpleNamespace(
        list_helper_update_preferences=rows_for, links_for_owner=rows_for,
    )


def state(*, mesh=None, history=None, identity=None, secret=SECRET,
            presence=None, watch_secret=None, links=None):
    authority = identity or Identity(consent())
    result = SimpleNamespace(
        mesh_device_presence_store=presence,
        oracle_mesh_return_source=routes.build_oracle_mesh_return_source(
            mesh if mesh is not None else _mapping(), secret,
            routes.EXECUTION_MODE_MESH, watch_secret,
        ),
        control_plane_identity_authority=authority,
        history_store=history or History(),
        pc_device_pairing_store=(
            links if links is not None else _active_links(DEVICE, NODE)
        ),
    )
    return attach_owner_identity(
        result, owner=OWNER, subject="subject.canonical.owner.1",
        tenant=TENANT_WS, session_id="session.canonical.owner.1",
        authority=authority,
    )


def intent_body(**overrides):
    payload = {
        "device_id": DEVICE, "run_id": RUN,
        "root_ref": "meshcentral_private_trial",
        "path_relative": "meshcentral-padiem-trial.txt",
        "confirmed": True,
    }
    payload.update(overrides)
    return payload


def result_body(dispatch_id, nonce, **overrides):
    payload = {
        "dispatch_id": dispatch_id, "nonce": nonce,
        "termination": "exited", "exit_code": 0,
        "content_utf8": TEXT, "content_sha256": SHA,
        "content_bytes": len(TEXT_BYTES),
    }
    payload.update(overrides)
    return payload


def create_dispatch(history):
    status, result, _ = call(
        routes.oracle_mesh_read_request,
        Request(intent_body(), state(history=history)),
    )
    assert status == 200, result
    return result["dispatch"]["dispatch_id"]


def _executor_history(tmp_path, monkeypatch, *, append_fails=0):
    """Use the migrated receipt store for executor reads, not the legacy pin fake."""
    store, _ = mesh_store(tmp_path)
    asyncio.run(store.record_claw_run(
        user_id=OWNER, run_id=RUN, channel="web", action="txt_read",
        title="Read", status="waiting", conversation_id=CONVERSATION, workspace_id=TENANT_WS,
    ))
    conversation = History(append_fails=append_fails)
    monkeypatch.setattr(store, "get_local_task_correlation", conversation.get_local_task_correlation)
    monkeypatch.setattr(store, "append_local_task_result", conversation.append_local_task_result)
    return store, conversation


def _assert_text_receipt(store, dispatch_id, ack, appended):
    row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id))
    assert row is not None and row["state"] == "done"
    assert row["content_is_image"] is False
    original = asyncio.run(store.read_oracle_mesh_original(
        user_id=OWNER, dispatch_id=dispatch_id, conversation_id=CONVERSATION,
        message_id=appended["message_id"], attempt_ref=ack["receiptId"],
    ))
    assert original == (TEXT_BYTES, SHA)


# ---------------------------------------------------------------- wiring
def test_request_poll_real_read_result_reaches_the_same_conversation(monkeypatch, tmp_path):
    """One request, one claim, one real read port, one append in the origin."""
    setup_auth(monkeypatch)
    from kagent.local_agent_oracle_mesh_executor import (
        OracleMeshDispatch, OracleMeshExecutor, OracleMeshExecutionOutcome,
    )

    history, conversation = _executor_history(tmp_path, monkeypatch)
    dispatch_id = create_dispatch(history)
    pending = asyncio.run(history.oldest_pending_oracle_mesh_dispatch())
    assert pending is not None and pending["dispatch_id"] == dispatch_id
    assert pending["evidence_ref"] is None
    assert pending["binding_ref"] is None

    # 1. executor polls the server over the authenticated channel
    seen_paths: list[str] = []

    def transport(path, payload):
        seen_paths.append(path)
        status, _, _ = call(
            routes.oracle_mesh_read_poll,
            Request({}, state(history=history), secret=SECRET),
        )
        assert status == 200
        return status, dict(_["dispatch_payload"])

    # Capture the exact dispatch the server hands out.
    poll_status, poll_result, _ = call(
        routes.oracle_mesh_read_poll,
        Request({}, state(history=history), secret=SECRET),
    )
    assert poll_status == 200 and poll_result["dispatch"] is not None
    granted = poll_result["dispatch"]
    nonce = granted["nonce"]
    assert granted["file_path"] == FILE_PATH and granted["node_ref"] == NODE

    # 2. the executor performs the REAL official-client read through the port
    read_calls: list[dict] = []

    class ReadPort:
        def read_bytes(self, *, node_ref, file_path, **kwargs):
            read_calls.append({"node_ref": node_ref, "file_path": file_path, **kwargs})
            return TEXT_BYTES

    executor = OracleMeshExecutor(
        chat_origin="https://chat.padiem.net", channel_secret=SECRET,
        read_port=ReadPort(), transport=transport,
    )
    dispatched = OracleMeshDispatch(
        dispatch_id=granted["dispatch_id"], nonce=nonce,
        node_ref=granted["node_ref"], file_path=granted["file_path"],
        command_id=granted["command_id"], run_id=granted["run_id"],
    )
    outcome = executor.execute(dispatched)
    assert outcome.exit_code == 0 and outcome.body == TEXT_BYTES
    assert outcome.content_is_image is False
    assert read_calls == [{"node_ref": NODE, "file_path": FILE_PATH}]

    # 3. the executor submits; the server verifies and appends once
    submitted = []
    def submit_transport(path, payload):
        submitted.append((path, payload))
        return call(routes.oracle_mesh_read_result,
                    Request(payload, state(history=history), secret=SECRET))[0:2]

    executor._transport = submit_transport
    ack = executor.submit(dispatched, outcome)
    assert submitted[0][1]["content_is_image"] is False
    assert ack["ok"] is True and ack["status"] == "completed"
    assert ack["receiptId"] and ack["appended"] is True
    assert ack["claim"] == "first" and ack["brokerAcknowledged"] is False
    assert submitted[0][0] == "/api/claw/connector/mesh-reads/result"
    assert len(conversation.appended) == 1
    appended = conversation.appended[0]
    assert appended["content"] == (
        "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n" + TEXT + "\n--- 출력 끝 ---"
    )
    assert appended["message_id"] == result_message_id(
        conversation_id=CONVERSATION,
        command_id=granted["command_id"], revision_ref=granted["revision_ref"],
    )
    _assert_text_receipt(history, dispatch_id, ack, appended)
    del seen_paths


def test_a_failed_read_keeps_its_marker_body_and_closes_failed(monkeypatch, caplog):
    """#5015: an oversize/read failure is stored, never collapsed to empty."""
    import sys
    monkeypatch.setattr(sys.modules[__name__], "RUN", "chat_pcq_" + "a" * 32)
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]

    import logging
    caplog.set_level(logging.INFO, logger=routes.__name__)
    marker = routes.PC_FILES_ERROR_PREFIX + "too_large"
    marker_bytes = marker.encode("utf-8")
    marker_sha = hashlib.sha256(marker_bytes).hexdigest()
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(
            result_body(
                dispatch_id, nonce, termination="exited", exit_code=1,
                content_utf8=marker, content_sha256=marker_sha,
                content_bytes=len(marker_bytes),
            ),
            state(history=history), secret=SECRET,
        ),
    )
    assert status == 200, result
    assert result["status"] == "failed"
    assert history.rows[dispatch_id]["state"] == "failed"
    # The marker, not the file, is the verified body the Engine will read.
    assert history.originals[dispatch_id] == marker_bytes
    for stage in ("received", "stored", "queue_finished"):
        assert "pc_result stage=" + stage + " run_hash=" + hashlib.sha256(RUN.encode()).hexdigest()[:16] + " dispatch_id=" in caplog.text
    assert RUN not in caplog.text
    assert history.appended[0]["status"] == "failed"
    assert marker not in history.appended[0]["content"]


def test_poll_then_result_twice_refuses_the_second_consume(monkeypatch):
    """A duplicate submission loses the atomic gate; it does not re-append."""
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]

    first_status, first, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert first_status == 200 and first["claim"] == "first"
    second_status, second, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert second_status == 409
    assert second["error"]["code"] == "oracle_mesh_dispatch_rejected"
    assert len(history.appended) == 1


def test_store_failure_allows_resending_the_same_result(monkeypatch):
    """Transient store failure parks the result; retry appends, no re-read."""
    setup_auth(monkeypatch)
    history = History(append_fails=1)
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]

    failed_status, failed, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert failed_status == 503
    assert failed["error"]["code"] == "oracle_mesh_append_unavailable"
    assert history.rows[dispatch_id]["state"] == "store_failed"
    assert history.appended == []

    retry_status, retry, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert retry_status == 200 and retry["claim"] == "retry"
    assert retry["status"] == "completed"
    assert len(history.appended) == 1
    assert history.appended[0]["content"] == (
        "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n" + TEXT + "\n--- 출력 끝 ---"
    )
    assert history.rows[dispatch_id]["state"] == "done"


# ---------------------------------------------------------------- refusals
def test_cross_account_and_foreign_node_are_refused(monkeypatch):
    setup_auth(monkeypatch)
    # Another PADIEM account's request cannot use this account's mesh row.
    st = state(identity=Identity(consent(account="account-intruder-9")))
    status, result, _ = call(routes.oracle_mesh_read_request,
                             Request(intent_body(), st))
    assert status == 403
    assert result["error"]["code"] == "oracle_mesh_ownership_unverified"

    # A device the operator never verified for this file is refused too.
    history = History()
    st = state(mesh=_mapping(device="device-not-verified"), history=history)
    status, result, _ = call(routes.oracle_mesh_read_request,
                             Request(intent_body(), st))
    assert status == 403
    assert result["error"]["code"] == "oracle_mesh_ownership_unverified"
    assert history.rows == {}


def test_executor_authentication_is_required_on_both_legs(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    for secret in (None, "wrong-secret-value-0000"):
        status, result, _ = call(
            routes.oracle_mesh_read_poll,
            Request({}, state(history=history), secret=secret),
        )
        assert status == 403
        assert result["error"]["code"] == "oracle_mesh_channel_rejected"
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, "nope"), state(history=history), secret="wrong-secret-value-0000"),
    )
    assert status == 403
    assert result["error"]["code"] == "oracle_mesh_channel_rejected"


def test_tampered_body_and_hash_is_refused_and_terminal(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce, content_utf8="forged\n"),
                state(history=history), secret=SECRET),
    )
    assert status == 200 and result["status"] == "failed"
    assert history.appended[0]["content"].startswith("로컬 러너 작업 결과를 검증하지 못했습니다")
    assert history.rows[dispatch_id]["state"] == "failed"


def test_failed_execution_is_delivered_truthfully(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce, termination="exited", exit_code=1,
                            content_utf8="", content_sha256="", content_bytes=0),
                state(history=history), secret=SECRET),
    )
    assert status == 200 and result["status"] == "failed"
    assert "종료 코드: 1" in history.appended[0]["content"]


def test_foreign_nonce_is_refused(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    call(routes.oracle_mesh_read_poll, Request({}, state(history=history), secret=SECRET))
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, "not-the-granted-nonce"),
                state(history=history), secret=SECRET),
    )
    assert status == 409
    assert result["error"]["code"] == "oracle_mesh_dispatch_rejected"


def test_history_requires_the_owner_run_and_refuses_foreign_ownership(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    st = state(history=history)
    status, result, _ = call(
        routes.oracle_mesh_read_request,
        Request(intent_body(run_id="run-not-mine"), st),
    )
    assert status == 404
    assert result["error"]["code"] == "oracle_mesh_run_unavailable"

def test_resend_with_different_bytes_is_refused(monkeypatch):
    """The pinned first result wins: a differing resend is never appended."""
    setup_auth(monkeypatch)
    history = History(append_fails=1)
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]

    first_status, _, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert first_status == 503  # transient store failure parked the result
    other = TEXT + "second body\n"
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce, content_utf8=other,
                            content_sha256=hashlib.sha256(other.encode()).hexdigest(),
                            content_bytes=len(other.encode())),
                state(history=history), secret=SECRET),
    )
    assert status == 409
    assert result["error"]["code"] == "oracle_mesh_result_fingerprint_mismatch"
    assert history.appended == []

    # The identical result still goes through, unchanged.
    ok_status, ok, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert ok_status == 200 and ok["claim"] == "retry"
    assert history.appended[0]["content"] == (
        "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n" + TEXT + "\n--- 출력 끝 ---"
    )


def test_executor_holds_the_result_across_a_store_failure(monkeypatch, tmp_path):
    """503 parks the result: the executor resends the same bytes, no re-read."""
    setup_auth(monkeypatch)
    from kagent.local_agent_oracle_mesh_executor import (
        OracleMeshDispatch, OracleMeshExecutor,
    )

    history, conversation = _executor_history(tmp_path, monkeypatch, append_fails=1)
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    granted = poll["dispatch"]
    reads = []

    class ReadPort:
        def read_bytes(self, *, node_ref, file_path, **kwargs):
            assert "timeout_seconds" not in kwargs
            reads.append(file_path)
            return TEXT_BYTES

    executor = OracleMeshExecutor(
        chat_origin="https://chat.padiem.net", channel_secret=SECRET,
        read_port=ReadPort(),
        transport=lambda path, payload: call(
            routes.oracle_mesh_read_result,
            Request(payload, state(history=history), secret=SECRET))[0:2],
    )
    dispatched = OracleMeshDispatch(
        dispatch_id=granted["dispatch_id"], nonce=granted["nonce"],
        node_ref=granted["node_ref"], file_path=granted["file_path"],
        command_id=granted["command_id"], run_id=granted["run_id"],
    )
    outcome = executor.execute(dispatched)
    parked = executor.submit(dispatched, outcome)
    assert parked["ok"] is False and parked["status"] == 503
    assert parked["code"] == "oracle_mesh_append_unavailable"
    assert parked["retryable"] is True and parked["resend_pending"] is True
    row = asyncio.run(history.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id))
    assert row is not None and row["state"] == "store_failed"
    assert row["content_is_image"] is False
    assert conversation.appended == []
    assert executor.resend_pending is True
    assert reads == [FILE_PATH]  # exactly one PC read so far

    delivered = executor.run_once()  # retries the held result, no new read
    assert delivered["ok"] is True and delivered["status"] == "completed"
    assert delivered["receiptId"] and delivered["appended"] is True
    assert reads == [FILE_PATH]  # still one: the file was never read again
    assert executor.resend_pending is False
    assert len(conversation.appended) == 1
    assert conversation.appended[0]["content"] == (
        "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n" + TEXT + "\n--- 출력 끝 ---"
    )
    _assert_text_receipt(history, dispatch_id, delivered, conversation.appended[0])


def test_mesh_lane_proceeds_without_a_native_consent_and_refuses_withdrawal(monkeypatch):
    """Consent existence is not a native precondition; withdrawal still is."""
    setup_auth(monkeypatch)
    # No consent record at all: the authenticated scope is the authority.
    history = History()
    st = state(history=history, identity=Identity(None))
    status, result, _ = call(
        routes.oracle_mesh_read_request, Request(intent_body(), st))
    assert status == 200, result
    assert history.rows[result["dispatch"]["dispatch_id"]]["state"] == "pending"

    # A withdrawn consent is a hard refusal, never a silent proceed.
    withdrawn = consent()
    withdrawn["withdrawn_at"] = NOW.isoformat()
    st = state(history=History(), identity=Identity(withdrawn))
    status, result, _ = call(
        routes.oracle_mesh_read_request, Request(intent_body(), st))
    assert status == 403
    assert result["error"]["code"] == "oracle_mesh_consent_required"


def test_row_without_account_pin_is_rejected_at_composition(monkeypatch):
    """An omitted account is never allow-all: the source stays unconfigured."""
    setup_auth(monkeypatch)
    unpinned = [{
        "node_ref": NODE, "root_ref": "meshcentral_private_trial",
        "path_relative": "meshcentral-padiem-trial.txt", "file_path": FILE_PATH,
    }]
    assert routes.build_oracle_mesh_return_source(unpinned, SECRET) is None
    source = routes.build_oracle_mesh_return_source(
        _mapping(account=ACCOUNT, device=None, node=NODE), SECRET,
        routes.EXECUTION_MODE_MESH,
    )
    assert source is not None and source.configured is True


def test_pinned_account_with_unpinned_device_uses_the_mesh_node(monkeypatch):
    """Exact account pin + no device pin: the Mesh node is the device."""
    setup_auth(monkeypatch)
    rows = _mapping(account=ACCOUNT, device=None, node=NODE)
    rows[0].pop("device_id", None)
    history = History()
    st = state(mesh=rows, history=history, identity=Identity(None))
    target, denial = asyncio.run(routes.resolve_oracle_mesh_execution(
        Request(intent_body(), st), path_relative="meshcentral-padiem-trial.txt"))
    assert denial is None and target is not None
    assert target["device_id"] == NODE
    status, result, _ = call(
        routes.oracle_mesh_read_request,
        Request(intent_body(device_id=NODE), st))
    assert status == 200, result
    row = history.rows[result["dispatch"]["dispatch_id"]]
    assert row["device_id"] == NODE and row["node_ref"] == NODE
    assert row["evidence_ref"] is None and row["binding_ref"] is None


def test_foreign_pinned_account_is_a_hard_ownership_refusal(monkeypatch):
    """The file is mapped, but only to another account: refuse, never fall back."""
    setup_auth(monkeypatch)
    st = state(mesh=_mapping(account="account-other-9", device=DEVICE, node=NODE))
    status, result, _ = call(
        routes.oracle_mesh_read_request,
        Request(intent_body(device_id=DEVICE), st))
    assert status == 403
    assert result["error"]["code"] == "oracle_mesh_ownership_unverified"

_NO_WATCH = object()


def _deployment_env(mapping=None, secret=SECRET, mode="mesh", watch=_NO_WATCH):
    import json
    env = {
        routes.ORACLE_MESH_OWNERSHIP_MAP_ENV: json.dumps(
            mapping if mapping is not None else _mapping()),
        routes.ORACLE_MESH_CHANNEL_SECRET_ENV: secret,
        routes.ORACLE_MESH_EXECUTION_MODE_ENV: mode,
    }
    if watch is not _NO_WATCH:
        env[routes.CONNECTOR_WATCH_READ_SECRET_ENV] = watch
    return env


def test_the_env_builder_reads_the_optional_watch_secret_and_keeps_it_optional():
    """Deployment wiring for the split secret.

    Absent means "not configured", not a failure: the read-only leg then keeps the
    channel-secret-only behaviour, and the watch workflow reports UNKNOWN instead of
    authenticating with a credential it must not hold.
    """
    import asyncio

    plain = asyncio.run(routes.build_oracle_mesh_return_source_from_env(
        _deployment_env(watch=WATCH_SECRET)))
    assert plain is not None
    assert plain.check_read_secret(WATCH_SECRET) is True
    assert plain.check_channel_secret(WATCH_SECRET) is False

    absent = asyncio.run(routes.build_oracle_mesh_return_source_from_env(
        _deployment_env()))
    assert absent is not None
    assert absent.check_read_secret(WATCH_SECRET) is False
    assert absent.check_read_secret(SECRET) is True

    class Store:
        def get(self):
            return WATCH_SECRET

    stored = asyncio.run(routes.build_oracle_mesh_return_source_from_env(
        _deployment_env(watch=Store())))
    assert stored is not None and stored.check_read_secret(WATCH_SECRET) is True

    # A watch value the secret rules refuse makes the source unconfigured rather than
    # silently falling back to "channel only" for a deployment that asked for a split.
    refused = asyncio.run(routes.build_oracle_mesh_return_source_from_env(
        _deployment_env(watch="short")))
    assert refused is None


def test_env_builder_resolves_the_secrets_store_binding():
    """The channel secret arrives as a store object; the builder awaits it."""
    import asyncio
    import json

    class Store:
        def __init__(self, value=None, fail=False):
            self._value = value
            self._fail = fail
            self.calls = 0
        async def get(self):
            self.calls += 1
            if self._fail:
                raise RuntimeError("store unavailable")
            return self._value

    store = Store(SECRET)
    env = _deployment_env()
    env[routes.ORACLE_MESH_CHANNEL_SECRET_ENV] = store
    source = asyncio.run(routes.build_oracle_mesh_return_source_from_env(env))
    assert source is not None and source.configured is True
    assert source.execution_mode == "mesh"
    assert source.check_channel_secret(SECRET) is True
    assert store.calls == 1

    # A plain string secret still works (local/dev parity).
    plain = asyncio.run(routes.build_oracle_mesh_return_source_from_env(
        _deployment_env()))
    assert plain is not None and plain.check_channel_secret(SECRET) is True

    # An unreadable store keeps the source unconfigured: routes unmounted.
    dead = asyncio.run(routes.build_oracle_mesh_return_source_from_env(
        _deployment_env(secret=Store(fail=True))))
    assert dead is None
    missing = asyncio.run(routes.build_oracle_mesh_return_source_from_env(
        {routes.ORACLE_MESH_OWNERSHIP_MAP_ENV: json.dumps(_mapping())}))
    assert missing is None


def test_env_builder_resolves_the_ownership_map_secrets_store_binding():
    """The ownership map is a Secrets Store object too: resolve it via async get()."""
    import asyncio
    import json

    class Store:
        def __init__(self, value=None, fail=False):
            self._value = value
            self._fail = fail
            self.calls = 0
        async def get(self):
            self.calls += 1
            if self._fail:
                raise RuntimeError("store unavailable")
            return self._value

    map_store = Store(json.dumps(_mapping()))
    env = _deployment_env()
    env[routes.ORACLE_MESH_OWNERSHIP_MAP_ENV] = map_store
    source = asyncio.run(routes.build_oracle_mesh_return_source_from_env(env))
    assert source is not None and source.configured is True
    assert source.check_channel_secret(SECRET) is True
    assert map_store.calls == 1

    # An unreadable map store keeps the source unconfigured: routes unmounted.
    dead_env = _deployment_env()
    dead_env[routes.ORACLE_MESH_OWNERSHIP_MAP_ENV] = Store(fail=True)
    assert asyncio.run(routes.build_oracle_mesh_return_source_from_env(dead_env)) is None

    # An empty map value never configures the source.
    empty_env = _deployment_env()
    empty_env[routes.ORACLE_MESH_OWNERSHIP_MAP_ENV] = Store("   ")
    assert asyncio.run(routes.build_oracle_mesh_return_source_from_env(empty_env)) is None


class TestScopeRefusalTelemetry:
    """#4139: the Identity refusal code must survive the fixed public projection.

    The public error is one bounded code, so without the stage event the real
    Identity cause is unobservable. Only the code travels; no message, subject,
    account or workspace value is projected.
    """

    def test_owner_scope_refusal_keeps_the_identity_code(self, monkeypatch):
        from app.control_plane_identity import IdentityBridgeError

        emitted: list[dict] = []
        monkeypatch.setattr(
            mesh_execution, "emit_stage_event", lambda **entry: emitted.append(entry)
        )
        monkeypatch.setattr(mesh_dispatch, 'emit_stage_event', lambda **entry: emitted.append(entry))

        class _RefusingIdentity:
            async def resolve_connector_owner_scope(self, *, session_id):
                del session_id
                raise IdentityBridgeError(
                    503, "canonical_scope_not_established",
                    "one established connector context required",
                )

        monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(mesh_execution, "_verified_owner_request", _verified)
        monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", _verified)

        target, denial = asyncio.run(routes.resolve_oracle_mesh_execution(
            Request({}, state(identity=_RefusingIdentity())),
            path_relative="meshcentral-padiem-trial.txt",
        ))

        assert target is None
        assert denial.status_code == 503
        assert json.loads(denial.body)["error"]["code"] == (
            "oracle_mesh_device_directory_unavailable"
        )
        assert emitted == [{
            "stage": "mesh.owner_scope", "outcome": "error", "duration_ms": 0,
            "code": "canonical_scope_not_established",
        }]

    def test_owner_scope_refusal_without_a_bounded_code_projects_no_code(self, monkeypatch):
        emitted: list[dict] = []
        monkeypatch.setattr(
            mesh_execution, "emit_stage_event", lambda **entry: emitted.append(entry)
        )
        monkeypatch.setattr(mesh_dispatch, 'emit_stage_event', lambda **entry: emitted.append(entry))

        class _OpaqueIdentity:
            async def resolve_connector_owner_scope(self, *, session_id):
                del session_id
                raise RuntimeError("raw backend text must never be projected")

        monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(mesh_execution, "_verified_owner_request", _verified)
        monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", _verified)

        target, denial = asyncio.run(routes.resolve_oracle_mesh_execution(
            Request({}, state(identity=_OpaqueIdentity())),
            path_relative="meshcentral-padiem-trial.txt",
        ))

        assert target is None
        assert denial.status_code == 503
        assert emitted == [{
            "stage": "mesh.owner_scope", "outcome": "error", "duration_ms": 0,
            "code": None,
        }]
        assert "raw backend text" not in json.dumps(emitted)

    def test_successful_scope_resolution_emits_nothing(self, monkeypatch):
        emitted: list[dict] = []
        monkeypatch.setattr(
            mesh_execution, "emit_stage_event", lambda **entry: emitted.append(entry)
        )
        monkeypatch.setattr(mesh_dispatch, 'emit_stage_event', lambda **entry: emitted.append(entry))
        monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(mesh_execution, "_verified_owner_request", _verified)
        monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", _verified)

        target, denial = asyncio.run(routes.resolve_oracle_mesh_execution(
            Request({}, state(identity=Identity(consent(account=ACCOUNT)))),
            path_relative="meshcentral-padiem-trial.txt",
        ))

        assert denial is None
        assert target is not None
        assert emitted == []


# ---------------------------------------------------------------- 0-byte results
def test_legacy_empty_failed_result_is_pinned_with_canonical_empty_digest(monkeypatch):
    """A 0-byte failed read with a legacy empty digest must be delivered.

    Regression: production pins reject an empty digest, so the pre-fix
    server answered 503 without parking and every resend died on 409.
    """
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce, termination="exited", exit_code=1,
                            content_utf8="", content_sha256="", content_bytes=0),
                state(history=history), secret=SECRET),
    )
    assert status == 200 and result["status"] == "failed"
    assert history.rows[dispatch_id]["result_sha256"] == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert history.rows[dispatch_id]["result_bytes"] == 0
    assert history.rows[dispatch_id]["state"] == "failed"
    assert "종료 코드: 1" in history.appended[0]["content"]


def test_legacy_empty_success_is_reported_as_an_empty_file(monkeypatch):
    """A 0-byte successful read is an empty file, never an integrity refusal."""
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]
    status, result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce, termination="exited", exit_code=0,
                            content_utf8="", content_sha256="", content_bytes=0),
                state(history=history), secret=SECRET),
    )
    assert status == 200 and result["status"] == "completed"
    assert history.appended[0]["content"] == (
        "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n(빈 파일)\n--- 출력 끝 ---"
    )


def test_pin_store_error_parks_and_identical_resend_succeeds(monkeypatch):
    """A transient pin failure must stay retryable instead of 409-stranding."""
    setup_auth(monkeypatch)
    history = History(record_fails=1)
    dispatch_id = create_dispatch(history)
    _, poll, _ = call(routes.oracle_mesh_read_poll,
                      Request({}, state(history=history), secret=SECRET))
    nonce = poll["dispatch"]["nonce"]
    fail_status, fail_result, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert fail_status == 503
    assert fail_result["error"]["code"] == "oracle_mesh_dispatch_unavailable"
    assert history.rows[dispatch_id]["state"] == "store_failed"
    ok_status, ok, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert ok_status == 200 and ok["claim"] == "retry"
    assert len(history.appended) == 1
    assert history.appended[0]["content"] == (
        "PC 파일 읽기 결과\n--- 출력 1/1 시작 ---\n" + TEXT + "\n--- 출력 끝 ---"
    )


def test_4979_waited_channel_delivers_queued_dispatch_once(monkeypatch):
    """Authenticated live HTTPS channel waits, then claims the durable queue once."""
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    original = history.oldest_pending_oracle_mesh_dispatch
    reads = {"count": 0}
    delays = []

    async def delayed_pending():
        reads["count"] += 1
        if reads["count"] == 1:
            return None
        return await original()

    import threading

    real_sleep = asyncio.sleep
    test_thread = threading.current_thread()

    async def fake_sleep(duration):
        # ``asyncio.sleep`` is patched for the whole process. A background
        # event loop that an earlier test left running in its own thread
        # reaches this fake too; it keeps its real wait and is not counted
        # as this route's wait (CI saw 9232 such calls here once).
        if threading.current_thread() is not test_thread:
            return await real_sleep(duration)
        delays.append(duration)

    monkeypatch.setattr(history, "oldest_pending_oracle_mesh_dispatch", delayed_pending)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    request = Request({}, state(history=history), secret=SECRET)
    request.headers["x-oracle-mesh-wait"] = "20"
    status, body, _ = call(routes.oracle_mesh_read_poll, request)
    assert status == 200
    assert body["dispatch"]["dispatch_id"] == dispatch_id
    assert len(delays) == 1
    assert 0 < delays[0] <= 2
    second, duplicate, _ = call(
        routes.oracle_mesh_read_poll,
        Request({}, state(history=history), secret=SECRET),
    )
    assert second == 200 and duplicate["dispatch"] is None


def test_4979_waited_channel_keeps_secret_gate(monkeypatch):
    history = History()
    request = Request({}, state(history=history))
    request.headers["x-oracle-mesh-wait"] = "20"
    status, body, _ = call(routes.oracle_mesh_read_poll, request)
    assert status == 403
    assert body["error"]["code"] == "oracle_mesh_channel_rejected"

def test_5015_mesh_source_startup_reason_does_not_log_secrets(caplog):
    """Worker startup emits only fixed denial reasons, never Secrets Store bytes."""
    class FailedSecret:
        async def get(self):
            raise RuntimeError("PRIVATE_SECRET_FETCH_ERROR_DO_NOT_LOG")

    caplog.set_level("WARNING", logger="app.oracle_mesh_source")
    env = _deployment_env()
    env[routes.ORACLE_MESH_CHANNEL_SECRET_ENV] = FailedSecret()
    result = asyncio.run(routes.build_oracle_mesh_return_source_from_env(env))
    assert result is None
    assert caplog.messages == ["oracle_mesh_source_unconfigured=channel_secret_fetch_failed"]
    assert "PRIVATE_" not in caplog.text
    caplog.clear()

    env = _deployment_env()
    env[routes.ORACLE_MESH_OWNERSHIP_MAP_ENV] = "PRIVATE_BAD_MAPPING_DO_NOT_LOG"
    assert asyncio.run(routes.build_oracle_mesh_return_source_from_env(env)) is None
    assert caplog.messages == ["oracle_mesh_source_unconfigured=ownership_map_malformed"]
    assert "PRIVATE_" not in caplog.text
    caplog.clear()

    good = asyncio.run(routes.build_oracle_mesh_return_source_from_env(_deployment_env()))
    assert good is not None and good.configured is True
    assert caplog.messages == []


# ------------------------------------------------------- the owner's stop, read back
_MISSING = object()


def _cancel_read(history, dispatch_id, *, secret=SECRET, payload=_MISSING):
    if payload is _MISSING:
        payload = {"dispatch_id": dispatch_id}
    return call(
        routes.oracle_mesh_read_cancel_check,
        Request(payload, state(history=history), secret=secret),
    )


def test_the_executor_reads_the_owner_stop_for_the_command_it_is_running(monkeypatch):
    """One dispatch id in, one boolean out - and the claim survives the read.

    #5895: the owner's 그만 has to reach a command the executor already holds,
    because #5995 removed the client deadline and a PC that never answers would
    otherwise hold every later operation on that PC behind it. This read claims
    nothing and writes nothing, which is what lets the executor ask it between
    read slices for as long as the PC works.
    """
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    _status, poll, _headers = call(
        routes.oracle_mesh_read_poll,
        Request({}, state(history=history), secret=SECRET),
    )
    nonce = poll["dispatch"]["nonce"]

    status, body, _ = _cancel_read(history, dispatch_id)
    assert status == 200 and body == {"ok": True, "cancelled": False}

    history.cancelled_flags = {dispatch_id}
    status, body, _ = _cancel_read(history, dispatch_id)
    assert status == 200 and body == {"ok": True, "cancelled": True}

    # Reading the stop is not consuming the claim: the result is still owed.
    assert history.rows[dispatch_id]["nonce_sha256"]
    status, submitted, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body(dispatch_id, nonce), state(history=history), secret=SECRET),
    )
    assert status == 200, submitted


def test_the_stop_read_is_channel_only_and_answers_no_when_it_cannot_ask(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)

    status, body, _ = _cancel_read(history, dispatch_id, secret=None)
    assert status == 403 and body["error"]["code"] == "oracle_mesh_channel_rejected"

    for payload in ({}, {"dispatch_id": ""}, {"dispatch_id": {"a": 1}}, {"other": 1}, None):
        bad = _cancel_read(history, dispatch_id, payload=payload)
        assert bad[0] == 400, (payload, bad)

    # An unreadable answer is never an owner's stop, and it is not a confirmed
    # "not cancelled" either (#105): the caller that releases a held PC send on
    # this answer must be able to tell a failed read apart from a decision.
    history.cancellation_raises = True
    status, body, _ = _cancel_read(history, dispatch_id)
    assert status == 503 and body == {
        "ok": False, "error": {"code": "oracle_mesh_cancel_unavailable"},
    }
    history.cancellation_raises = False
    history.cancelled_flags = set()


def test_a_non_boolean_stop_flag_is_not_a_confirmed_answer(monkeypatch):
    """#105: only the server's own boolean is a decision; anything else is unknown."""
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)

    async def not_a_decision(*, dispatch_id, active_only=False):
        return None

    history.oracle_mesh_dispatch_cancellation = not_a_decision
    status, body, _ = _cancel_read(history, dispatch_id)
    assert status == 503 and body == {
        "ok": False, "error": {"code": "oracle_mesh_cancel_unavailable"},
    }

    async def confirmed_stop(*, dispatch_id, active_only=False):
        return True

    history.oracle_mesh_dispatch_cancellation = confirmed_stop
    status, body, _ = _cancel_read(history, dispatch_id)
    assert status == 200 and body == {"ok": True, "cancelled": True}


# ------------------------------------ #7215: the user-mode client reads its own stop
def _mint_cancel_token(dispatch_id: str, *, secret: str = SECRET) -> str:
    source = routes.build_oracle_mesh_return_source(
        _mapping(), secret, routes.EXECUTION_MODE_MESH)
    assert source is not None
    return source.cancel_check_token(dispatch_id)


def _cancel_poll(history, dispatch_id, *, token, payload=_MISSING):
    # PUBLIC leg: the PC client carries a per-dispatch token, NOT the channel secret.
    if payload is _MISSING:
        payload = {"dispatch_id": dispatch_id, "token": token}
    return call(
        routes.oracle_mesh_read_cancel_poll,
        Request(payload, state(history=history)),
    )


def test_the_user_mode_client_reads_its_own_stop_with_a_per_dispatch_token(monkeypatch):
    """The token is the whole authority: this dispatch's own stop, nothing else.

    #7215: the user-mode client runs as SYSTEM on the PC and cannot carry the
    channel secret, so it carries a per-dispatch token and asks only whether THIS
    dispatch is cancelled. A correct token answers the flag; anything else is a flat
    404 that reveals nothing - not even whether the dispatch exists.
    """
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    token = _mint_cancel_token(dispatch_id)

    status, body, _ = _cancel_poll(history, dispatch_id, token=token)
    assert status == 200 and body == {"ok": True, "cancelled": False}

    history.cancelled_flags = {dispatch_id}
    status, body, _ = _cancel_poll(history, dispatch_id, token=token)
    assert status == 200 and body == {"ok": True, "cancelled": True}

    # A wrong token, another dispatch's token, a missing/blank/non-string token:
    # every one is the same 404 with a fixed body, so a caller learns nothing.
    other_token = _mint_cancel_token("dsp-other")
    for bad in (
        {"dispatch_id": dispatch_id, "token": "deadbeef"},
        {"dispatch_id": dispatch_id, "token": other_token},
        {"dispatch_id": dispatch_id, "token": ""},
        {"dispatch_id": dispatch_id, "token": 123},
        {"dispatch_id": dispatch_id},
        {"token": token},
        {},
        None,
    ):
        status, body, _ = _cancel_poll(history, dispatch_id, token=token, payload=bad)
        assert status == 404 and body == {"ok": False, "error": {"code": "not_found"}}, bad


def test_the_cancel_poll_token_is_a_capability_and_never_the_channel_secret():
    """A hex capability bound to the secret and the dispatch, not the secret itself."""
    source = routes.build_oracle_mesh_return_source(
        _mapping(), SECRET, routes.EXECUTION_MODE_MESH)
    token = source.cancel_check_token("dsp-7215")
    assert len(token) == 64 and all(c in "0123456789abcdef" for c in token)
    # Possessing the token must never leak the channel secret, nor be replayable as it.
    assert token != SECRET
    assert not source.check_channel_secret(token)
    assert source.cancel_check_token_matches("dsp-7215", token)
    assert not source.cancel_check_token_matches("dsp-other", token)
    assert not source.cancel_check_token_matches("dsp-7215", token.upper())
    assert not source.cancel_check_token_matches("dsp-7215", None)
    assert not source.cancel_check_token_matches("dsp-7215", "")
    # Domain-separated: it is NOT a bare HMAC of the id, so it cannot stand in for
    # any other use of the same key, and a different secret yields a different token.
    bare = hmac.new(SECRET.encode("utf-8"), b"dsp-7215", hashlib.sha256).hexdigest()
    assert token != bare
    other_secret = routes.build_oracle_mesh_return_source(
        _mapping(), "another-channel-secret-value-000000", routes.EXECUTION_MODE_MESH)
    assert other_secret.cancel_check_token("dsp-7215") != token
    # Deterministic for the same secret and id, so an executor-minted token also matches.
    again = routes.build_oracle_mesh_return_source(
        _mapping(), SECRET, routes.EXECUTION_MODE_MESH)
    assert again.cancel_check_token("dsp-7215") == token


def test_the_cancel_poll_answers_no_when_the_store_cannot_answer(monkeypatch):
    """A read failure is never an owner's stop - the same safe default as the executor leg."""
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)
    token = _mint_cancel_token(dispatch_id)
    history.cancellation_raises = True
    status, body, _ = _cancel_poll(history, dispatch_id, token=token)
    assert status == 200 and body == {"ok": True, "cancelled": False}


# --------------------------------------- what the server counts as work on one PC
def _busy_read(history, node, *, secret=SECRET, payload=_MISSING, **fields):
    if payload is _MISSING:
        payload = {"node_ref": node}
        payload.update(fields)
    return call(
        routes.oracle_mesh_read_busy_check,
        Request(payload, state(history=history), secret=secret),
    )


def test_the_executor_asks_whether_a_pc_is_working_before_it_clears_one(monkeypatch):
    """#6106 follow-up, one node reference in and one boolean out.

    The connector can see its own running dispatch and nothing else. The failover
    partner (#5462) can hold a claim on the same PC, and the agent answers this
    host's request "already busy" and drops it, so the silence the first host reads
    is the partner's real work. Clearing it would cut a job short, which standard
    rule 1 forbids, so this read decides whether the sweep runs at all.

    It claims nothing and writes nothing, the same as the stop read, and the asker's
    own dispatch id is excluded so the answer can be "idle" at all.
    """
    setup_auth(monkeypatch)
    history = History()
    dispatch_id = create_dispatch(history)

    history.live_claims = 0
    status, body, _ = _busy_read(history, NODE, dispatch_id=dispatch_id)
    assert status == 200 and body == {"ok": True, "working": False, "live_claims": 0}

    history.live_claims = 2
    status, body, _ = _busy_read(history, NODE, dispatch_id=dispatch_id)
    assert status == 200 and body == {"ok": True, "working": True, "live_claims": 2}

    # Asking is not claiming and not consuming: the row is still pending and its
    # result is still owed.
    assert history.rows[dispatch_id]["state"] == "pending"


def test_the_busy_read_is_channel_only_and_answers_busy_when_it_cannot_ask(monkeypatch):
    """Every unreadable case answers ``working: true``.

    That is the stop read's default turned around, and for the same reason read the
    other way: the answer unlocks ending a process on a customer machine, so an
    answer this route cannot prove must be the one that touches nothing.
    """
    setup_auth(monkeypatch)
    history = History()

    status, body, _ = _busy_read(history, NODE, secret=None)
    assert status == 403 and body["error"]["code"] == "oracle_mesh_channel_rejected"

    for bad in ({}, {"node_ref": ""}, {"node_ref": 12}, {"node_ref": None},
                {"node_ref": NODE, "dispatch_id": {"a": 1}},
                {"node_ref": NODE, "dispatch_id": "x" * 129}, None):
        status, body, _ = _busy_read(history, NODE, payload=bad)
        assert status == 400, (bad, body)

    history.live_claims_raises = True
    status, body, _ = _busy_read(history, NODE, dispatch_id="dsp_" + "a" * 32)
    assert status == 200 and body["working"] is True, "not a free sweep"

    # A store with no such reader is not configured, not idle.
    status, body, _ = call(
        routes.oracle_mesh_read_busy_check,
        Request({"node_ref": NODE}, SimpleNamespace(
            history_store=SimpleNamespace(),
            oracle_mesh_return_source=routes.build_oracle_mesh_return_source(
                _mapping(), SECRET, routes.EXECUTION_MODE_MESH,
            ),
        ), secret=SECRET),
    )
    assert status == 503 and body["error"]["code"] == "oracle_mesh_unconfigured"


def test_the_busy_route_is_mounted_on_the_same_channel_proof_as_poll():
    """A new executor leg is mounted where the existing legs are, not beside them."""

    source = inspect.getsource(routes.oracle_mesh_read_busy_check)
    assert "_channel_proof(request, mesh_source)" in source, "the same secret gate"
    assert routes.ORACLE_MESH_READ_BUSY_PATH == "/api/claw/connector/mesh-reads/busy"
    app_source = factory_area_source()
    assert ('Route(ORACLE_MESH_READ_BUSY_PATH, oracle_mesh_read_busy_check,'
            ' methods=["POST"])') in app_source


def _lane_status_read(history, *, secret=SECRET, payload=None, presence=None,
                      watch_secret=None):
    return call(
        routes.oracle_mesh_read_lane_status,
        Request(
            {} if payload is None else payload,
            state(history=history, presence=presence, watch_secret=watch_secret),
            secret=secret,
        ),
    )


def test_the_monitor_reads_the_lane_as_counts_and_ages(monkeypatch):
    """#82 standard 4: work waiting for a claim is a number a monitor can read.

    Nothing is claimed or written, and the numbers are the lane's own columns:
    a monitor may ask every few minutes forever. A store that will not answer is a
    503 rather than a zero, because "nothing is waiting" read from a failed read
    would call a stalled lane healthy.
    """
    setup_auth(monkeypatch)
    history = History()
    lane = {
        "unclaimed": {"count": 3, "oldest_seconds": 900},
        "claimed": {"count": 1, "oldest_seconds": 40},
        "nodes": [{"node_ref": NODE, "open": 4, "oldest_seconds": 900}],
    }
    history.lane_status = lane
    status, body, _ = _lane_status_read(history)
    assert status == 200 and body == {"ok": True, **lane}

    status, body, _ = _lane_status_read(history, secret=None)
    assert status == 403 and body["error"]["code"] == "oracle_mesh_channel_rejected"

    history.lane_status_raises = True
    status, body, _ = _lane_status_read(history)
    assert status == 503 and body["error"]["code"] == "oracle_mesh_lane_unavailable"

    # A request with no body is the plain read; a body must still be a JSON object.
    for bad in ("not json", [1, 2], {"device_ids": "not a list"},
                {"device_ids": [None]}):
        status, body, _ = _lane_status_read(History(), payload=bad)
        assert status == 400, (bad, body)


def test_lane_status_accepts_more_devices_than_the_old_arbitrary_cap(monkeypatch):
    """#5882 2차: the eight-device presence cap was an arbitrary bound.

    The trusted executor names its own devices; the 8KiB request-body ceiling is
    the real bound on how many ids can arrive, so twelve ids — one more than the
    old cap allowed — must read like any other poll instead of a 400.
    """
    setup_auth(monkeypatch)
    loaded = {}

    class _Presence:
        async def load(self, device_id):
            return loaded.get(device_id)

    ids = ["device-%02d" % index for index in range(12)]
    loaded["device-00"] = {"connected": 1, "received_at": "2026-11-02T00:00:00Z"}
    status, body, _ = _lane_status_read(
        History(), payload={"device_ids": ids}, presence=_Presence(),
    )
    assert status == 200, body
    beats = body["beats"]
    assert [beat["device_id"] for beat in beats] == ids
    assert beats[0]["seen"] is True and beats[0]["connected"] is True
    assert all(beat["seen"] is False for beat in beats[1:])


def test_the_lane_status_reports_the_executor_beat_only_for_devices_it_is_asked_about(
    monkeypatch,
):
    """The presence beat is the only real evidence of "the executor was alive".

    The caller names the devices, and a device with no row is reported as
    ``seen: false`` rather than as an offline device: absence of a record and a
    recorded disconnection are different facts.
    """
    setup_auth(monkeypatch)
    loaded = {}

    class _Presence:
        async def load(self, device_id):
            return loaded.get(device_id)

    loaded["device-oracle-1"] = {"connected": 1, "received_at": "2026-10-29T00:00:00Z"}
    status, body, _ = _lane_status_read(
        History(), payload={"device_ids": ["device-oracle-1", "device-never-seen"]},
        presence=_Presence(),
    )
    assert status == 200, body
    assert body["beats"] == [
        {"device_id": "device-oracle-1", "connected": True,
         "received_at": "2026-10-29T00:00:00Z", "seen": True},
        {"device_id": "device-never-seen", "connected": None,
         "received_at": None, "seen": False},
    ]


def test_the_lane_status_route_is_mounted_where_the_other_executor_legs_are():
    source = factory_area_source()
    assert ("Route(ORACLE_MESH_READ_LANE_STATUS_PATH, oracle_mesh_read_lane_status,"
            ' methods=["POST"])') in source
    handler = inspect.getsource(routes.oracle_mesh_read_lane_status)
    # The read-only leg takes the watch secret; every mutating leg takes the channel
    # secret only. This test pins which one this route uses.
    assert "_watch_read_proof(request, mesh_source)" in handler
    assert "_channel_proof(request, mesh_source)" not in handler
    assert routes.ORACLE_MESH_READ_LANE_STATUS_PATH == (
        "/api/claw/connector/mesh-reads/lane-status")


WATCH_SECRET = "watch-only-read-secret-value-261029"


def test_the_watch_secret_opens_the_lane_read_and_nothing_that_can_claim(monkeypatch):
    """#82 security: the monitor must not hold the credential that can take work.

    The channel secret can claim a dispatch and submit a result on a customer PC. A
    workflow that leaked it could steal work from the executor or plant a result for
    work that never ran, so the read-only leg accepts a second, separate secret — and
    every mutating leg keeps refusing it.
    """
    setup_auth(monkeypatch)
    history = History()

    # The read-only secret works for the read.
    status, body, _ = _lane_status_read(history, secret=WATCH_SECRET,
                                        watch_secret=WATCH_SECRET)
    assert status == 200 and body["ok"] is True

    # The channel secret still works there, unchanged.
    status, body, _ = _lane_status_read(history, secret=SECRET, watch_secret=WATCH_SECRET)
    assert status == 200

    # And the read-only secret is refused by every leg that can mutate the lane.
    from app import oracle_mesh_lease_renew_routes as renew_routes

    for handler in (routes.oracle_mesh_read_poll,
                    renew_routes.oracle_mesh_read_renew,
                    routes.oracle_mesh_read_cancel_check,
                    routes.oracle_mesh_read_busy_check):
        status, body, _ = call(
            handler,
            Request({"dispatch_id": "dsp_" + "a" * 32},
                    state(history=history, watch_secret=WATCH_SECRET),
                    secret=WATCH_SECRET),
        )
        assert status == 403, (handler.__name__, status, body)
        assert body["error"]["code"] == "oracle_mesh_channel_rejected"

    # The submission leg too: a planted result must never come from the watch secret.
    status, body, _ = call(
        routes.oracle_mesh_read_result,
        Request(result_body("dsp_" + "a" * 32, "n" * 32),
                state(history=history, watch_secret=WATCH_SECRET),
                secret=WATCH_SECRET),
    )
    assert status == 403 and body["error"]["code"] == "oracle_mesh_channel_rejected"


def test_without_a_watch_secret_only_the_channel_secret_is_accepted(monkeypatch):
    setup_auth(monkeypatch)
    status, body, _ = _lane_status_read(History(), secret=WATCH_SECRET)
    assert status == 403 and body["error"]["code"] == "oracle_mesh_channel_rejected"
    status, body, _ = _lane_status_read(History(), secret=SECRET)
    assert status == 200


def test_the_read_leg_keeps_the_512_character_refusal(monkeypatch):
    setup_auth(monkeypatch)
    for secret in (WATCH_SECRET, SECRET):
        status, body, _ = _lane_status_read(
            History(), secret=secret + "x" * 600, watch_secret=WATCH_SECRET,
        )
        assert status == 403, secret[:6]


def test_one_value_under_two_names_is_refused_at_composition():
    # A deployment that sets both names to the same value would look split and not be.
    assert routes.build_oracle_mesh_return_source(
        _mapping(), SECRET, routes.EXECUTION_MODE_MESH, SECRET,
    ) is None
    assert routes.build_oracle_mesh_return_source(
        _mapping(), SECRET, routes.EXECUTION_MODE_MESH, "too-short",
    ) is None


def test_a_cancelled_command_reports_no_exit_code_rather_than_an_invented_zero():
    """The killed client never saw a console answer, so nothing may claim one."""
    source = inspect.getsource(routes.oracle_mesh_read_result)
    source += inspect.getsource(routes._oracle_mesh_read_result_verify)
    source += inspect.getsource(routes._oracle_mesh_read_result_outcome)
    allowed = source.split('wire.get("termination") not in (', 1)[1].split("):", 1)[0]
    assert '"cancelled"' in allowed
    for observed in ("timed_out", "no_reply", "not_executed"):
        assert '"%s"' % observed in allowed
    assert "_oracle_mesh_read_result_verify(request)" in inspect.getsource(
        routes.oracle_mesh_read_result
    )


def test_a_dollar_node_ref_is_bounded_text() -> None:
    """#261105: the return route reads the same node id the agent read."""
    node = "7P4oTs4hg$bNJQXe2OBFdAL3yxcWzF829xUYLa9h6Io5AZqaX6$v5ziNLxqfb$pB"
    assert routes._ref(node, 256) == node
    assert routes._ref("$D62t1", 256) == "$D62t1"
    for bad in ("bad node", "noderef", "", "x" * 257):
        assert routes._ref(bad, 256) is None


def test_source_extraction_preserves_class_and_instance_state():
    from app import oracle_mesh_source as moved

    assert routes.OracleMeshReturnSource is moved.OracleMeshReturnSource
    assert routes.UnconfiguredOracleMeshReturnSource is moved.UnconfiguredOracleMeshReturnSource
    assert routes.build_oracle_mesh_return_source is moved.build_oracle_mesh_return_source
    assert routes.build_oracle_mesh_return_source_from_env is moved.build_oracle_mesh_return_source_from_env
    source = routes.build_oracle_mesh_return_source(
        _mapping(), SECRET, routes.EXECUTION_MODE_MESH, WATCH_SECRET,
    )
    assert type(source) is moved.OracleMeshReturnSource
    before = tuple(getattr(source, key) for key in ("_rows", "_secret", "_watch_secret", "_mode"))
    assert moved.OracleMeshReturnSource.check_channel_secret(source, SECRET)
    assert routes.OracleMeshReturnSource.check_watch_secret(source, WATCH_SECRET)
    assert source.execution_mode == routes.EXECUTION_MODE_MESH
    assert all(getattr(source, key) is value for key, value in zip(
        ("_rows", "_secret", "_watch_secret", "_mode"), before,
    ))


class _MutableOwnerLinks:
    def __init__(self, devices, *, fail=False):
        self.devices = list(devices)
        self.fail = fail

    async def list_helper_update_preferences(self, *, user_id):
        if self.fail:
            raise OSError("synthetic link store failure")
        if user_id != OWNER:
            return []
        return [{"link_id": "link-" + d, "mesh_node_id": d} for d in self.devices]


def test_read_intent_foreign_pc_link_is_not_queued(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    links = _MutableOwnerLinks([DEVICE, NODE])
    st = state(
        mesh=_mapping(device="device-2", node="node-2"),
        history=history,
        identity=Identity(consent(device="device-2")),
        links=links,
    )
    status, result, _ = call(
        routes.oracle_mesh_read_request,
        Request(intent_body(device_id="device-2"), st),
    )
    assert status == 409
    assert result["error"]["code"] == "pc_connection_required"
    assert history.rows == {}


def test_read_intent_link_paused_after_strict_scope_is_not_queued(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    links = _MutableOwnerLinks([DEVICE, NODE])

    class _BreakingIdentity(Identity):
        def __init__(self):
            super().__init__(consent())
            self.scope_reads = 0

        async def resolve_connector_owner_scope(self, *, session_id):
            value = await super().resolve_connector_owner_scope(session_id=session_id)
            self.scope_reads += 1
            if self.scope_reads >= 2:
                links.devices = []
            return value

    st = state(history=history, identity=_BreakingIdentity(), links=links)
    status, result, _ = call(
        routes.oracle_mesh_read_request, Request(intent_body(), st),
    )
    assert status == 409
    assert result["error"]["code"] == "pc_connection_required"
    assert history.rows == {}


def test_read_intent_link_store_failure_is_503_not_missing_link(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    st = state(
        history=history,
        links=_MutableOwnerLinks([DEVICE, NODE], fail=True),
    )
    status, result, _ = call(
        routes.oracle_mesh_read_request, Request(intent_body(), st),
    )
    assert status == 503
    assert result["error"]["code"] == "oracle_mesh_device_directory_unavailable"
    assert history.rows == {}
