"""#9124 item 18 - the broker takes a text above one record as ordered parts, and checks the whole.

Real ``BrokerTextResultStore`` over real SQLite. The canonical command/binding state is a
minimal stand-in carrying exactly the fields the store reads, so this file imports nothing
from other tests. The golden vector is the one the device-side test uses: if the two sides
drift apart, both fail.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import sqlite3
from types import SimpleNamespace

import pytest

from padiem_control_plane.local_agent_broker import BrokerBindingState, BrokerCommandState
from local_agent_broker_text_results import (
    MAX_TEXT_RESULT_BYTES,
    TEXT_PART_BYTES,
    TEXT_RESULT_WIRE_VERSION,
    BrokerTextResultStore,
    TextResultRefused,
    read_verified_file_text_rpc,
)

BASE = datetime(2026, 11, 30, 3, 0, 0, tzinfo=timezone.utc)
COMMAND_ID = "command.parts.9124"
RUN_ID = "run.parts.9124"
BINDING = "binding.parts.9124"
OWNER = "account.parts.9124"
WORKSPACE = "workspace.parts.9124"
FINGERPRINT = "c" * 64

GOLDEN = b"".join(b"line-%05d\n" % number for number in range(10_000))
GOLDEN_TOTAL_SHA = "4518a25979dd55a4a50acd5a1a534fc0cb0f29c860c71bc23913650b2afec17e"
GOLDEN_PARTS = (
    (0, 49152, "0d2ddfb9da6fdf51b2d915135751c8f49d2fa5558ff753ae835be6fbc4e1e700"),
    (49152, 49152, "06b1409dc7254486f4a57a0ea7f311a94742ccb30fe06c612eba2f5e38fe7d23"),
    (98304, 11696, "250af7b7491642c817f4f278347c26f2d94433f61175f5a6101635ba2d91b2bc"),
)


class _Cursor:
    def __init__(self, cursor):
        self.cursor = cursor
        self.rowsWritten = max(0, cursor.rowcount)

    def toArray(self):
        return [dict(row) for row in self.cursor.fetchall()]


class _Sql:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    def exec(self, statement, *params):
        return _Cursor(self.conn.execute(statement, params))


class _State:
    """The canonical snapshot the store reads: one active binding, one acknowledged command."""

    def __init__(self, *, acknowledged=True):
        binding = SimpleNamespace(
            binding_ref=BINDING, account_ref=OWNER, workspace_ref=WORKSPACE,
            state=BrokerBindingState.ACTIVE, credential_generation=1,
            credential_expires_at=BASE + timedelta(days=30))
        command = SimpleNamespace(
            command_id=COMMAND_ID, run_id=RUN_ID, binding_ref=BINDING, credential_generation=1,
            state=BrokerCommandState.ACKNOWLEDGED if acknowledged else BrokerCommandState.ADMITTED,
            termination="exited" if acknowledged else None, exit_code=0 if acknowledged else None,
            admission_ref="admission.parts", evidence_ref="evidence.parts",
            tool_request_ref="tool.parts", request_id="request.parts", revision_ref="revision.parts",
            request_fingerprint=FINGERPRINT, admitted_at=BASE,
            acknowledged_at=BASE + timedelta(seconds=1) if acknowledged else None)
        self.snapshot = SimpleNamespace(bindings=[binding], commands=[command])

    def load(self, *, authority_ref):
        return SimpleNamespace(snapshot=self.snapshot)


def make_store(*, acknowledged=True):
    return BrokerTextResultStore(
        storage=SimpleNamespace(sql=_Sql()), state_port=_State(acknowledged=acknowledged),
        authority_ref="authority.parts", clock=lambda: BASE + timedelta(seconds=10))


def part(raw, offset, size=TEXT_PART_BYTES, *, whole=None, **override):
    whole = raw if whole is None else whole
    piece = raw[offset:offset + size]
    wire = {
        "contract_version": TEXT_RESULT_WIRE_VERSION, "command_id": COMMAND_ID, "run_id": RUN_ID,
        "request_fingerprint": FINGERPRINT, "state": "part", "offset": offset,
        "part_b64": base64.b64encode(piece).decode("ascii"), "part_bytes": len(piece),
        "part_sha256": sha256(piece).hexdigest(), "eof": offset + len(piece) == len(raw),
        "total_bytes": len(whole), "total_sha256": sha256(whole).hexdigest(),
    }
    wire.update(override)
    return wire


def record(store, wire):
    return store.record(wire, binding_ref=BINDING, owner=OWNER, workspace=WORKSPACE)


def send_all(store, raw, **options):
    receipts = []
    for offset in range(0, len(raw), TEXT_PART_BYTES):
        receipts.append(record(store, part(raw, offset, **options)))
    return receipts


def read(store):
    return read_verified_file_text_rpc(store, {
        "account_ref": OWNER, "workspace_ref": WORKSPACE, "run_id": RUN_ID, "command_id": COMMAND_ID})


def pending(store):
    return record(store, {
        "contract_version": TEXT_RESULT_WIRE_VERSION, "command_id": COMMAND_ID, "run_id": RUN_ID,
        "request_fingerprint": FINGERPRINT, "state": "pending"})


def part_rows(store):
    return store._sql.exec("SELECT part_offset FROM local_agent_text_part").toArray()


def test_the_part_size_matches_the_device_side_and_the_one_record_bound_is_unchanged():
    assert TEXT_PART_BYTES == 48 * 1024
    assert MAX_TEXT_RESULT_BYTES == 768


def test_the_golden_vector_is_stored_in_order_and_read_back_whole():
    store = make_store()
    receipts = send_all(store, GOLDEN)
    assert [(r["state"], r["content_present"], r["eof"]) for r in receipts] == [
        ("part", False, False), ("part", False, False), ("content", True, True)]
    assert [r["committed_bytes"] for r in receipts] == [49152, 98304, 110000]
    assert all(r["next_offset"] == r["committed_bytes"] for r in receipts)
    for (offset, size, digest), wire in zip(GOLDEN_PARTS, [part(GOLDEN, o) for o, _, _ in GOLDEN_PARTS]):
        assert (wire["offset"], wire["part_bytes"], wire["part_sha256"]) == (offset, size, digest)
    answer = read(store)
    assert answer["ok"] is True and answer["available"] is True and answer["kind"] == "file_read_text"
    assert answer["content_utf8"].encode("utf-8") == GOLDEN
    assert answer["content_sha256"] == GOLDEN_TOTAL_SHA == sha256(GOLDEN).hexdigest()
    assert answer["content_utf8"].endswith("line-09999\n")


def test_769_bytes_are_stored_whole_to_the_last_byte():
    raw = b"a" * 768 + b"Z"
    store = make_store()
    assert send_all(store, raw)[-1]["content_present"] is True
    answer = read(store)
    assert answer["content_utf8"].encode("utf-8") == raw and answer["content_utf8"][-1] == "Z"
    assert answer["content_sha256"] == sha256(raw).hexdigest()


def test_parts_need_not_be_full_sized_and_the_result_exists_only_at_the_last_byte():
    raw = b"b" * 768 + b"ab"
    store = make_store()
    first = record(store, part(raw, 0, 769))
    assert (first["state"], first["content_present"], first["committed_bytes"]) == ("part", False, 769)
    assert read(store)["available"] is False  # one byte short of the whole is not a result
    last = record(store, part(raw, 769, 1))
    assert (last["state"], last["content_present"], last["committed_bytes"]) == ("content", True, 770)
    answer = read(store)
    assert answer["content_utf8"].encode("utf-8") == raw and answer["content_utf8"][-1] == "b"


def test_a_multibyte_character_split_across_two_parts_is_one_character_again():
    raw = ("가나다라마바사 오늘의 파일\n" * 4000).encode("utf-8")
    assert len(raw) > TEXT_PART_BYTES and len(raw) % TEXT_PART_BYTES
    store = make_store()
    send_all(store, raw)
    assert read(store)["content_utf8"] == raw.decode("utf-8")


def test_the_answer_waits_until_the_last_part_and_the_intent_marker_still_works():
    store = make_store()
    assert pending(store)["state"] == "pending"
    assert read(store) == {"ok": True, "available": False, "kind": "file_read_text"}
    record(store, part(GOLDEN, 0))
    assert read(store) == {"ok": True, "available": False, "kind": "file_read_text"}
    record(store, part(GOLDEN, 49152))
    assert read(store)["available"] is False
    assert record(store, part(GOLDEN, 98304))["content_present"] is True
    assert read(store)["available"] is True


def test_a_replay_of_a_stored_part_is_inert_and_a_changed_one_conflicts():
    store = make_store()
    first = record(store, part(GOLDEN, 0))
    again = record(store, part(GOLDEN, 0))
    assert again["reused"] is True and again["committed_bytes"] == first["committed_bytes"]
    other = GOLDEN[:TEXT_PART_BYTES - 1] + b"X"
    with pytest.raises(TextResultRefused):
        record(store, part(other, 0, whole=GOLDEN))
    assert len(part_rows(store)) == 1


def test_a_replay_after_completion_stays_complete_and_changes_nothing():
    store = make_store()
    send_all(store, GOLDEN)
    replay = record(store, part(GOLDEN, 0))
    assert (replay["reused"], replay["state"], replay["content_present"]) == (True, "content", True)
    assert read(store)["content_sha256"] == GOLDEN_TOTAL_SHA
    assert len(part_rows(store)) == 3


def test_parts_must_arrive_in_order_without_gaps():
    store = make_store()
    with pytest.raises(TextResultRefused):
        record(store, part(GOLDEN, TEXT_PART_BYTES))
    record(store, part(GOLDEN, 0))
    with pytest.raises(TextResultRefused):
        record(store, part(GOLDEN, 2 * TEXT_PART_BYTES))
    assert len(part_rows(store)) == 1


def test_a_whole_digest_that_does_not_match_the_bytes_never_completes_and_is_discarded():
    store = make_store()
    wrong = "0" * 64
    record(store, part(GOLDEN, 0, total_sha256=wrong))
    record(store, part(GOLDEN, 49152, total_sha256=wrong))
    with pytest.raises(TextResultRefused):
        record(store, part(GOLDEN, 98304, total_sha256=wrong))
    assert part_rows(store) == []
    assert read(store)["available"] is False
    # the device can send the right body again from the start
    assert send_all(store, GOLDEN)[-1]["content_present"] is True


def test_a_declared_whole_that_differs_from_the_stored_parts_is_refused_unless_it_starts_over():
    store = make_store()
    record(store, part(GOLDEN, 0))
    changed = GOLDEN + b"tail\n"
    with pytest.raises(TextResultRefused):
        record(store, part(changed, TEXT_PART_BYTES))
    # starting over at offset 0 with a different whole replaces the unfinished body
    assert record(store, part(changed, 0))["committed_bytes"] == TEXT_PART_BYTES
    assert send_all(store, changed)[-1]["content_present"] is True
    assert read(store)["content_utf8"].encode("utf-8") == changed
    # a finished body is never replaced
    with pytest.raises(TextResultRefused):
        record(store, part(GOLDEN, 0))
    assert read(store)["content_utf8"].encode("utf-8") == changed


@pytest.mark.parametrize("raw", [b"x" * 5000 + b"\xff" + b"x" * 5000, b"x" * 5000 + b"\x00" + b"x" * 5000])
def test_non_utf8_or_control_text_is_never_completed(raw):
    store = make_store()
    with pytest.raises(TextResultRefused):
        send_all(store, raw)
    assert read(store)["available"] is False
    assert part_rows(store) == []


@pytest.mark.parametrize("override", [
    {"eof": True}, {"offset": -1}, {"offset": 10**12}, {"part_bytes": 0}, {"total_bytes": 0},
    {"part_sha256": "0" * 64}, {"part_b64": "!!!"}, {"part_b64": ""}, {"eof": 1}, {"offset": True},
    {"state": "part", "extra_field": "x"},
])
def test_a_malformed_part_is_refused_and_stores_nothing(override):
    store = make_store()
    wire = part(GOLDEN, 0)
    wire.update(override)
    with pytest.raises(TextResultRefused):
        record(store, wire)
    assert part_rows(store) == []


def test_a_declared_whole_is_not_capped_but_only_the_covered_bytes_ever_become_a_result():
    store = make_store()
    huge = part(GOLDEN, 0, total_bytes=10**13, eof=False)
    assert record(store, huge)["state"] == "part"
    assert read(store)["available"] is False  # one part of ten trillion bytes is not a result


def test_a_part_is_never_accepted_before_the_acknowledgement_or_for_another_request():
    store = make_store(acknowledged=False)
    with pytest.raises(TextResultRefused):
        record(store, part(GOLDEN, 0))
    store = make_store()
    with pytest.raises(TextResultRefused):
        record(store, part(GOLDEN, 0, request_fingerprint="d" * 64))
    assert part_rows(store) == []


def test_a_single_record_result_is_never_overwritten_by_parts():
    store = make_store()
    text = "작은 파일\n"
    raw = text.encode("utf-8")
    record(store, {
        "contract_version": TEXT_RESULT_WIRE_VERSION, "command_id": COMMAND_ID, "run_id": RUN_ID,
        "request_fingerprint": FINGERPRINT, "state": "content", "content_utf8": text,
        "content_sha256": sha256(raw).hexdigest(), "content_bytes": len(raw)})
    with pytest.raises(TextResultRefused):
        record(store, part(GOLDEN, 0))
    assert read(store)["content_utf8"] == text


def test_a_corrupted_stored_part_is_never_served():
    store = make_store()
    send_all(store, GOLDEN)
    store._sql.exec(
        "UPDATE local_agent_text_part SET data_b64=? WHERE part_offset=?",
        base64.b64encode(b"tampered").decode("ascii"), 49152)
    assert read(store)["ok"] is False


def test_expiry_and_purge_remove_the_parts_with_their_result():
    store = make_store()
    send_all(store, GOLDEN)
    store._clock = lambda: BASE + timedelta(days=3)
    assert read(store).get("available") is False  # expired rows are gone, parts included
    assert part_rows(store) == []
    again = make_store()
    send_all(again, GOLDEN)
    again.purge_binding(BINDING)
    assert part_rows(again) == []
    assert again._sql.exec("SELECT command_id FROM local_agent_text_result").toArray() == []
