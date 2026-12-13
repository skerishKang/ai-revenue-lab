"""#9124 - a PC helper reports one job itself, and the executor reads it without the console.

The real pieces, driven together over HTTP: the Chat door, the queue's store door, the
inbox on a SQLite file, the claim poll and the executor's two reads. The helper's side
of the wire (headers, proof, body) is written out here on its own, so a change to the
contract fails this file instead of following it. No import from another test module;
every await is bounded.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import time

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE = Path(__file__).resolve().parents[1]
CHAT = QUEUE.parents[1] / "apps" / "padiem-chat"
for _root in (CHAT, QUEUE):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

import schema  # noqa: E402
from helper_inbox_routes import HELPER_INBOX_OUTPUT_PATH, HELPER_INBOX_PATH  # noqa: E402
from pc_helper_report_store import PcHelperReportStore  # noqa: E402
from service import create_app  # noqa: E402

from app.app_factory_routes_mesh import register_oracle_mesh_routes  # noqa: E402
from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from app.oracle_mesh_contract import (  # noqa: E402
    ORACLE_MESH_CHANNEL_HEADER, ORACLE_MESH_READ_CANCEL_POLL_PATH, ORACLE_MESH_READ_POLL_PATH,
)
from app.oracle_mesh_helper_report import (  # noqa: E402
    BODY_BYTES, DISPATCH_HEADER, HELPER_REPORT_PATH, PIECE_BYTES, POLL_OPT_IN_HEADER,
    PROOF_HEADER, SEQ_HEADER, oracle_mesh_helper_report,
)
from app.queue_store_proxy import QueueStoreClient  # noqa: E402

CHANNEL = "fixture-mesh-channel-proof-9124"
SERVICE = "fixture-queue-service-proof-9124"
BASE = "https://chat.example.invalid"
OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
OWNERSHIP = [{"account_ref": "acct-1", "device_id": "device-1", "node_ref": "node-1",
              "root_ref": "C:", "path_relative": "p.txt", "file_path": "C:/p.txt",
              "command_exec": True}]
MATERIAL = json.dumps({"shell": "powershell", "command": "whoami", "cwd": None,
                       "timeout_seconds": 30, "distro": None})
NOT_FOUND = {"ok": False, "error": {"code": "not_found"}}
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 30))


def _moment(seconds=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def _dispatch_id(number):
    return "dsp_" + format(number, "032x")


class Lane:
    """One queue and the Chat door in front of it, as the two hosts are wired."""

    def __init__(self, tmp_path, db, **switches):
        self.db = db
        self.queue = create_app(
            connection=db, channel_secret=CHANNEL, ownership_map=json.dumps(OWNERSHIP),
            service_secret=SERVICE, output_directory=str(tmp_path / "outputs"), **switches)
        self.store = self.queue.state.pc_helper_report_store
        self.chat = Starlette(routes=[
            Route(HELPER_REPORT_PATH, oracle_mesh_helper_report, methods=["POST"])])
        self.chat.state.oracle_mesh_return_source = self.queue.state.oracle_mesh_return_source
        self.chat.state.queue_client = QueueStoreClient(
            origin="https://queue.invalid", service_secret=SERVICE,
            client_factory=lambda **options: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.queue), **options))

    def post(self, app, path, **request):
        async def send():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://fixture.invalid") as client:
                return await client.post(path, **request)
        return _run(send())

    def stage(self, number, *, user_mode=1, owner=OWNER):
        """One command waiting for a claim, on a PC of its own."""
        name = str(number)
        self.db.execute(
            "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
            "tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, "
            "account_ref, workspace_ref, device_id, binding_ref, node_ref, root_ref, "
            "path_relative, file_path, kind, command_text, state, expires_at, created_at, "
            "user_mode) VALUES (" + ",".join("?" * 23) + ")",
            (_dispatch_id(number), owner, "run-" + name, "cmd-" + name, "tool-" + name,
             "req-" + name, "rev-" + name, "evid-" + name, "fp-" + name, "acct-" + name,
             "ws-1", "device-" + name, "bind-" + name, "node-" + name, "C:", "p.txt",
             "C:/p.txt", "command", MATERIAL, "pending", _moment(600), _moment(), user_mode))
        return _dispatch_id(number)

    def claim(self, *, asks=True):
        """The executor's poll; `asks` is the header that requests a report key."""
        headers = {ORACLE_MESH_CHANNEL_HEADER: CHANNEL}
        if asks:
            headers[POLL_OPT_IN_HEADER] = "1"
        response = self.post(self.queue, ORACLE_MESH_READ_POLL_PATH, headers=headers, json={})
        assert response.status_code == 200, response.text
        return response.json()["dispatch"]

    def job(self, number, **staged):
        self.stage(number, **staged)
        claimed = self.claim()
        assert claimed["dispatch_id"] == _dispatch_id(number)
        return claimed

    def report(self, job, seq, body=None, *, key=None, raw=None, proof=None, headers=None):
        """What the helper sends: the body, and a proof over its job, sequence and digest."""
        if raw is None:
            raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
        claim = "mesh-helper-report:v1\n%s\n%s\n%s" % (
            job["dispatch_id"], seq, hashlib.sha256(raw).hexdigest())
        signed = hmac.new((key or job["helper_report_key"]).encode("ascii"),
                          claim.encode("utf-8"), hashlib.sha256).hexdigest()
        wire = {DISPATCH_HEADER: job["dispatch_id"], SEQ_HEADER: str(seq),
                PROOF_HEADER: proof or signed, "content-type": "application/json"}
        wire.update(headers or {})
        response = self.post(self.chat, HELPER_REPORT_PATH, headers=wire, content=raw)
        return response.status_code, response.json()

    def inbox(self, dispatch_id, *, secret=CHANNEL, **body):
        headers = {ORACLE_MESH_CHANNEL_HEADER: secret} if secret else {}
        response = self.post(self.queue, HELPER_INBOX_PATH, headers=headers,
                             json={"dispatch_id": dispatch_id, **body})
        return response.status_code, response.json()

    def output(self, dispatch_id, stream, offset=0):
        response = self.post(self.queue, HELPER_INBOX_OUTPUT_PATH,
                             headers={ORACLE_MESH_CHANNEL_HEADER: CHANNEL},
                             json={"dispatch_id": dispatch_id, "stream": stream, "offset": offset})
        return response.status_code, response.content

    def files(self):
        return sorted(path.name for path in self.store.directory.glob("*")) \
            if self.store.directory.is_dir() else []

    def record_result(self, dispatch_id, *, kind="result"):
        """Chat closed this job's receipt: the result (or only a stop note) is stored."""
        self.db.execute(
            "INSERT INTO oracle_mesh_result_attempts (dispatch_id, nonce_sha256, receipt_kind, "
            "user_id, run_id, command_id, revision_ref, account_ref, workspace_ref, device_id, "
            "node_ref, root_ref, kind, finished_at) SELECT dispatch_id, nonce_sha256, ?, user_id, "
            "run_id, command_id, revision_ref, account_ref, workspace_ref, device_id, node_ref, "
            "root_ref, kind, ? FROM oracle_mesh_dispatch WHERE dispatch_id=?",
            (kind, _moment(), dispatch_id))


