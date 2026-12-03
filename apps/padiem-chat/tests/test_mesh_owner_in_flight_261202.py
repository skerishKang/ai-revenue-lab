"""Which PC dispatches of one owner are unfinished, read from the lane's own columns (#9315).

The retention pass asks this before it deletes anything that belongs to a run.
A run row cannot answer: a command that ended without anyone reading the end
leaves its run ``pending`` or ``running`` for good. These tests put real
dispatch rows in each state the lane has and check the read against what the
lane itself does with them: what it still hands out, and what it holds.
"""
from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

import app.history_mesh_in_flight as in_flight_module
from app.connector_retention import flight_from_answer
from app.history_mesh_in_flight import IN_FLIGHT_METHOD
from app.mcp_gateway_store import D1McpGatewayStore
from app.queue_store_proxy import QUEUE_DISPATCH_METHODS, QueueForwardingHistoryStore

from _support.connector_retention_rig import DEVICE, OTHER_OWNER, OWNER, TOKEN, open_host

NONCE = hashlib.sha256(b"nonce").hexdigest()


@pytest.fixture
def host(tmp_path):
    opened = open_host(tmp_path)
    try:
        yield opened
    finally:
        opened.connection.close()


def _from_now(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    moment = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _dispatch(host, number: int, *, state: str = "pending", handed_out: bool = False,
              deadline: float = 600, lease: float | None = None, user_id: str = OWNER,
              read_only: bool = False) -> tuple[str, str]:
    """One dispatch row; ``deadline`` and ``lease`` are seconds from now (negative: passed)."""
    dispatch_id, run_id = "dsp_" + format(number, "032x"), "chat_pcq_" + format(number, "032x")
    host.connection.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
        "tool_request_ref, request_id, revision_ref, request_fingerprint, account_ref, "
        "workspace_ref, device_id, node_ref, root_ref, path_relative, file_path, state, "
        "expires_at, created_at, kind, command_text, nonce_sha256, claimed_until, read_only) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'command','echo',?,?,?)",
        (dispatch_id, user_id, run_id, "cmd-%d" % number, "tool-%d" % number, "req-%d" % number,
         "rev-%d" % number, "f" * 64, "account-1", "ws-1", "device-1", "node-1", "root",
         "relative", "path", state, _from_now(deadline), _from_now(-86_400 * 3),
         NONCE if handed_out else None, _from_now(lease), int(read_only)))
    return dispatch_id, run_id


async def _listed(host, user_id: str = OWNER) -> set[str]:
    answer = await host.store.oracle_mesh_owner_in_flight(user_id=user_id)
    assert answer["complete"] is True
    return {row["dispatch_id"] for row in answer["dispatches"]}


UNFINISHED = {
    "waiting, not handed out": dict(),
    "waiting past its first deadline, never handed out": dict(deadline=-86_400),
    "handed out, lease alive": dict(handed_out=True, lease=30),
    "handed out, lease alive, deadline passed": dict(handed_out=True, deadline=-3600, lease=30),
    "handed out, lease ran out, deadline not reached": dict(handed_out=True, lease=-60),
    "an answer is being stored": dict(state="received", handed_out=True, deadline=-86_400,
                                      lease=-86_400),
    "an answer waits to be stored again": dict(state="store_failed", handed_out=True,
                                               deadline=-86_400, lease=-86_400),
}
ENDED = {
    "done": dict(state="done", handed_out=True, lease=-60),
    "failed": dict(state="failed", handed_out=True, lease=-60),
    "handed out, lease ran out, deadline passed": dict(handed_out=True, deadline=-86_400,
                                                       lease=-86_400, read_only=True),
    "handed out, no lease on the row, deadline passed": dict(handed_out=True, deadline=-86_400,
                                                             read_only=True),
}


@pytest.mark.parametrize("case", sorted(UNFINISHED))
async def test_a_dispatch_the_lane_still_offers_holds_or_is_answering_is_unfinished(host, case):
    dispatch_id, _ = _dispatch(host, 1, **UNFINISHED[case])

    assert await _listed(host) == {dispatch_id}


@pytest.mark.parametrize("case", sorted(ENDED))
async def test_a_dispatch_in_a_final_state_or_given_up_by_the_lane_is_not(host, case):
    _dispatch(host, 1, **ENDED[case])

    assert await _listed(host) == set()


