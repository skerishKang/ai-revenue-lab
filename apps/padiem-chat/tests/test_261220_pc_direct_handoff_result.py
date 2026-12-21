"""#9124 A2: the PC's direct-handoff result comes through the Chat result door.

The queue service, its store door, the Chat-side queue proxy and the Chat result
route are the real ones on a real SQLite file. Nothing here reaches a server, a
PC or an operating secret.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import logging
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from _support.oracle_mesh_read_return_state import Request
from app import oracle_mesh_read_return_routes as routes
from app import oracle_mesh_result_routes as result_routes
from app.oracle_mesh_source import build_oracle_mesh_return_source
from app.queue_store_proxy import (
    QueueBackedPairingStore, QueueForwardingHistoryStore, QueueStoreClient,
)

ROOT = Path(__file__).resolve().parents[3]
QUEUE = ROOT / "apps" / "padiem-mesh-queue"
if str(QUEUE) not in sys.path:
    sys.path.insert(0, str(QUEUE))

CHANNEL = "c" * 32
SERVICE = "queue-service-secret-value-261220"
OWNER = "product-user-1"
OTHER = "account-beta"
NODE = "node//direct-alpha"
OTHER_NODE = "node//direct-beta"
RUN = "run_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32
DEVICE_MARKER = "PADIEM-DIRECT-DEVICE="
KEY_MARKER = "PADIEM-DIRECT-KEY="
DONE_MARKER = "PADIEM-DIRECT-DONE=1"
OLD_SHAPE = '& "C:\\ProgramData\\Padiem\\padiem-user-helper.exe" --direct-handoff-key --ttl 600'


def _head(dispatch_id: str) -> str:
    """The first words of the queue's handoff command, written out here as the spec."""
    return ("$d='C:\\ProgramData\\Padiem';$n='helper-direct-result-" + dispatch_id[4:] + ".txt';")


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _queue_module(name: str):
    unique = "mesh_queue_%s_direct_handoff_261220" % name
    module = sys.modules.get(unique)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(unique, QUEUE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[unique] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(unique, None)
        raise
    return module


class _ConversationStub:
    """The conversation store underneath the real queue proxy."""

    def __init__(self):
        self.runs: dict[tuple[str, str], dict] = {}
        self.appended: list[dict] = []
        self.originals: dict[str, bytes] = {}

    async def get_claw_run(self, user_id, run_id):
        return self.runs.get((user_id, run_id))

    async def append_local_task_result(self, **fields):
        self.appended.append(dict(fields))
        return True

    async def store_oracle_mesh_original(self, **fields):
        raw = fields["raw"]
        data = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        self.originals[fields["dispatch_id"]] = data
        return "key/" + fields["message_id"]

    async def store_oracle_mesh_command_result(self, **fields):
        return await self.store_oracle_mesh_original(**fields)


class _Desk:
    def __init__(self, tmp_path):
        self.connection = sqlite3.connect(str(tmp_path / "queue.sqlite3"), isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        _queue_module("schema").apply(self.connection)
        self.queue_app = _queue_module("service").create_app(
            connection=self.connection, legacy_map_lane=False,
            channel_secret=CHANNEL, service_secret=SERVICE,
            pc_device_keys=True, direct_migration=True,
            direct_door_origin="https://door.invalid",
            public_base_url="https://chat.invalid",
            background_jobs_directory=str(tmp_path / "background-jobs"),
            output_directory=str(tmp_path / "outputs"),
        )
        self.client = QueueStoreClient(
            origin="https://queue.invalid", service_secret=SERVICE,
            client_factory=lambda **options: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.queue_app), **options),
        )
        self.pairing = QueueBackedPairingStore(self.client)
        self.conversation = _ConversationStub()
        self.history = QueueForwardingHistoryStore(self.conversation, self.client)
        self.chat_state = SimpleNamespace(
            oracle_mesh_return_source=build_oracle_mesh_return_source(
                [{"account_ref": "acct", "device_id": "dev", "node_ref": NODE,
                  "root_ref": "meshcentral_private_trial", "path_relative": "f.txt",
                  "file_path": "C:\\f.txt"}],
                CHANNEL, routes.EXECUTION_MODE_MESH, None,
            ),
            history_store=self.history,
            pc_device_pairing_store=self.pairing,
        )

    async def linked(self, *, owner=OWNER, node=NODE):
        now = datetime.now(timezone.utc)
        issued = await self.pairing.issue_code(user_id=owner, issued_at=now)
        await self.pairing.complete_claim_from_observation(
            agent_name=issued["install_tag"], mesh_node_id=node, now=now)
        row = self.connection.execute(
            "SELECT link_id FROM pc_device_links WHERE user_id=? AND mesh_node_id=?",
            (owner, node)).fetchone()
        await self.pairing.set_managed(
            link_id=row["link_id"], by_user_id=owner, managed=True, now=now)
        return row["link_id"], issued["install_tag"]

    async def started(self, *, owner=OWNER, node=NODE):
        link_id, device_id = await self.linked(owner=owner, node=node)
        handoff = await self.pairing.start_direct_handoff(
            user_id=owner, link_id=link_id, now=datetime.now(timezone.utc))
        assert handoff is not None
        return handoff, device_id

    def claim(self, dispatch_id, nonce):
        self.connection.execute(
            "UPDATE oracle_mesh_dispatch SET nonce_sha256=? WHERE dispatch_id=?",
            (hashlib.sha256(nonce.encode()).hexdigest(), dispatch_id))

    def handoff(self, handoff_id):
        return self.connection.execute(
            "SELECT * FROM queue_helper_direct_handoffs WHERE handoff_id=?",
            (handoff_id,)).fetchone()

    def dispatch(self, dispatch_id):
        return self.connection.execute(
            "SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?",
            (dispatch_id,)).fetchone()

    async def post_result(self, dispatch_id, nonce, node, output, *,
                          termination="exited", exit_code=0):
        raw = output.encode("utf-8")
        payload = {
            "dispatch_id": dispatch_id, "nonce": nonce, "node_ref": node,
            "termination": termination, "exit_code": exit_code,
            "content_utf8": output, "content_sha256": hashlib.sha256(raw).hexdigest(),
            "content_bytes": len(raw),
        }
        response = await routes.oracle_mesh_read_result(
            Request(payload, self.chat_state, secret=CHANNEL))
        return response.status_code, json.loads(response.body)

    def normal_dispatch(self, *, run_id=RUN, command_text="whoami"):
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM oracle_mesh_dispatch").fetchone()
        suffix = "%032x" % (row["n"] + 1)
        dispatch_id = "dsp_" + suffix
        self.connection.execute(
            "INSERT INTO oracle_mesh_dispatch "
            "(dispatch_id, user_id, run_id, command_id, tool_request_ref, request_id, "
            "revision_ref, evidence_ref, request_fingerprint, account_ref, workspace_ref, "
            "device_id, binding_ref, node_ref, root_ref, path_relative, file_path, kind, "
            "command_text, tool_call_ref, read_only, nonce_sha256, state, expires_at, "
            "created_at, user_mode) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?,?,?,NULL,0,NULL,'pending',"
            "'2099-01-01T00:00:00.000Z','2026-12-20T00:00:00.000Z',0)",
            (dispatch_id, OWNER, run_id, "cmd_" + suffix, "req_" + suffix,
             "req_" + suffix, "rev_" + suffix, "ev_" + suffix,
             hashlib.sha256(dispatch_id.encode()).hexdigest(), "acct_1", "ws_" + suffix,
             "dev_" + suffix[:24], NODE, "C:", "Windows", "C:\\Windows\\win.ini",
             "command", command_text),
        )
        return dispatch_id