def _piece(kind, data):
    return {"kind": kind, "data": base64.b64encode(data).decode("ascii")}


def _final(stdout=b"", stderr=b"", *, status="ok", exit_code=0):
    return {"kind": "final", "status": status, "exit_code": exit_code,
            "stdout_bytes": len(stdout), "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
            "stderr_bytes": len(stderr), "stderr_sha256": hashlib.sha256(stderr).hexdigest()}


@pytest.fixture
def database(tmp_path):
    with closing(connect(str(tmp_path / "queue.db"))) as db:
        schema.apply(db)
        yield db


@pytest.fixture
def lane(tmp_path, database):
    return Lane(tmp_path, database, public_base_url=BASE, helper_report=True)


def test_a_claim_hands_out_a_report_key_only_when_asked_and_switched_on(tmp_path, database):
    on = Lane(tmp_path, database, public_base_url=BASE, helper_report=True)
    asked = on.job(1)
    assert asked["helper_report_url"] == BASE + "/api/claw/connector/mesh-reads/helper-report"
    assert asked["helper_report_key"] == hmac.new(
        CHANNEL.encode(), b"mesh-helper-report:v1:" + asked["dispatch_id"].encode(),
        hashlib.sha256).hexdigest()
    assert "cancel_poll_url" not in asked and "cancel_token" not in asked

    on.stage(2)
    not_asked = on.claim(asks=False)
    on.stage(3, user_mode=0)
    system_job = on.claim()
    for claimed in (not_asked, system_job):
        assert not [name for name in claimed if name.startswith("helper_report")]

    off = Lane(tmp_path, database)
    assert not [name for name in off.job(4) if name.startswith("helper_report")]
    paths = {route.path for route in off.queue.routes}
    assert HELPER_INBOX_PATH not in paths and HELPER_INBOX_OUTPUT_PATH not in paths
    # A key from when the lane was on opens nothing once it is off.
    assert off.report(asked, 1, {"kind": "started"}) == (404, NOT_FOUND)
    assert off.files() == []


