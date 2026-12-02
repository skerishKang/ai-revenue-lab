"""What the connector retention pass deletes, and what it never does (#9315).

대표 결정(2026-12-02): connector conversations, their stored PC results and the
connector call records are kept for a period the server names and then deleted.
A conversation a person held is never a target, an ongoing conversation and one
with an unfinished run stay, and with no period set nothing is deleted.

Each test stages rows through the real store over every committed migration,
runs the real pass once, and reads what is left. Nothing waits or polls.
"""
from __future__ import annotations

import pytest

from app.connector_retention import Periods, local_in_flight_reader, purge_connector_retention
from app.conversation_purge import purge_deleted_conversations
from app.history import PRODUCT_SCOPE_CHAT
from app.history_constants import CONNECTOR_REQUEST_PREFIX

from _support.connector_retention_rig import (
    NOW, OTHER_OWNER, OWNER, add_result, age, call_record, connector_conversation, in_flight,
    open_host, person_conversation, remains, scalar, stamp)

ALL = Periods(conversations=1, originals=1, call_records=1)
GONE = (0, 0, 0, 0)


@pytest.fixture
def host(tmp_path):
    opened = open_host(tmp_path)
    try:
        yield opened
    finally:
        opened.connection.close()


async def _run(host, *, periods=ALL, reader=None, **options):
    return await purge_connector_retention(
        host.binding, periods=periods, in_flight=in_flight() if reader is None else reader,
        bucket=host.bucket, now=NOW, **options)


# ---------------------------------------------------------------------------
# What is deleted
# ---------------------------------------------------------------------------


async def test_an_expired_connector_conversation_goes_with_its_messages_runs_and_originals(host):
    conversation, _ = await connector_conversation(host, calls=3, idle_days=1.5)
    assert remains(host, conversation) == (1, 6, 3, 3)

    counts = await _run(host)

    assert remains(host, conversation) == GONE
    assert (counts["conversations"], counts["messages"], counts["runs"],
            counts["originals"]) == (1, 6, 3, 3)
    assert counts["left"] == 0


async def test_a_connector_conversation_inside_the_period_stays(host):
    conversation, _ = await connector_conversation(host, idle_days=0.9)

    counts = await _run(host)

    assert remains(host, conversation) == (1, 4, 2, 2)
    assert counts["conversations"] == 0


async def test_the_period_is_the_one_the_server_names(host):
    conversation, _ = await connector_conversation(host, idle_days=10)

    await _run(host, periods=Periods(conversations=30))
    assert remains(host, conversation) == (1, 4, 2, 2)

    await _run(host, periods=Periods(conversations=7))
    assert remains(host, conversation) == GONE


@pytest.mark.parametrize("trace", ["row", "message", "run"])
async def test_the_period_counts_from_the_last_activity(host, trace):
    """Old in every other respect, but one trace of activity is inside the period."""
    conversation, run_ids = await connector_conversation(host, idle_days=5)
    if trace == "row":
        host.connection.execute(
            "UPDATE conversations SET updated_at=? WHERE id=?", (stamp(0.5), conversation))
    elif trace == "message":
        host.connection.execute(
            "UPDATE messages SET created_at=? WHERE conversation_id=? AND sequence_number="
            "(SELECT MAX(sequence_number) FROM messages WHERE conversation_id=?)",
            (stamp(0.5), conversation, conversation))
    else:
        host.connection.execute(
            "UPDATE claw_run_history SET updated_at=? WHERE run_id=?", (stamp(0.5), run_ids[0]))

    await _run(host)

    assert remains(host, conversation) == (1, 4, 2, 2)


async def test_an_expired_original_goes_and_its_conversation_stays_when_only_originals_have_a_period(host):
    conversation, _ = await connector_conversation(host, idle_days=3)

    counts = await _run(host, periods=Periods(originals=1))

    assert remains(host, conversation) == (1, 4, 2, 0)
    assert (counts["originals"], counts["conversations"], counts["messages"]) == (2, 0, 0)


async def test_an_original_of_a_person_s_conversation_stays(host):
    conversation = await person_conversation(host, idle_days=40)
    add_result(host, conversation)
    age(host, conversation, 40)

    counts = await _run(host)

    assert remains(host, conversation) == (1, 3, 0, 1)
    assert counts["originals"] == 0