@pytest.fixture
def desk(tmp_path):
    instance = _Desk(tmp_path)
    yield instance
    instance.connection.close()


def test_first_round_key_output_is_sealed_through_the_chat_door(desk, caplog):
    caplog.set_level(logging.INFO, logger="app.oracle_mesh_read_return_routes")

    async def run():
        started, device_id = await desk.started()
        first = started["first_dispatch_id"]
        assert desk.dispatch(first)["root_ref"] == "padiem-helper"
        nonce = "a" * 32
        desk.claim(first, nonce)
        pc_key = X25519PrivateKey.generate()
        output = (DEVICE_MARKER + device_id + "\n"
                  + KEY_MARKER + pc_key.public_key().public_bytes_raw().hex() + "\n")
        status, receipt = await desk.post_result(first, nonce, NODE, output)
        assert status == 200, receipt
        assert receipt["ok"] is True and receipt["appended"] is False
        assert "receiptId" in receipt
        row = desk.handoff(started["handoff_id"])
        assert row["stage"] == "sealed" and row["second_dispatch_id"]
        assert desk.dispatch(first)["state"] == "done"
        second = desk.dispatch(row["second_dispatch_id"])
        assert second["state"] == "pending"
        assert second["command_text"].startswith(_head(row["second_dispatch_id"]))
        assert "reason=handoff" in caplog.text
        # The PC resends the same bytes after a lost reply: acknowledged, no second ticket.
        status, again = await desk.post_result(first, nonce, NODE, output)
        assert status == 200 and again["ok"] is True and again["appended"] is False
        assert desk.connection.execute(
            "SELECT COUNT(*) AS n FROM queue_helper_direct_tickets").fetchone()["n"] == 1
    _run(run())