def test_the_cancel_read_has_a_switch_of_its_own(tmp_path, database):
    cancel_only = Lane(tmp_path, database, public_base_url=BASE, cancel_poll=True)
    claimed = cancel_only.job(1)
    assert claimed["cancel_poll_url"] == BASE + ORACLE_MESH_READ_CANCEL_POLL_PATH
    assert len(claimed["cancel_token"]) == 64
    assert not [name for name in claimed if name.startswith("helper_report")]

    neither = Lane(tmp_path, database, public_base_url=BASE)
    claimed = neither.job(2)
    assert "cancel_poll_url" not in claimed and "cancel_token" not in claimed
    settings = neither.queue.state.settings
    # The address alone changes nothing, and the queue still names no public base of
    # its own, which is what the large-command callback reads.
    assert (settings.cancel_poll_base_url, settings.helper_report_base_url) == ("", "")
    assert not hasattr(settings, "public_base_url")


@pytest.mark.parametrize("address", [None, "", "http://chat.example.invalid",
                                     "https://chat.example.invalid/elsewhere",
                                     "https://user@chat.example.invalid"])
@pytest.mark.parametrize("switch", ["helper_report", "cancel_poll"])
def test_a_switch_refuses_to_start_on_an_address_that_is_not_a_bare_https_origin(
        tmp_path, database, switch, address):
    with pytest.raises(ValueError, match="MESH_QUEUE_PUBLIC_BASE_URL"):
        Lane(tmp_path, database, public_base_url=address, **{switch: True})


def test_reports_arrive_in_order_and_the_executor_reads_them_without_the_console(lane):
    job = lane.job(1)
    first, second, errors = os.urandom(PIECE_BYTES), b"tail\n", b"warning\n"
    assert lane.inbox(job["dispatch_id"]) == (200, {"ok": True, "next_seq": 1, "final": None,
                                                     "refused": None})
    sent = [{"kind": "started"}, _piece("stdout", first), _piece("stderr", errors),
            {"kind": "running"}, _piece("stdout", second),
            _final(first + second, errors, exit_code=3)]
    for seq, body in enumerate(sent, start=1):
        assert lane.report(job, seq, body) == (
            200, {"ok": True, "received": "accepted", "next_seq": seq + 1, "released": False})

    status, view = lane.inbox(job["dispatch_id"])
    assert status == 200
    assert (view["next_seq"], view["last_kind"], view["refused"]) == (7, "final", None)
    assert (view["stdout_bytes"], view["stderr_bytes"]) == (len(first) + len(second), len(errors))
    assert view["final"] == {key: value for key, value in sent[-1].items() if key != "kind"}
    assert view["first_at"] <= view["last_at"]

    # Read in the pieces the route gives, from wherever the last one ended.
    whole, offset = b"", 0
    while True:
        status, data = lane.output(job["dispatch_id"], "stdout", offset)
        assert status == 200
        if not data:
            break
        whole, offset = whole + data, offset + len(data)
    assert whole == first + second
    assert lane.output(job["dispatch_id"], "stdout", len(first)) == (200, second)
    assert lane.output(job["dispatch_id"], "stderr") == (200, errors)
    assert lane.output(job["dispatch_id"], "stdout", len(whole) + 1)[0] == 404