async def test_the_read_agrees_with_what_the_lane_itself_hands_out_and_holds(host):
    """The lane's own two questions, asked of the same rows: none of them covers a row left out."""
    waiting, _ = _dispatch(host, 1, deadline=-86_400)
    # A held read does not hold the PC's console, so the waiting command is still offered.
    held, _ = _dispatch(host, 2, handed_out=True, lease=30, read_only=True)
    given_up, _ = _dispatch(host, 3, handed_out=True, deadline=-86_400, lease=-86_400,
                            read_only=True)

    assert await _listed(host) == {waiting, held}
    lane = await host.store.oracle_mesh_lane_status()
    assert (lane["unclaimed"]["count"], lane["claimed"]["count"]) == (1, 1)
    offered = await host.store.oldest_pending_oracle_mesh_dispatch()
    assert offered["dispatch_id"] == waiting
    # The row the read leaves out is one the lane will never hand out again.
    host.connection.execute(
        "UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id IN (?, ?)", (waiting, held))
    assert await host.store.oldest_pending_oracle_mesh_dispatch() is None
    assert await host.store.claim_oracle_mesh_dispatch(
        dispatch_id=given_up, nonce_sha256=hashlib.sha256(b"again").hexdigest()) is False


async def test_the_answer_is_for_one_owner_and_carries_ids_only(host):
    mine, my_run = _dispatch(host, 1)
    _dispatch(host, 2, user_id=OTHER_OWNER)

    answer = await host.store.oracle_mesh_owner_in_flight(user_id=OWNER)

    assert answer == {"complete": True, "dispatches": [{"run_id": my_run, "dispatch_id": mine}]}
    assert await _listed(host, OTHER_OWNER) != {mine}
    assert await _listed(host, "usr_" + "c" * 32) == set()


@pytest.mark.parametrize("count", [0, 1, 2, 3, 4, 5])
async def test_rows_past_one_read_are_listed_on_the_next_page_in_order(host, monkeypatch, count):
    """#9097: no count is cut. A full page asks for the next one; a short page ends the read."""
    monkeypatch.setattr(in_flight_module, "IN_FLIGHT_PAGE_ROWS", 2)
    made = [_dispatch(host, number)[0] for number in range(1, count + 1)]
    # Equal creation times force the tie-break: the page cursor must still move on.
    host.connection.execute("UPDATE oracle_mesh_dispatch SET created_at=?", (_from_now(-3600),))

    answer = await host.store.oracle_mesh_owner_in_flight(user_id=OWNER)

    assert answer["complete"] is True
    assert [row["dispatch_id"] for row in answer["dispatches"]] == made
    assert flight_from_answer(answer) is not None


@pytest.mark.parametrize("user_id", ["", None, 7])
async def test_an_owner_must_be_named(host, user_id):
    with pytest.raises(Exception):
        await host.store.oracle_mesh_owner_in_flight(user_id=user_id)


@pytest.mark.parametrize("answer", [
    None, [], "ok", {}, {"complete": True}, {"complete": 1, "dispatches": []},
    {"complete": True, "dispatches": [["run", "dsp"]]},
    {"complete": True, "dispatches": [{"run_id": "run", "dispatch_id": None}]},
    {"complete": True, "dispatches": [{"run_id": "", "dispatch_id": "dsp_1"}]},
])
def test_an_answer_that_is_not_the_agreed_shape_is_not_known(answer):
    assert flight_from_answer(answer) is None


async def test_the_receipt_the_gateway_writes_for_a_job_is_the_one_the_pass_recognises(host):
    """The call record keeps only a digest of the job id; both sides must make the same one."""
    job, run_id = _dispatch(host, 1, handed_out=True, lease=30)
    host.connection.execute("PRAGMA foreign_keys = OFF")  # the token row is not what is tested
    await D1McpGatewayStore(host.binding).audit(
        identity={"user_id": OWNER, "token_id": TOKEN, "device_id": DEVICE},
        tool_name="pc_shell", arguments={}, status="ok", job_receipt_id=job)
    host.connection.execute("PRAGMA foreign_keys = ON")
    written = host.connection.execute(
        "SELECT job_receipt_sha256 FROM padiem_mcp_audit").fetchone()[0]

    flight = flight_from_answer(await host.store.oracle_mesh_owner_in_flight(user_id=OWNER))

    assert flight.receipts == {written} and flight.run_ids == {run_id}


def test_on_a_host_switched_to_the_queue_the_store_passes_the_question_on():
    """The dispatch rows are the queue's there; the Chat database would answer "nothing"."""
    asked = []

    class _Client:
        async def call(self, method, **arguments):
            asked.append((method, arguments))
            return {"complete": True, "dispatches": []}

    class _Inner:
        async def oracle_mesh_owner_in_flight(self, **_arguments):
            raise AssertionError("the Chat database must not answer for the queue's rows")

    store = QueueForwardingHistoryStore(_Inner(), _Client())

    assert IN_FLIGHT_METHOD in QUEUE_DISPATCH_METHODS
    assert asyncio.run(store.oracle_mesh_owner_in_flight(user_id=OWNER)) == {
        "complete": True, "dispatches": []}
    assert asked == [(IN_FLIGHT_METHOD, {"user_id": OWNER})]