def test_second_round_done_output_reaches_the_queue(desk):
    async def run():
        started, device_id = await desk.started()
        first = started["first_dispatch_id"]
        nonce_one = "b" * 32
        desk.claim(first, nonce_one)
        pc_key = X25519PrivateKey.generate()
        status, receipt = await desk.post_result(
            first, nonce_one, NODE,
            DEVICE_MARKER + device_id + "\n" + KEY_MARKER
            + pc_key.public_key().public_bytes_raw().hex() + "\n")
        assert status == 200, receipt
        second_id = desk.handoff(started["handoff_id"])["second_dispatch_id"]
        nonce_two = "c" * 32
        desk.claim(second_id, nonce_two)
        status, receipt = await desk.post_result(second_id, nonce_two, NODE, DONE_MARKER + "\n")
        assert status == 200, receipt
        assert receipt["ok"] is True and receipt["appended"] is False
        assert desk.handoff(started["handoff_id"])["stage"] == "done"
        assert desk.dispatch(second_id)["state"] == "done"
        assert desk.connection.execute(
            "SELECT COUNT(*) AS n FROM queue_helper_direct_tickets").fetchone()["n"] == 1
    _run(run())


def test_another_links_dispatch_is_refused_and_acknowledged(desk):
    async def run():
        own, own_device = await desk.started()
        other, _other_device = await desk.started(owner=OTHER, node=OTHER_NODE)
        first = other["first_dispatch_id"]
        nonce = "d" * 32
        desk.claim(first, nonce)
        status, receipt = await desk.post_result(
            first, nonce, OTHER_NODE,
            DEVICE_MARKER + own_device + "\n" + KEY_MARKER + "e" * 64 + "\n")
        assert status == 200, receipt
        assert receipt["ok"] is True and receipt["appended"] is False
        assert desk.handoff(other["handoff_id"])["stage"] == "failed"
        assert desk.handoff(own["handoff_id"])["stage"] == "key"
        assert desk.connection.execute(
            "SELECT COUNT(*) AS n FROM queue_helper_direct_tickets").fetchone()["n"] == 0
    _run(run())


def test_a_result_from_another_node_is_rejected(desk):
    async def run():
        started, device_id = await desk.started()
        first = started["first_dispatch_id"]
        nonce = "e" * 32
        desk.claim(first, nonce)
        status, body = await desk.post_result(
            first, nonce, OTHER_NODE,
            DEVICE_MARKER + device_id + "\n" + KEY_MARKER + "f" * 64 + "\n")
        assert status == 409, body
        assert body["error"]["code"] == "oracle_mesh_dispatch_rejected"
        assert desk.handoff(started["handoff_id"])["stage"] == "key"
        assert desk.dispatch(first)["state"] == "pending"
    _run(run())


def test_an_expired_handoff_is_refused_and_acknowledged(desk):
    async def run():
        started, device_id = await desk.started()
        desk.connection.execute(
            "UPDATE queue_helper_direct_handoffs SET expires_at=? WHERE handoff_id=?",
            ("2020-01-01T00:00:00.000Z", started["handoff_id"]))
        first = started["first_dispatch_id"]
        nonce = "f" * 32
        desk.claim(first, nonce)
        status, receipt = await desk.post_result(
            first, nonce, NODE,
            DEVICE_MARKER + device_id + "\n" + KEY_MARKER + "1" * 64 + "\n")
        assert status == 200, receipt
        assert receipt["ok"] is True and receipt["appended"] is False
        assert desk.handoff(started["handoff_id"])["stage"] == "failed"
        assert desk.connection.execute(
            "SELECT COUNT(*) AS n FROM queue_helper_direct_tickets").fetchone()["n"] == 0
    _run(run())