def test_a_wrong_proof_or_another_jobs_key_gets_one_fixed_answer_and_stores_nothing(lane):
    job, other = lane.job(1), lane.job(2)
    body = {"kind": "started"}
    raw = json.dumps(body, separators=(",", ":")).encode()
    refusals = [
        lane.report(job, 1, body, key="0" * 64),
        lane.report(job, 1, body, key=other["helper_report_key"]),
        lane.report(job, 1, body, key=CHANNEL),
        lane.report(job, 1, body, proof="f" * 64),
        lane.report(job, 1, body, proof="not-a-proof"),
        # A proof made for sequence 1 presented as sequence 2, and for another body.
        lane.report(job, 1, body, headers={SEQ_HEADER: "2"}),
        lane.report(job, 1, raw=raw, proof=hmac.new(
            job["helper_report_key"].encode(), b"mesh-helper-report:v1\n" + job["dispatch_id"].encode()
            + b"\n1\n" + hashlib.sha256(b'{"kind":"running"}').hexdigest().encode(),
            hashlib.sha256).hexdigest()),
        lane.report(job, 1, body, headers={DISPATCH_HEADER: other["dispatch_id"]}),
        lane.report(job, 1, body, headers={DISPATCH_HEADER: "../" + job["dispatch_id"]}),
        lane.report(job, 1, body, headers={SEQ_HEADER: "0"}),
        # A job that never existed answers exactly like a job that does.
        lane.report({"dispatch_id": _dispatch_id(99), "helper_report_key": "1" * 64}, 1, body),
    ]
    assert refusals == [(404, NOT_FOUND)] * len(refusals)
    for claimed in (job, other):
        assert lane.inbox(claimed["dispatch_id"])[1]["next_seq"] == 1
    assert lane.files() == []
    assert lane.db.execute("SELECT COUNT(*) FROM queue_helper_report_inbox").fetchone()[0] == 0


def test_a_resend_is_taken_once_and_a_different_body_under_the_same_sequence_is_refused(lane):
    job = lane.job(1)
    lane.report(job, 1, {"kind": "started"})
    assert lane.report(job, 2, _piece("stdout", b"abc"))[1]["next_seq"] == 3
    again = lane.report(job, 2, _piece("stdout", b"abc"))
    assert again == (200, {"ok": True, "received": "duplicate", "next_seq": 3, "released": False})
    changed = lane.report(job, 2, _piece("stdout", b"xyz"))
    assert changed == (409, {"ok": False, "error": {"code": "helper_report_conflict"}, "next_seq": 3})
    ahead = lane.report(job, 5, {"kind": "running"})
    assert ahead == (409, {"ok": False, "error": {"code": "helper_report_out_of_order"}, "next_seq": 3})
    # Before the newest one only the order is known: answered as received, nothing added.
    assert lane.report(job, 1, {"kind": "running"})[1]["received"] == "duplicate"
    assert lane.inbox(job["dispatch_id"])[1]["stdout_bytes"] == 3
    assert lane.output(job["dispatch_id"], "stdout") == (200, b"abc")


def test_a_replaced_or_future_attempt_is_refused_without_touching_the_current_output(lane):
    job = lane.job(1)
    moment = _moment()
    lane.db.execute(
        "INSERT INTO pc_device_links (link_id, user_id, mesh_node_id, label, state, roots_json, "
        "pairing_code_id, created_at, updated_at, revoked_at) "
        "VALUES (?,?,?,NULL,'active','[]',NULL,?,?,NULL)",
        ("pclink_" + "d" * 32, OWNER, "node-fixture-1", moment, moment))
    lane.db.execute(
        "INSERT INTO queue_helper_jobs (dispatch_id, link_id, mesh_node_id, state, attempt, "
        "nonce_sha256, lease_until, assigned_at, taken_at) VALUES (?,?,?,'leased',2,?,?,?,?)",
        (job["dispatch_id"], "pclink_" + "d" * 32, "node-fixture-1", "a" * 64,
         _moment(600), moment, moment))
    assert lane.report(job, 1, {**_piece("stdout", b"new"), "attempt": 2})[0] == 200
    refused = (409, {"ok": False, "error": {"code": "helper_report_stale_attempt"}, "next_seq": 2})
    for attempt in (1, 3):
        assert lane.report(job, 2, {**_piece("stdout", b"other"), "attempt": attempt}) == refused
        assert lane.inbox(job["dispatch_id"])[1]["attempt"] == 2
        assert lane.output(job["dispatch_id"], "stdout") == (200, b"new")