async def test_expired_call_records_go_and_fresh_or_undated_ones_stay(host):
    old = [call_record(host, days_ago=3) for _ in range(5)]
    fresh = call_record(host, days_ago=0.5)
    undated = call_record(host, days_ago=0, created_at="not-a-timestamp")
    blank = call_record(host, days_ago=0, created_at="")

    counts = await _run(host)

    left = {row[0] for row in host.connection.execute("SELECT id FROM padiem_mcp_audit")}
    assert left == {fresh, undated, blank}
    assert counts["call_records"] == len(old)


# ---------------------------------------------------------------------------
# A conversation a person held is not a target
# ---------------------------------------------------------------------------


async def test_a_conversation_a_person_held_stays_whatever_its_age(host):
    conversation = await person_conversation(host, idle_days=400)

    counts = await _run(host)

    assert remains(host, conversation) == (1, 2, 0, 0)
    assert counts["kept_not_connector"] == 0  # it was never even a candidate


async def test_a_person_s_conversation_renamed_like_a_connector_one_stays(host):
    """The title is the only thing a person can copy; the rows say whose it is."""
    conversation = await person_conversation(host, idle_days=40)
    host.connection.execute(
        "UPDATE conversations SET title='외부 AI PC 작업' WHERE id=?", (conversation,))

    counts = await _run(host)

    assert remains(host, conversation) == (1, 2, 0, 0)
    assert (counts["conversations"], counts["kept_not_connector"]) == (0, 1)


async def test_a_conversation_with_no_run_is_not_shown_to_be_the_connector_s(host):
    """Even its user turn reads like a tool request: without a run nothing says who staged it."""
    conversation = await host.store.append_exchange(
        OWNER, None, CONNECTOR_REQUEST_PREFIX + "pc_shell", "메모", None,
        product_scope=PRODUCT_SCOPE_CHAT)
    host.connection.execute(
        "UPDATE conversations SET title='외부 AI PC 작업' WHERE id=?", (conversation,))
    age(host, conversation, 40)

    counts = await _run(host)

    assert remains(host, conversation) == (1, 2, 0, 0)
    assert counts["kept_not_connector"] == 1


async def test_an_original_of_a_person_s_conversation_renamed_like_a_connector_one_stays(host):
    conversation = await person_conversation(host, idle_days=40)
    add_result(host, conversation)
    host.connection.execute(
        "UPDATE conversations SET title='외부 AI PC 작업' WHERE id=?", (conversation,))
    age(host, conversation, 40)

    counts = await _run(host, periods=Periods(originals=1))

    assert remains(host, conversation) == (1, 3, 0, 1)
    assert (counts["originals"], counts["kept_not_connector"]) == (0, 1)


@pytest.mark.parametrize("unreadable", ["", "unknown", "0"])
async def test_a_conversation_whose_age_cannot_be_read_stays(host, unreadable):
    conversation, _ = await connector_conversation(host, idle_days=5)
    host.connection.execute(
        "UPDATE conversations SET updated_at=? WHERE id=?", (unreadable, conversation))

    await _run(host)

    assert remains(host, conversation) == (1, 4, 2, 2)


async def test_a_connector_conversation_a_person_typed_in_stays(host):
    conversation, _ = await connector_conversation(host, idle_days=5)
    await host.store.append_exchange(
        OWNER, conversation, "이 결과를 요약해줘", "요약입니다.", None,
        product_scope=PRODUCT_SCOPE_CHAT)
    age(host, conversation, 5)

    counts = await _run(host)

    assert remains(host, conversation) == (1, 6, 2, 2)
    assert counts["kept_not_connector"] == 1


async def test_a_conversation_holding_a_run_another_lane_staged_stays(host):
    conversation, run_ids = await connector_conversation(host, idle_days=5)
    host.connection.execute(
        "UPDATE claw_run_history SET title='PC 파일 탐색: 내려받기 폴더' WHERE run_id=?",
        (run_ids[0],))

    counts = await _run(host)

    assert remains(host, conversation) == (1, 4, 2, 2)
    assert counts["kept_not_connector"] == 1