def test_a_handoff_result_without_markers_is_acknowledged_not_503(desk):
    async def run():
        started, _device_id = await desk.started()
        first = started["first_dispatch_id"]
        nonce = "2" * 32
        desk.claim(first, nonce)
        status, receipt = await desk.post_result(
            first, nonce, NODE, "", termination="no_exit_code", exit_code=None)
        assert status == 200, receipt
        assert receipt["ok"] is True and receipt["appended"] is False
        assert desk.handoff(started["handoff_id"])["stage"] == "failed"
    _run(run())


def test_a_normal_result_with_no_run_is_acknowledged_not_503(desk, caplog):
    caplog.set_level(logging.INFO, logger="app.oracle_mesh_read_return_routes")

    async def run():
        dispatch_id = desk.normal_dispatch()
        nonce = "3" * 32
        desk.claim(dispatch_id, nonce)
        status, receipt = await desk.post_result(dispatch_id, nonce, NODE, "limone\n")
        assert status == 200, receipt
        assert receipt["ok"] is True and receipt["appended"] is False
        assert desk.dispatch(dispatch_id)["state"] == "done"
        assert "reason=run_missing" in caplog.text
    _run(run())


def test_a_normal_conversation_result_is_unchanged(desk):
    async def run():
        desk.conversation.runs[(OWNER, RUN)] = {
            "run_id": RUN, "conversation_id": CONVERSATION,
            "workspace_id": "tenant-ws-1", "status": "waiting",
        }
        dispatch_id = desk.normal_dispatch()
        nonce = "4" * 32
        desk.claim(dispatch_id, nonce)
        status, receipt = await desk.post_result(
            dispatch_id, nonce, NODE,
            "PADIEM-DIRECT-DEVICE=pd-471759fc\nPADIEM-DIRECT-KEY=" + "5" * 64 + "\n")
        assert status == 200, receipt
        assert receipt["ok"] is True and receipt["appended"] is True
        assert desk.dispatch(dispatch_id)["state"] == "done"
        assert len(desk.conversation.appended) == 1
        assert desk.connection.execute(
            "SELECT COUNT(*) AS n FROM queue_helper_direct_handoffs").fetchone()["n"] == 0
    _run(run())


def _dispatch_row(dispatch_id, *, command, root_ref="padiem-helper", kind="command", node=NODE):
    return {"dispatch_id": dispatch_id, "command_text": command, "root_ref": root_ref,
            "kind": kind, "node_ref": node}


def test_only_the_new_command_shape_with_its_own_dispatch_id_is_a_handoff():
    own = "dsp_" + "ab" * 16
    other = "dsp_" + "cd" * 16
    new_shape = _head(own) + "$r=Join-Path $d $n;$p=Start-Process -FilePath (Join-Path $d 'x') -Wait"
    is_handoff = result_routes._is_direct_handoff_dispatch
    assert is_handoff(_dispatch_row(own, command=new_shape)) is True
    # The old shape, another dispatch's command and anything that merely mentions the words are not.
    assert not is_handoff(_dispatch_row(own, command=OLD_SHAPE))
    assert not is_handoff(_dispatch_row(own, command=_head(other) + "$r=Join-Path $d $n;"))
    assert not is_handoff(_dispatch_row(own, command="whoami; " + new_shape))
    assert not is_handoff(_dispatch_row(own, command=new_shape.replace("Padiem", "Elsewhere")))
    assert not is_handoff(_dispatch_row(own, command="whoami"))
    # The queue's own markers still decide: the helper root, a command, a node.
    assert not is_handoff(_dispatch_row(own, command=new_shape, root_ref="C:"))
    assert not is_handoff(_dispatch_row(own, command=new_shape, kind="file_read"))
    assert not is_handoff(_dispatch_row(own, command=new_shape, node=None))
    assert not is_handoff({**_dispatch_row(own, command=new_shape), "command_text": None})
    # A dispatch id the queue could not have made names nothing.
    for bad in ("", "dsp_", "dsp_" + "AB" * 16, "dsp_" + "ab" * 15, None, 7):
        assert not is_handoff(_dispatch_row(bad, command=new_shape))