def test_bytes_left_by_an_attempt_that_never_reached_its_row_are_not_doubled(lane):
    job = lane.job(1)
    lane.report(job, 1, _piece("stdout", b"kept"))
    path = lane.store.directory / (job["dispatch_id"] + ".stdout")
    with open(path, "ab") as stream:
        stream.write(b"half-written")
    assert lane.report(job, 2, _piece("stdout", b"-next"))[0] == 200
    assert path.read_bytes() == b"kept-next"
    assert lane.report(job, 3, _final(b"kept-next"))[1]["received"] == "accepted"


def test_the_end_is_taken_only_when_both_streams_are_whole(lane):
    job = lane.job(1)
    lane.report(job, 1, _piece("stdout", b"abc"))
    short = lane.report(job, 2, _final(b"abcd"))
    wrong = lane.report(job, 2, {**_final(b"abc"), "stdout_sha256": EMPTY_SHA256})
    refused = (409, {"ok": False, "error": {"code": "helper_report_output_mismatch"}, "next_seq": 2})
    assert (short, wrong) == (refused, refused)
    view = lane.inbox(job["dispatch_id"])[1]
    assert (view["final"], view["refused"], view["next_seq"]) == (None, "output_mismatch", 2)

    assert lane.report(job, 2, _final(b"abc"))[1]["received"] == "accepted"
    view = lane.inbox(job["dispatch_id"])[1]
    assert view["final"]["stdout_bytes"] == 3
    # Once the lane refused something for a job, that stays said: the executor reads
    # such a job over the console.
    assert view["refused"] == "output_mismatch"
    closed = lane.report(job, 3, {"kind": "running"})
    assert closed == (409, {"ok": False, "error": {"code": "helper_report_closed"}, "next_seq": 3})


def test_released_is_said_only_once_the_result_is_recorded(lane):
    job = lane.job(1)
    lane.report(job, 1, _piece("stdout", b"out"))
    lane.report(job, 2, _final(b"out"))
    waiting = (200, {"ok": True, "received": "duplicate", "next_seq": 3, "released": False})
    assert lane.report(job, 2, _final(b"out")) == waiting

    # The lease ran out and the job was closed as unanswered: its result can still be
    # recorded late, so the helper must keep its copy.
    lane.db.execute("UPDATE oracle_mesh_dispatch SET state='failed', termination='no_reply' "
                    "WHERE dispatch_id=?", (job["dispatch_id"],))
    assert lane.report(job, 2, _final(b"out")) == waiting
    # A stored stop note is not the result either.
    lane.record_result(job["dispatch_id"], kind="cancel_ack")
    assert lane.report(job, 2, _final(b"out")) == waiting
    assert lane.files() == [job["dispatch_id"] + ".stdout"]

    lane.record_result(job["dispatch_id"])
    assert lane.report(job, 2, _final(b"out")) == (200, {"ok": True, "released": True})
    assert lane.files() == []
    assert lane.db.execute("SELECT COUNT(*) FROM queue_helper_report_inbox").fetchone()[0] == 0

    gone = lane.job(2)
    lane.report(gone, 1, {"kind": "started"})
    lane.db.execute("DELETE FROM oracle_mesh_dispatch WHERE dispatch_id=?", (gone["dispatch_id"],))
    assert lane.report(gone, 2, {"kind": "running"}) == (200, {"ok": True, "released": True})


def test_an_oversized_body_is_refused_before_its_proof_and_a_piece_has_one_size(lane):
    job = lane.job(1)
    too_long = b" " * (BODY_BYTES + 1)
    assert lane.report(job, 1, raw=too_long, proof="0" * 64) == (
        413, {"ok": False, "error": {"code": "helper_report_too_large"}})
    invalid = (400, {"ok": False, "error": {"code": "helper_report_invalid"}})
    assert lane.report(job, 1, _piece("stdout", b"x" * (PIECE_BYTES + 1))) == invalid
    for body in ({"kind": "stdout", "data": ""}, {"kind": "stdout", "data": "not base64!"},
                 {"kind": "started", "extra": 1}, {"kind": "confirm"}, ["started"],
                 {**_final(), "exit_code": None}, {**_final(), "stdout_bytes": -1},
                 {**_final(), "status": "lost"}, {**_final(), "exit_code": True}):
        assert lane.report(job, 1, body) == invalid
    assert lane.inbox(job["dispatch_id"])[1]["next_seq"] == 1
    assert lane.report(job, 1, {**_final(), "status": "cancelled", "exit_code": None})[0] == 200


