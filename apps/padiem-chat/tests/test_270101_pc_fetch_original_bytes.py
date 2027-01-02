"""Member file fetch returns raw bytes with the same SHA-256 for every file kind.

The six examples cover the containers, CP949 text and a photo. The executor and
helper paths are exercised up to the binary result frame, and the Chat read
routes are exercised over the same raw bytes.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import app.pc_file_exchange_routes as exchange
import _support.pc_device_pairing as pairing
from _support.pc_file_exchange import OWNER, _Request, _answer, _finished, _state
from app import oracle_mesh_result_projection as projection
from app import oracle_mesh_result_routes as result_routes
from kagent.local_agent_helper_results import completed_helper_job
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutionOutcome, OracleMeshExecutor,
)
from padiem_ai_core.pc_file_result import PC_ORIGINAL_FILE_MEDIA
from _support.mesh_dispatch import CONVERSATION, OWNER as STORE_OWNER, RUN as STORE_RUN, _dispatch_kwargs, fixture as mesh_fixture

FORMATS = {
    "문서.docx": b"PK\x03\x04 fake docx bytes \xff\xfe",
    "보고서.pdf": b"%PDF-1.7 fake pdf bytes \xff\xfe",
    "한글.hwpx": b"PK\x03\x04 fake hwpx bytes \xff\xfe",
    "표.xlsx": b"PK\x03\x04 fake xlsx bytes \xff\xfe",
    "메모.txt": "다은 의원 회의 자료입니다".encode("cp949"),
    "사진.jpg": b"\xff\xd8\xff\xe0 fake photo bytes \x00\x81",
}
ORIGINAL_REF = "orig_run-270101:pc_file_exchange:" + "a" * 24
DISPATCH_ID = "dsp_" + "7" * 32
NONCE = "n" * 32
NODE = "node/meshdomain1/qa-pc"


class _Port:
    def read_bytes(self, **_kwargs):
        raise AssertionError("the test never reads a PC")

    def run_command(self, **_kwargs):
        raise AssertionError("the test never runs a command")

    def run_desktop_op(self, **_kwargs):
        raise AssertionError("the test never drives a desktop")


def _dispatch(*, original: bool, file_path: str = "C:/Users/qa/파일.docx") -> OracleMeshDispatch:
    return OracleMeshDispatch(
        dispatch_id=DISPATCH_ID, nonce=NONCE, node_ref=NODE, file_path=file_path,
        command_id="cmd-1", run_id="run-1", kind="read",
        tool_request_ref=ORIGINAL_REF if original else "run-1:read_file:" + "b" * 16,
    )


def _executor() -> tuple[OracleMeshExecutor, list]:
    sent: list = []

    def transport(path, payload):
        sent.append((path, payload))
        return 200, {"ok": True}

    executor = OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret="fixture-channel-secret-0123456789",
        read_port=_Port(), command_port=_Port(), desktop_port=_Port(), transport=transport,
        queue_origin="https://queue.invalid", helper_results=True,
    )
    return executor, sent


def _frame(payload: bytes) -> tuple[dict, bytes]:
    assert isinstance(payload, bytes)
    size = int.from_bytes(payload[:4], "big")
    return json.loads(payload[4:4 + size]), payload[4 + size:]


def _wire_from_frame(header: dict, raw: bytes) -> dict:
    return {**header, "dispatch_id": DISPATCH_ID, "nonce": NONCE, "node_ref": NODE}


def test_executor_six_formats_reach_chat_as_raw_bytes():
    for name, raw in FORMATS.items():
        executor, sent = _executor()
        dispatch = _dispatch(original=True, file_path="C:/Users/qa/" + name)
        outcome = executor._shape_read(dispatch, raw, 0.0)
        assert outcome.body == raw and outcome.exit_code == 0
        executor.submit(dispatch, outcome)
        header, blob = _frame(sent[-1][1])
        assert blob == raw, name
        assert header["content_blob_media_type"] == PC_ORIGINAL_FILE_MEDIA
        assert header["content_sha256"] == hashlib.sha256(raw).hexdigest()
        assert header["content_utf8"] == ""
        row = {"dispatch_id": DISPATCH_ID, "kind": "read", "root_ref": "pc_files_read",
               "file_path": "C:/Users/qa/" + name, "tool_request_ref": ORIGINAL_REF,
               "command_id": "cmd-1"}
        resp, bundle = asyncio.run(projection._oracle_mesh_read_result_outcome(
            row, blob, _wire_from_frame(header, raw),
        ))
        assert resp is None, name
        assert bundle["read_blob"] == raw
        assert bundle["summary"] == "exited/0" and bundle["status"] == "completed"
        if name != "메모.txt":
            assert raw.decode("utf-8", "ignore")[:8] not in bundle["content"] or raw[:1] not in bundle["content"].encode()


def test_helper_result_six_formats_reach_chat_as_raw_bytes():
    for name, raw in FORMATS.items():
        job = {
            "dispatch_id": DISPATCH_ID, "nonce": "a" * 64, "node_ref": NODE,
            "status": "ok", "exit_code": 0,
            "stdout_b64": base64.b64encode(raw).decode("ascii"),
            "stdout_sha256": hashlib.sha256(raw).hexdigest(),
            "stderr_b64": "", "stderr_sha256": hashlib.sha256(b"").hexdigest(),
            "kind": "read", "tool_request_ref": ORIGINAL_REF,
        }
        channel_calls = []

        def transport(path, payload):
            channel_calls.append(path)
            return 200, {"ok": True, "job": job}

        executor = OracleMeshExecutor(
            chat_origin="https://chat.invalid", channel_secret="fixture-channel-secret-0123456789",
            read_port=_Port(), command_port=_Port(), desktop_port=_Port(), transport=transport,
            queue_origin="https://queue.invalid", helper_results=True,
        )
        dispatch, outcome = completed_helper_job(executor)
        assert dispatch is not None and outcome.body == raw
        assert outcome.termination == "exited" and outcome.exit_code == 0
        sent = []

        def submit_transport(path, payload):
            sent.append((path, payload))
            return 200, {"ok": True}

        executor._transport = submit_transport
        executor.submit(dispatch, outcome)
        header, blob = _frame(sent[-1][1])
        assert blob == raw, name
        assert header["content_blob_media_type"] == PC_ORIGINAL_FILE_MEDIA
        row = {"dispatch_id": DISPATCH_ID, "kind": "read", "root_ref": "pc_files_read",
               "file_path": "C:/Users/qa/" + name, "tool_request_ref": ORIGINAL_REF,
               "command_id": "cmd-1"}
        resp, bundle = asyncio.run(projection._oracle_mesh_read_result_outcome(
            row, blob, _wire_from_frame(header, raw),
        ))
        assert resp is None and bundle["read_blob"] == raw


def test_utf8_text_fetch_is_still_text_while_raw_bytes_stay_raw(monkeypatch):
    expected = "UTF-8 글 내용입니다"
    dispatch = "dsp_" + "4" * 32
    state, _captured, _link, _ = _state(monkeypatch)
    _finished(state, dispatch_id=dispatch, kind="read", text=expected.encode("utf-8"))
    state.history_store.dispatches[dispatch]["file_path"] = "C:/Users/qa/메모.txt"
    state.history_store.dispatches[dispatch]["tool_request_ref"] = ORIGINAL_REF
    status, body = _answer(pairing.run(exchange.pc_file_exchange_result(
        _Request(state, query={"dispatch_id": dispatch}, method="GET")
    )))
    assert status == 200 and body["content_kind"] == "text" and body["content"] == expected
    assert body["sha256"] == hashlib.sha256(expected.encode("utf-8")).hexdigest()
    answer = pairing.run(exchange.pc_file_exchange_file(
        _Request(state, query={"dispatch_id": dispatch}, method="GET")
    ))
    assert answer.status_code == 200 and answer.body == expected.encode("utf-8")
    _status, ref = _answer(pairing.run(exchange.pc_file_exchange_reference(
        _Request(state, body={"file_id": dispatch})
    )))
    assert _status == 200 and ref["text"] == expected


def test_ai_read_of_non_original_files_is_unchanged():
    expected_marker = b"PADIEM_PC_FILE_ERROR:binary_not_supported"
    for name, raw in FORMATS.items():
        executor, _sent = _executor()
        dispatch = _dispatch(original=False)
        outcome = executor._shape_read(dispatch, raw, 0.0)
        if name == "사진.jpg":
            assert outcome.exit_code == 0
        elif name == "메모.txt":
            # cp949 메모장 글은 원래 내용 그대로 UTF-8로 읽힌다.
            assert outcome.exit_code == 0
            assert outcome.body == raw.decode("cp949").encode("utf-8")
        else:
            assert outcome.exit_code == 1 and outcome.body == expected_marker, name


def test_a_wrong_digest_or_length_is_refused():
    raw = FORMATS["보고서.pdf"]
    executor, sent = _executor()
    dispatch = _dispatch(original=True, file_path="C:/Users/qa/보고서.pdf")
    executor.submit(dispatch, executor._shape_read(dispatch, raw, 0.0))
    header, _blob = _frame(sent[-1][1])
    row = {"dispatch_id": DISPATCH_ID, "kind": "read", "root_ref": "pc_files_read",
           "file_path": "C:/Users/qa/보고서.pdf", "tool_request_ref": ORIGINAL_REF,
           "command_id": "cmd-1"}
    bad_digest = {**_wire_from_frame(header, raw), "content_sha256": "0" * 64}
    resp, bundle = asyncio.run(projection._oracle_mesh_read_result_outcome(row, raw, bad_digest))
    assert resp is None and bundle["summary"] == "untrusted-result"
    bad_length = {**_wire_from_frame(header, raw), "content_bytes": len(raw) + 1}
    resp, bundle = asyncio.run(projection._oracle_mesh_read_result_outcome(row, raw, bad_length))
    assert resp is None and bundle["summary"] == "untrusted-result"


def test_a_binary_original_never_shows_its_bytes_in_chat():
    raw = b"%PDF-1.7 ASCII-looking raw bytes for test"
    executor, sent = _executor()
    dispatch = _dispatch(original=True, file_path="C:/Users/qa/보고서.pdf")
    executor.submit(dispatch, executor._shape_read(dispatch, raw, 0.0))
    header, blob = _frame(sent[-1][1])
    row = {"dispatch_id": DISPATCH_ID, "kind": "read", "root_ref": "pc_files_read",
           "file_path": "C:/Users/qa/보고서.pdf", "tool_request_ref": ORIGINAL_REF,
           "command_id": "cmd-1"}
    resp, bundle = asyncio.run(projection._oracle_mesh_read_result_outcome(
        row, blob, _wire_from_frame(header, raw),
    ))
    assert resp is None and bundle["read_blob"] == raw
    assert "ASCII-looking raw bytes" not in bundle["content"]
    assert bundle["read_output"] is None


def test_a_too_large_file_is_refused_with_clear_words(monkeypatch):
    dispatch = "dsp_" + "5" * 32
    state, _captured, _link, _ = _state(monkeypatch)
    _finished(state, dispatch_id=dispatch, kind="read",
              text=b"PADIEM_PC_FILE_ERROR:too_large", state_name="failed", termination="exited")
    status, body = _answer(pairing.run(exchange.pc_file_exchange_result(
        _Request(state, query={"dispatch_id": dispatch}, method="GET")
    )))
    assert status == 422 and body["error"]["code"] == "pc_file_too_large"
    assert "파일이 커서 가져올 수 없습니다." in body["error"]["message"]


def test_a_server_store_fault_stays_5xx(monkeypatch):
    dispatch = "dsp_" + "6" * 32
    state, _captured, _link, _ = _state(monkeypatch)
    _finished(state, dispatch_id=dispatch, kind="read",
              text=b"PADIEM_PC_FILE_ERROR:read_failed", state_name="failed", termination="exited")
    state.history_store.originals.pop(dispatch)
    state.history_store.dispatches[dispatch]["result_sha256"] = "f" * 64

    async def broken_read(**_kwargs):
        raise RuntimeError("store unreachable")

    state.history_store.read_oracle_mesh_original = broken_read
    status, body = _answer(pairing.run(exchange.pc_file_exchange_result(
        _Request(state, query={"dispatch_id": dispatch}, method="GET")
    )))
    assert status == 503 and body["error"]["code"] == "oracle_mesh_original_unavailable"


def test_real_durable_store_keeps_raw_original_bytes(tmp_path):
    from app.oracle_mesh_result_receipt import receive_result_attempt, store_result_attempt
    from app.oracle_mesh_result_projection import _oracle_mesh_read_result_outcome

    store, _bucket = mesh_fixture(tmp_path)
    asyncio.run(store.record_claw_run(
        user_id=STORE_OWNER, run_id=STORE_RUN, channel="web", action="pc_file_fetch",
        title="fetch", status="waiting", conversation_id=CONVERSATION, workspace_id="ws-1",
    ))
    row = asyncio.run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(
        kind="read", root_ref="pc_files_read", path_relative="보고서.pdf",
        file_path="C:/Users/qa/보고서.pdf", command_text=None,
        tool_request_ref=ORIGINAL_REF, tool_call_ref=ORIGINAL_REF,
    )))
    raw = FORMATS["보고서.pdf"]
    executor, sent = _executor()
    dispatch = _dispatch(original=True, file_path="C:/Users/qa/보고서.pdf")
    executor.submit(dispatch, executor._shape_read(dispatch, raw, 0.0))
    header, blob = _frame(sent[-1][1])
    dispatch_row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"],
    ))
    resp, bundle = asyncio.run(_oracle_mesh_read_result_outcome(
        dispatch_row, blob, {**header, "dispatch_id": row["dispatch_id"],
                             "nonce": NONCE, "node_ref": row["node_ref"]},
    ))
    assert resp is None and bundle["read_blob"] == raw
    # Claim the dispatch with the nonce the executor submitted.
    assert asyncio.run(store.claim_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(NONCE.encode()).hexdigest(),
    )) is True
    wire = {**header, "dispatch_id": row["dispatch_id"], "nonce": NONCE, "node_ref": row["node_ref"]}
    resp, claimed, stored_raw = asyncio.run(receive_result_attempt(store, wire, bundle))
    assert resp is None and stored_raw == raw
    message_id = "msg_ltr_" + "b" * 40
    asyncio.run(store_result_attempt(
        store, claimed, CONVERSATION, message_id, stored_raw, PC_ORIGINAL_FILE_MEDIA,
    ))
    asyncio.run(store.finish_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], outcome="done",
        receipt_ref=claimed["receipt_ref"], original_message_id=message_id,
    ))
    found = asyncio.run(store.read_oracle_mesh_original(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"], conversation_id=CONVERSATION,
        message_id=message_id, attempt_ref=claimed["receipt_ref"],
    ))
    assert found == (raw, hashlib.sha256(raw).hexdigest())


def test_helper_host_stores_raw_original_through_the_same_route(tmp_path):
    from app.oracle_mesh_result_routes import store_helper_result
    from app.pc_helper_result_store import _result as helper_result

    store, _bucket = mesh_fixture(tmp_path)
    async def batch(statements):
        return [await statement.run() for statement in statements]
    store.db.batch = batch
    asyncio.run(store._run("ALTER TABLE conversations ADD COLUMN deleted_at TEXT"))
    asyncio.run(store._run(
        "INSERT INTO users (id,auth_provider,provider_subject,email,display_name,picture_url,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        STORE_OWNER, "google", "sub-test", "test@example.invalid", "", "",
        "2027-01-01T00:00:00.000Z", "2027-01-01T00:00:00.000Z",
    ))
    asyncio.run(store._run(
        "INSERT INTO conversations (id,user_id,title,created_at,updated_at,product_scope) "
        "VALUES (?,?,?,?,?,?)",
        CONVERSATION, STORE_OWNER, "fetch", "2027-01-01T00:00:00.000Z",
        "2027-01-01T00:00:00.000Z", "chat",
    ))
    asyncio.run(store.record_claw_run(
        user_id=STORE_OWNER, run_id=STORE_RUN, channel="web", action="txt_read",
        title="fetch", status="waiting", conversation_id=CONVERSATION, workspace_id="ws-1",
    ))
    row = asyncio.run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(
        kind="read", root_ref="pc_files_read", path_relative="표.xlsx",
        file_path="C:/Users/qa/표.xlsx", command_text=None,
        tool_request_ref=ORIGINAL_REF, tool_call_ref=ORIGINAL_REF,
    )))
    raw = FORMATS["표.xlsx"]
    nonce = "a" * 64
    assert asyncio.run(store.claim_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest(),
    )) is True
    job = {
        "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"],
        "kind": "read", "status": "ok", "exit_code": 0,
        "stdout_sha256": hashlib.sha256(raw).hexdigest(),
        "stderr_sha256": hashlib.sha256(b"").hexdigest(),
        "tool_request_ref": ORIGINAL_REF,
    }
    built = helper_result(job, {"dispatch_id": row["dispatch_id"], "node_ref": row["node_ref"]}, raw, b"")
    assert built is not None and built[1] == raw
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=store, oracle_mesh_return_source=None, pc_device_pairing_store=None,
    )))
    answer = asyncio.run(store_helper_result(request, store, built[0], built[1]))
    assert answer.status_code == 200, (answer.body, built[0])
    message = asyncio.run(store._first(
        "SELECT id, content FROM messages WHERE conversation_id=? ORDER BY sequence_number DESC LIMIT 1",
        CONVERSATION,
    ))
    assert message is not None and raw[:8].decode("latin-1") not in message["content"]
    stored = asyncio.run(store.read_oracle_mesh_original(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"], conversation_id=CONVERSATION,
        message_id=message["id"],
    ))
    assert stored == (raw, hashlib.sha256(raw).hexdigest())


def test_a_refused_member_file_fetch_sends_nothing_to_the_pc(monkeypatch):
    state, captured, _link, _ = _state(monkeypatch)
    status, body = _answer(pairing.run(exchange.pc_file_exchange_fetch(
        _Request(state, body={"path": "C:/Windows/System32/drivers/etc/hosts"})
    )))
    assert status == 422 and body["error"]["code"] == "oracle_mesh_file_path_invalid"
    assert captured == []


def test_browse_and_find_are_dispatched_as_commands(monkeypatch):
    state, _captured, link_id, _ = _state(monkeypatch)
    pairing.run(exchange.pc_file_exchange_browse(
        _Request(state, body={"link_id": link_id, "path": "."})
    ))
    assert state.history_store.dispatches[next(iter(state.history_store.dispatches))]["kind"] == "command"
    state2, _captured2, link2, _ = _state(monkeypatch)
    pairing.run(exchange.pc_file_exchange_find(
        _Request(state2, body={"link_id": link2, "name": "report"})
    ))
    assert state2.history_store.dispatches[next(iter(state2.history_store.dispatches))]["kind"] == "command"


def test_a_reference_read_decodes_cp949_korean(monkeypatch):
    from padiem_ai_core.pc_file_result import original_for_transport

    dispatch = "dsp_" + "8" * 32
    state, _captured, _link, _ = _state(monkeypatch)
    expected = "다은 의원의 회의 인사말입니다"
    _finished(state, dispatch_id=dispatch, kind="read", text=expected.encode("cp949"))
    state.history_store.dispatches[dispatch]["file_path"] = "C:/Users/qa/cp949.txt"
    state.history_store.dispatches[dispatch]["tool_request_ref"] = "orig_run-5895:pc_file_exchange:" + "a" * 24
    state.history_store.originals[dispatch] = original_for_transport(expected.encode("cp949"))
    state.history_store.dispatches[dispatch]["result_sha256"] = hashlib.sha256(
        state.history_store.originals[dispatch]
    ).hexdigest()
    status, body = _answer(pairing.run(exchange.pc_file_exchange_reference(
        _Request(state, body={"file_id": dispatch})
    )))
    assert status == 200 and body["text"] == expected