@pytest.mark.parametrize("kept_by", ["pin", "project"])
async def test_a_connector_conversation_a_person_pinned_or_filed_stays(host, kept_by):
    conversation, _ = await connector_conversation(host, idle_days=5)
    if kept_by == "pin":
        assert await host.store.update_conversation(
            OWNER, conversation, product_scope=PRODUCT_SCOPE_CHAT, pinned=True) is not None
    else:
        project = await host.store.create_project(OWNER, "보관", "")
        host.connection.execute(
            "UPDATE conversations SET project_id=? WHERE id=?", (project.id, conversation))
    age(host, conversation, 5)

    await _run(host)

    assert remains(host, conversation) == (1, 4, 2, 2)


# ---------------------------------------------------------------------------
# An unfinished run keeps its conversation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("row_status", ["running", "pending", "completed"])
async def test_a_run_the_dispatch_store_calls_unfinished_keeps_its_conversation(host, row_status):
    """Even a run row already marked finished: the PC may still be working on its command."""
    conversation, run_ids = await connector_conversation(host, idle_days=5, status=row_status)

    counts = await _run(host, reader=in_flight(run_ids[1]))

    assert remains(host, conversation) == (1, 4, 2, 2)
    assert (counts["conversations"], counts["kept_unfinished"]) == (0, 1)


@pytest.mark.parametrize("row_status", ["running", "pending"])
async def test_a_run_row_nobody_closed_does_not_keep_a_conversation_whose_commands_all_ended(
        host, row_status):
    conversation, _ = await connector_conversation(host, idle_days=5, status=row_status)

    counts = await _run(host, reader=in_flight())

    assert remains(host, conversation) == GONE
    assert counts["kept_unfinished"] == 0


@pytest.mark.parametrize("answer", ["raises", "incomplete", "malformed", "absent"])
async def test_when_the_dispatch_store_cannot_answer_an_unfinished_run_row_keeps_its_conversation(
        host, answer):
    unfinished, _ = await connector_conversation(host, day="2026-11-27", idle_days=5,
                                                 status="running")
    finished, _ = await connector_conversation(host, day="2026-11-28", idle_days=5)

    async def malformed(user_id):
        return {"complete": True, "dispatches": [{"run_id": 7}]}

    reader = {"raises": in_flight(fail=True), "incomplete": in_flight(complete=False),
              "malformed": malformed}.get(answer)
    counts = await purge_connector_retention(
        host.binding, periods=ALL, in_flight=reader, bucket=host.bucket, now=NOW)

    assert remains(host, unfinished) == (1, 4, 2, 2)
    assert remains(host, finished) == GONE
    assert (counts["kept_unfinished"], counts["owners_unknown"]) == (1, 1)


async def test_each_owner_is_asked_once_and_answered_for_alone(host):
    mine, my_runs = await connector_conversation(host, idle_days=5, status="running")
    theirs, _ = await connector_conversation(host, idle_days=5, status="running",
                                             user_id=OTHER_OWNER)
    asked = []

    async def reader(user_id):
        asked.append(user_id)
        live = my_runs[:1] if user_id == OWNER else []
        return {"complete": True,
                "dispatches": [{"run_id": run, "dispatch_id": "dsp_" + "1" * 32} for run in live]}

    await _run(host, reader=reader)

    assert remains(host, mine) == (1, 4, 2, 2)
    assert remains(host, theirs) == GONE
    assert sorted(asked) == sorted([OWNER, OTHER_OWNER])


async def test_this_database_s_own_dispatch_rows_answer_on_a_host_that_keeps_them_here(host):
    """No queue: the reader is the same store read the queue would have answered with."""
    waiting, waiting_runs = await connector_conversation(host, day="2026-11-27", idle_days=5,
                                                         status="pending")
    ended, ended_runs = await connector_conversation(host, day="2026-11-28", idle_days=5,
                                                     status="running")
    for run_id, state in ((waiting_runs[0], "pending"), (ended_runs[0], "done")):
        host.connection.execute(
            "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
            "tool_request_ref, request_id, revision_ref, request_fingerprint, account_ref, "
            "workspace_ref, device_id, node_ref, root_ref, path_relative, file_path, state, "
            "expires_at, created_at, kind) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'command')",
            ("dsp_" + run_id[-32:], OWNER, run_id, "cmd-" + run_id, "tool-" + run_id,
             "req-" + run_id, "rev-" + run_id, "f" * 64, "account-1", "ws-1", "device-1",
             "node-1", "root", "relative", "path", state, stamp(4), stamp(5)))

    counts = await _run(host, reader=local_in_flight_reader(host.binding))

    assert remains(host, waiting) == (1, 4, 2, 2)
    assert remains(host, ended) == GONE
    assert (counts["kept_unfinished"], counts["owners_unknown"]) == (1, 0)


