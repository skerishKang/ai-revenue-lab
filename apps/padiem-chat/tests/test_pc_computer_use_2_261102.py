"""#6460 step 2 — typed text that never rests in the record, and open key combos.

The audit row names a typed value only by length, digest prefix and an
unguessable reference; the value is deposited once and taken once by the
executor that claimed that dispatch. These tests use injected fakes only: no
real PC, no real queue, no real browser.
"""

from __future__ import annotations


import asyncio
import json
from types import SimpleNamespace


from app import oracle_mesh_read_return_routes as routes

ACCOUNT = "account-oracle-1"
DEVICE = "device-oracle-1"
NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
SECRET = "synthetic-deployment-channel-secret-261102"


def _mapping(command_exec: bool = True) -> list[dict]:
    row = {
        "account_ref": ACCOUNT, "device_id": DEVICE, "node_ref": NODE,
        "root_ref": "meshcentral_private_trial",
        "path_relative": "meshcentral-padiem-trial.txt",
        "file_path": "C:\\work\\meshcentral-padiem-trial.txt",
    }
    if command_exec:
        row["command_exec"] = True
    return [row]


# ── recognition ─────────────────────────────────────────────────────────────


# ── the value never lands in the record ─────────────────────────────────────


# ── the poll hands it over exactly once ────────────────────────────────────


class TextStore:
    def __init__(self, value):
        self.value = value
        self.taken: list[str] = []

    async def take_desktop_text(self, *, ref):
        self.taken.append(ref)
        value, self.value = self.value, None
        return value


class PendingHistory:
    """The one row the poll is allowed to claim."""

    def __init__(self, command_text, ref):
        self.row = {
            "dispatch_id": "dsp_" + "a" * 32, "expires_at": "2099-01-01T00:00:00Z",
            "node_ref": NODE, "file_path": "C:\\work\\x.txt", "account_ref": ACCOUNT,
            "device_id": DEVICE, "binding_ref": None, "root_ref": "root",
            "path_relative": "x.txt", "command_id": "cmd", "run_id": "run",
            "tool_request_ref": "ref", "request_id": "req", "revision_ref": "rev",
            "evidence_ref": None, "request_fingerprint": "fp",
            "kind": "desktop", "command_text": command_text,
            # The production SELECT answers the mode for every row.
            "user_mode": 0,
        }
        self.ref = ref
        self.claimed = False

    async def oldest_pending_oracle_mesh_dispatch(self):
        return None if self.claimed else dict(self.row)

    async def claim_oracle_mesh_dispatch(self, *, dispatch_id, nonce_sha256):
        del dispatch_id, nonce_sha256
        if self.claimed:
            return False
        self.claimed = True
        return True


def _poll(state):
    from starlette.requests import Request

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    headers = [("content-type", "application/json")]
    if state.oracle_mesh_return_source is not None:
        headers.append((routes.ORACLE_MESH_CHANNEL_HEADER, SECRET))
    request = Request({"type": "http", "method": "POST", "path": routes.ORACLE_MESH_READ_POLL_PATH,
                       "app": SimpleNamespace(state=state), "headers": [
                           (name.lower().encode(), value.encode()) for name, value in headers]})
    return asyncio.run(routes.oracle_mesh_read_poll(request))


def test_the_claim_carries_the_value_once_and_then_it_is_gone():
    ref = "b" * 32
    command_text = "desktop:type\n#5:abc12345:" + ref
    store = TextStore("안녕")
    state = SimpleNamespace(
        oracle_mesh_return_source=routes.build_oracle_mesh_return_source(
            _mapping(), SECRET, routes.EXECUTION_MODE_MESH),
        history_store=PendingHistory(command_text, ref),
        desktop_text_store=store,
    )
    first = json.loads(_poll(state).body)["dispatch"]
    assert first["command_text"] == command_text
    assert first["desktop_text"] == "안녕"
    assert store.taken == [ref]
    # A second claim has no row left; nothing stale can be typed twice.
    second = json.loads(_poll(state).body)
    assert second["dispatch"] is None