def test_a_job_past_its_disk_guard_is_refused_whole_and_left_to_the_console(tmp_path, database):
    lane = Lane(tmp_path, database, public_base_url=BASE, helper_report=True,
                helper_report_job_bytes=10)
    job = lane.job(1)
    assert lane.report(job, 1, _piece("stdout", b"12345678"))[0] == 200
    over = lane.report(job, 2, _piece("stderr", b"abc"))
    assert over == (413, {"ok": False, "error": {"code": "helper_report_job_too_large"}, "next_seq": 2})
    view = lane.inbox(job["dispatch_id"])[1]
    assert (view["refused"], view["stdout_bytes"], view["stderr_bytes"]) == ("too_large", 8, 0)
    assert lane.files() == [job["dispatch_id"] + ".stdout"]


def test_the_inbox_reads_take_the_channel_secret_and_only_the_queue_serves_them(lane):
    job = lane.job(1)
    for secret in (None, "wrong-" + CHANNEL, job["helper_report_key"]):
        assert lane.inbox(job["dispatch_id"], secret=secret)[0] == 403
    assert lane.inbox("dsp_not-a-dispatch")[0] == 404
    assert lane.inbox(job["dispatch_id"], after_seq=-1)[0] == 400

    chat_routes = [Route("/", lambda request: None)]
    register_oracle_mesh_routes(chat_routes, object())
    chat_paths = {route.path for route in chat_routes}
    queue_paths = {route.path for route in lane.queue.routes}
    assert HELPER_REPORT_PATH in chat_paths and HELPER_REPORT_PATH not in queue_paths
    assert {HELPER_INBOX_PATH, HELPER_INBOX_OUTPUT_PATH} <= queue_paths
    assert not {HELPER_INBOX_PATH, HELPER_INBOX_OUTPUT_PATH} & chat_paths


def test_a_held_read_answers_as_soon_as_a_report_lands(lane):
    job = lane.job(1)
    lane.report(job, 1, {"kind": "started"})

    async def scenario():
        transport = httpx.ASGITransport(app=lane.queue)
        async with httpx.AsyncClient(transport=transport, base_url="https://fixture.invalid") as client:
            started = time.monotonic()
            held = asyncio.create_task(client.post(
                HELPER_INBOX_PATH, json={"dispatch_id": job["dispatch_id"], "after_seq": 1},
                headers={ORACLE_MESH_CHANNEL_HEADER: CHANNEL, "x-oracle-mesh-wait": "5"}))
            await asyncio.sleep(0.5)
            assert not held.done()
            outcome = await lane.store.accept_helper_report(
                dispatch_id=job["dispatch_id"], seq=2, body_sha256=EMPTY_SHA256, kind="running")
            assert outcome == {"outcome": "accepted", "next_seq": 3}
            answer = await held
            return answer.json(), time.monotonic() - started

    view, elapsed = _run(scenario())
    assert (view["next_seq"], view["last_kind"]) == (3, "running")
    assert elapsed < 4, "the read was held to its end instead of answering the report"
    # With nothing new and no hold asked for, the answer is immediate.
    started = time.monotonic()
    assert lane.inbox(job["dispatch_id"], after_seq=2)[1]["next_seq"] == 3
    assert time.monotonic() - started < 4


def test_deleting_an_account_removes_what_its_jobs_reported_and_nothing_else(lane):
    mine, theirs = lane.job(1), lane.job(2, owner=OTHER)
    for job in (mine, theirs):
        lane.report(job, 1, _piece("stdout", b"private"))
    assert lane.queue.state.pc_device_pairing_store.helper_report_store is lane.store
    _run(lane.store.delete_account(OWNER))
    assert lane.files() == [theirs["dispatch_id"] + ".stdout"]
    assert [row[0] for row in lane.db.execute(
        "SELECT dispatch_id FROM queue_helper_report_inbox")] == [theirs["dispatch_id"]]