# ---------------------------------------------------------------------------
# Call records and the jobs they are the receipt of
# ---------------------------------------------------------------------------


async def test_the_receipt_of_an_unfinished_job_stays_and_the_rest_go(host):
    running_job, ended_job = "dsp_" + "7" * 32, "dsp_" + "8" * 32
    kept = call_record(host, days_ago=3, job=running_job)
    call_record(host, days_ago=3, job=ended_job)
    call_record(host, days_ago=3)

    counts = await _run(host, reader=in_flight(jobs=(running_job,)))

    assert [row[0] for row in host.connection.execute("SELECT id FROM padiem_mcp_audit")] == [kept]
    assert (counts["call_records"], counts["kept_receipts"]) == (2, 1)


async def test_every_receipt_stays_when_the_dispatch_store_cannot_answer(host):
    receipt = call_record(host, days_ago=3, job="dsp_" + "7" * 32)
    call_record(host, days_ago=3)

    counts = await _run(host, reader=in_flight(fail=True))

    assert [row[0] for row in host.connection.execute("SELECT id FROM padiem_mcp_audit")] == [receipt]
    assert (counts["call_records"], counts["kept_receipts"]) == (1, 1)


# ---------------------------------------------------------------------------
# No period, no deletion; one period, one kind
# ---------------------------------------------------------------------------


async def test_with_no_period_nothing_is_deleted_and_nobody_is_asked(host):
    conversation, _ = await connector_conversation(host, idle_days=400)
    call_record(host, days_ago=400)
    reader = in_flight()

    counts = await _run(host, periods=Periods(), reader=reader)

    assert remains(host, conversation) == (1, 4, 2, 2)
    assert scalar(host, "SELECT COUNT(*) FROM padiem_mcp_audit") == 1
    assert not any(counts.values()) and reader.asked == []


@pytest.mark.parametrize("periods, left_behind, records", [
    (Periods(conversations=1), GONE, 1),
    (Periods(originals=1), (1, 4, 2, 0), 1),
    (Periods(call_records=1), (1, 4, 2, 2), 0),
])
async def test_a_period_for_one_kind_deletes_only_that_kind(host, periods, left_behind, records):
    conversation, _ = await connector_conversation(host, idle_days=5)
    call_record(host, days_ago=5)

    await _run(host, periods=periods)

    assert remains(host, conversation) == left_behind
    assert scalar(host, "SELECT COUNT(*) FROM padiem_mcp_audit") == records


# ---------------------------------------------------------------------------
# The owner's own delete keeps its 30-day rule (#7388)
# ---------------------------------------------------------------------------


async def test_a_conversation_the_owner_deleted_is_left_to_its_own_thirty_day_pass(host):
    conversation, _ = await connector_conversation(host, idle_days=5)
    assert await host.store.delete_conversation(
        OWNER, conversation, product_scope=PRODUCT_SCOPE_CHAT) is True
    host.connection.execute(
        "UPDATE conversations SET deleted_at=? WHERE id=?", (stamp(3), conversation))

    counts = await _run(host)

    # Past the connector period, but marked by its owner: every row and original is still here.
    assert remains(host, conversation) == (1, 4, 2, 2)
    assert counts["conversations"] == 0

    async def delete_keys(keys):
        for key in keys:
            host.bucket.delete(key)

    early = await purge_deleted_conversations(
        host.binding, retention_days=30, now=NOW, delete_full_keys=delete_keys)
    assert early["conversations"] == 0 and remains(host, conversation) == (1, 4, 2, 2)

    late = await purge_deleted_conversations(
        host.binding, retention_days=30, now=NOW.replace(year=2027), delete_full_keys=delete_keys)
    assert (late["conversations"], late["messages"]) == (1, 4)
    assert remains(host, conversation)[:2] == (0, 0)