def test_the_queue_builds_the_same_head_the_chat_door_recognises():
    queue = _queue_module("pc_direct_handoff")
    for dispatch_id in ("dsp_" + "01" * 16, "dsp_" + "fe" * 16, "dsp_" + "0123456789abcdef" * 2):
        assert queue.command_head(dispatch_id) == _head(dispatch_id)
        assert queue.step_one_command(dispatch_id).startswith(
            result_routes._direct_handoff_command_head(dispatch_id))
        row = _dispatch_row(dispatch_id, command=queue.step_two_command("QUJD", dispatch_id))
        assert result_routes._is_direct_handoff_dispatch(row) is True


def test_a_stored_command_of_the_old_shape_does_not_seal_the_handoff(desk):
    async def run():
        started, device_id = await desk.started()
        first = started["first_dispatch_id"]
        desk.connection.execute(
            "UPDATE oracle_mesh_dispatch SET command_text=? WHERE dispatch_id=?", (OLD_SHAPE, first))
        nonce = "6" * 32
        desk.claim(first, nonce)
        status, receipt = await desk.post_result(
            first, nonce, NODE,
            DEVICE_MARKER + device_id + "\n" + KEY_MARKER + "7" * 64 + "\n")
        assert status == 200, receipt
        # Not recognised as a handoff round, so nothing is sealed or sent; the queue closes the
        # attempt that was waiting on this dispatch instead of leaving it open.
        row = desk.handoff(started["handoff_id"])
        assert row["stage"] == "failed" and row["second_dispatch_id"] is None
        assert desk.connection.execute(
            "SELECT COUNT(*) AS n FROM queue_helper_direct_tickets").fetchone()["n"] == 0
    _run(run())


def test_another_dispatchs_command_text_does_not_seal_the_handoff(desk):
    async def run():
        own, own_device = await desk.started()
        other, _other_device = await desk.started(owner=OTHER, node=OTHER_NODE)
        first = own["first_dispatch_id"]
        borrowed = desk.dispatch(other["first_dispatch_id"])["command_text"]
        desk.connection.execute(
            "UPDATE oracle_mesh_dispatch SET command_text=? WHERE dispatch_id=?", (borrowed, first))
        nonce = "8" * 32
        desk.claim(first, nonce)
        status, receipt = await desk.post_result(
            first, nonce, NODE,
            DEVICE_MARKER + own_device + "\n" + KEY_MARKER + "9" * 64 + "\n")
        assert status == 200, receipt
        row = desk.handoff(own["handoff_id"])
        assert row["stage"] == "failed" and row["second_dispatch_id"] is None
        assert desk.handoff(other["handoff_id"])["stage"] == "key"  # the other attempt is untouched
        assert desk.connection.execute(
            "SELECT COUNT(*) AS n FROM queue_helper_direct_tickets").fetchone()["n"] == 0
    _run(run())


def test_the_result_the_new_command_prints_seals_the_ticket_and_its_exit_code_is_kept(desk):
    async def run():
        started, device_id = await desk.started()
        first = started["first_dispatch_id"]
        stored = desk.dispatch(first)["command_text"]
        assert stored.startswith(_head(first)) and "-Wait" in stored and "-WindowStyle Hidden" in stored
        nonce = "1" * 32
        desk.claim(first, nonce)
        pc_key = X25519PrivateKey.generate()
        status, receipt = await desk.post_result(
            first, nonce, NODE,
            DEVICE_MARKER + device_id + "\r\n" + KEY_MARKER
            + pc_key.public_key().public_bytes_raw().hex() + "\r\n", exit_code=0)
        assert status == 200, receipt
        row = desk.handoff(started["handoff_id"])
        assert row["stage"] == "sealed"
        second = desk.dispatch(row["second_dispatch_id"])
        assert second["command_text"].startswith(_head(row["second_dispatch_id"]))
        assert desk.connection.execute(
            "SELECT exit_code, termination FROM oracle_mesh_result_attempts WHERE dispatch_id=?",
            (first,)).fetchone()["exit_code"] == 0
    _run(run())