def test_a_quiet_inbox_leaves_the_disk_after_a_day_and_a_live_one_stays(tmp_path, database):
    clock = [datetime.now(timezone.utc)]
    lane = Lane(tmp_path, database, public_base_url=BASE, helper_report=True)
    store = PcHelperReportStore(lane.store.directory, db=SqliteD1(database), enabled=True,
                                now=lambda: clock[0])
    quiet, live, recorded = (lane.job(number)["dispatch_id"] for number in (1, 2, 3))

    def accept(dispatch_id, seq, data):
        return _run(store.accept_helper_report(
            dispatch_id=dispatch_id, seq=seq, body_sha256=EMPTY_SHA256, kind="stdout",
            data=base64.b64encode(data).decode("ascii")))

    for dispatch_id in (quiet, live, recorded):
        accept(dispatch_id, 1, b"first")
    orphan = store.directory / (_dispatch_id(9) + ".stderr")
    orphan.write_bytes(b"no row ever landed")
    unrelated = store.directory / "notes.txt"
    unrelated.write_bytes(b"not ours")
    lane.record_result(recorded)

    clock[0] += timedelta(hours=23)
    accept(live, 2, b"second")
    _run(store.prune(force=True))
    assert not (store.directory / (recorded + ".stdout")).exists()
    assert (store.directory / (quiet + ".stdout")).exists() and orphan.exists()

    clock[0] += timedelta(hours=2)
    # The live job wrote an hour ago by this clock, but its file is a day old on disk.
    for path in store.directory.glob("dsp_*"):
        os.utime(path, (time.time() - 26 * 3600,) * 2)
    _run(store.prune(force=True))
    assert sorted(path.name for path in store.directory.iterdir()) == [live + ".stdout", "notes.txt"]
    assert [row[0] for row in database.execute(
        "SELECT dispatch_id FROM queue_helper_report_inbox")] == [live]
    assert _run(store.read_helper_output(dispatch_id=live, stream="stdout", offset=0)) == b"firstsecond"


def test_the_claim_poll_clears_what_is_left_even_with_the_lane_off_and_never_fails_on_it(
        tmp_path, database):
    on = Lane(tmp_path, database, public_base_url=BASE, helper_report=True)
    done, running = on.job(1), on.job(2)
    for job in (done, running):
        on.report(job, 1, _piece("stdout", b"left behind"))
    on.record_result(done["dispatch_id"])

    off = Lane(tmp_path, database)
    assert off.files() == sorted(job["dispatch_id"] + ".stdout" for job in (done, running))
    off.stage(3)
    assert off.claim()["dispatch_id"] == _dispatch_id(3)
    # The recorded job's output is gone; the running one's is kept for its day.
    assert off.files() == [running["dispatch_id"] + ".stdout"]

    async def broken(**_):
        raise RuntimeError("cleanup could not run")

    off.store.prune = broken
    off.stage(4)
    assert off.claim()["dispatch_id"] == _dispatch_id(4)


def test_the_store_itself_refuses_while_the_lane_is_off_and_rejects_a_malformed_report(database):
    store = PcHelperReportStore("unused", db=SqliteD1(database))
    report = dict(dispatch_id=_dispatch_id(1), seq=1, body_sha256=EMPTY_SHA256, kind="started")
    assert _run(store.accept_helper_report(**report)) == {"outcome": "unknown"}
    assert _run(store.helper_inbox(dispatch_id=report["dispatch_id"])) is None
    for change in ({"seq": 0}, {"seq": True}, {"kind": "confirm"}, {"dispatch_id": "dsp_short"},
                   {"body_sha256": "x"}, {"data": "AAAA"}, {"final": {}},
                   {"kind": "final"}, {"kind": "stdout"}, {"kind": "stdout", "data": "****"}):
        with pytest.raises(ValueError):
            _run(store.accept_helper_report(**{**report, **change}))
    with pytest.raises(ValueError):
        PcHelperReportStore("unused", db=SqliteD1(database), job_bytes=0)
