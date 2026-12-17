"""Shared scaffold for the Oracle Mesh read-return tests (#4139, #9986).

No live Broker, Identity or MeshCentral: the deployment ownership map, the
Identity consent and the official-client read port are all injected, so the
tests that import this module exercise the real route wiring, the real dispatch
state machine and the real executor loop through one state builder.  No test
lives here.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from _support.pc_owner_crosscheck import attach_owner_identity
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_execution as mesh_execution
from app import oracle_mesh_read_return_routes as routes
from app.history import HistoryError, HistoryForbidden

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

    def run_id(self) -> str:
        """The run the owner's request names (#5015: a test module may patch its own RUN)."""
        return RUN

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
        if user_id != OWNER or run_id != self.run_id():
            return None
        return {"run_id": self.run_id(), "conversation_id": CONVERSATION,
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
