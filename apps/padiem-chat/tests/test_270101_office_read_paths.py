"""AI document reads through the real executor, helper, storage and conversion paths."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from _support.mesh_dispatch import (
    CONVERSATION, OWNER as STORE_OWNER, RUN as STORE_RUN,
    _dispatch_kwargs, fixture as mesh_fixture,
)
from _support.pc_read_dispatch import (
    OWNER as READ_OWNER, SUBJECT, RUN as READ_RUN, ROOT as READ_ROOT,
    _History, _SignedRequest, _base_payload, _state as read_state,
)
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_result_projection as projection
from app import oracle_mesh_result_routes as result_routes
from app.claw_local_task_result_projection import result_message_id
from app.oracle_mesh_engine_files import _engine_pc_files_call
from app.oracle_mesh_engine_output import _engine_pc_result_body
from app.oracle_mesh_result_receipt import receive_result_attempt, store_result_attempt
from app.pc_helper_result_store import _result as helper_result
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutor,
)
from padiem_ai_core.output_store import OutputStore
from padiem_ai_core.pc_file_result import PC_ORIGINAL_FILE_MEDIA
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

SUFFIXES = ("docx", "xlsx", "pdf", "hwpx")
EXPECTED = {
    "docx": "DOCX 본문 270101",
    "xlsx": "XLSX 값 270101",
    "pdf": "PDF sentence 270101",
    "hwpx": "HWPX 원문 270101",
}


def _document_bytes(suffix: str) -> bytes:
    if suffix == "docx":
        output = BytesIO()
        with ZipFile(output, "w", ZIP_DEFLATED) as archive:
            archive.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>" + EXPECTED[suffix] + "</w:t></w:r></w:p></w:body></w:document>",
            )
        return output.getvalue()
    if suffix == "hwpx":
        output = BytesIO()
        with ZipFile(output, "w", ZIP_DEFLATED) as archive:
            archive.writestr(
                "Contents/section0.xml",
                '<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/paragraph">'
                "<hs:p><hs:run><hs:t>" + EXPECTED[suffix] + "</hs:t></hs:run></hs:p></hs:sec>",
            )
        return output.getvalue()
    if suffix == "xlsx":
        from openpyxl import Workbook

        book = Workbook()
        book.active.append([EXPECTED[suffix]])
        output = BytesIO()
        book.save(output)
        return output.getvalue()
    pytest.importorskip("fitz")
    import fitz

    pdf = BytesIO()
    document = fitz.open()
    document.new_page().insert_text((72, 72), EXPECTED[suffix])
    document.save(pdf)
    document.close()
    return pdf.getvalue()


def _chat_read_ref(monkeypatch, suffix: str) -> str:
    history = _History()
    state = read_state(monkeypatch, history=history)
    state.oracle_mesh_legacy_map_lane = False

    async def owner_links(*, user_id):
        if user_id != READ_OWNER:
            return []
        return [{
            "link_id": "link-owner", "mesh_node_id": "node-1", "state": "active",
            "roots": [{"root_ref": "pcroot_test", "label": "MeshCentralTrial",
                       "path": READ_ROOT, "state": "active"}],
        }]

    state.pc_device_pairing_store.links_for_owner = owner_links
    captured: dict[str, str] = {}

    async def fake_pc_send(request, *, wire, trusted_owner, tool_call_ref,
                           target, root, relative, **kwargs):
        captured["tool_call_ref"] = tool_call_ref
        return _json_response({"ok": True, "dispatch": {
            "dispatch_id": "dsp-doc", "run_id": READ_RUN,
            "state": "pending", "expires_at": "2099-01-01T00:00:00Z", "kind": "read",
        }})

    monkeypatch.setattr("app.oracle_mesh_engine_files.dispatch_oracle_mesh_file_read_intent", fake_pc_send)
    monkeypatch.setattr(mesh_dispatch, "_resolve_memory_workspace", lambda *a: "connector-ws-1")
    payload = _base_payload(
        subject_id=SUBJECT, run_id=READ_RUN, op="read",
        path=READ_ROOT + "/sample." + suffix,
        tool_call_ref=READ_RUN + ":read_file:" + "a" * 24, device_id=None,
    )
    response = asyncio.run(_engine_pc_files_call(_SignedRequest(state, payload), product="chat"))
    assert response.status_code == 200, response.body
    return captured["tool_call_ref"]


def _json_response(body: dict) -> SimpleNamespace:
    import json as _json
    from starlette.responses import JSONResponse
    return JSONResponse(body)


def _setup_store(tmp_path, ref: str, suffix: str, nonce: str):
    store, bucket = mesh_fixture(tmp_path)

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
        CONVERSATION, STORE_OWNER, "read", "2027-01-01T00:00:00.000Z",
        "2027-01-01T00:00:00.000Z", "chat",
    ))
    asyncio.run(store.record_claw_run(
        user_id=STORE_OWNER, run_id=STORE_RUN, channel="web", action="txt_read",
        title="read", status="waiting", conversation_id=CONVERSATION, workspace_id="ws-1",
    ))
    row = asyncio.run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(
        kind="read", root_ref="pc_files_read", path_relative="sample." + suffix,
        file_path=READ_ROOT + "/sample." + suffix, command_text=None,
        tool_request_ref=ref, tool_call_ref=ref,
    )))
    assert asyncio.run(store.claim_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest(),
    )) is True
    return store, bucket, row


def _executor_with_raw(raw: bytes):
    sent: list = []

    class ReadPort:
        def read_bytes(self, **_kwargs):
            return raw

    def transport(path, payload):
        sent.append((path, payload))
        return 200, {"ok": True}

    executor = OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret="fixture-channel-secret-0123456789",
        read_port=ReadPort(), command_port=None, desktop_port=None, transport=transport,
        queue_origin="https://queue.invalid", helper_results=True,
    )
    return executor, sent


def _frame(payload: bytes) -> tuple[dict, bytes]:
    assert isinstance(payload, bytes)
    size = int.from_bytes(payload[:4], "big")
    return json.loads(payload[4:4 + size]), payload[4 + size:]


def _engine_output(store, dispatch_row: dict) -> dict:
    result, error = asyncio.run(_engine_pc_result_body(
        store, uid=STORE_OWNER, payload={"subject_id": "sub-test", "run_id": STORE_RUN},
        dispatch=dispatch_row, run={"conversation_id": CONVERSATION},
        device_id=None, mode="result", limits=MEMBER_LIMITS,
    ))
    assert error is None, error.body
    return result


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_ai_document_read_executor_to_engine(monkeypatch, tmp_path, suffix):
    raw = _document_bytes(suffix)
    ref = _chat_read_ref(monkeypatch, suffix)
    nonce = "n" * 32
    store, _bucket, row = _setup_store(tmp_path, ref, suffix, nonce)
    dispatch_row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"],
    ))
    executor, sent = _executor_with_raw(raw)
    dispatch = OracleMeshDispatch(
        dispatch_id=row["dispatch_id"], nonce=nonce, node_ref=row["node_ref"],
        file_path=READ_ROOT + "/sample." + suffix, command_id=row["command_id"],
        run_id=STORE_RUN, kind="read", tool_request_ref=dispatch_row["tool_request_ref"],
    )
    outcome = executor.execute(dispatch)
    assert outcome.exit_code == 0, (suffix, outcome.body)
    executor.submit(dispatch, outcome)
    header, blob = _frame(sent[-1][1])
    assert blob == raw
    assert header["content_blob_media_type"] == PC_ORIGINAL_FILE_MEDIA
    wire = {**header, "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"]}
    resp, bundle = asyncio.run(projection._oracle_mesh_read_result_outcome(dispatch_row, blob, wire))
    assert resp is None, resp.body
    assert bundle["read_blob"] == raw
    resp, claimed, stored_raw = asyncio.run(receive_result_attempt(store, wire, bundle))
    assert resp is None and stored_raw == raw
    message_id = result_message_id(
        conversation_id=CONVERSATION, command_id=row["command_id"], revision_ref=row["revision_ref"],
    )
    asyncio.run(store_result_attempt(
        store, claimed, CONVERSATION, message_id, stored_raw, PC_ORIGINAL_FILE_MEDIA,
    ))
    asyncio.run(store.finish_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], outcome="done",
        receipt_ref=claimed["receipt_ref"], original_message_id=message_id,
    ))
    final_row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"],
    ))
    result = _engine_output(store, final_row)
    assert EXPECTED[suffix] in result["output"]
    assert "PADIEM_PC_FILE_ERROR" not in result["output"]


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_ai_document_read_helper_queue_chat_to_engine(monkeypatch, tmp_path, suffix):
    raw = _document_bytes(suffix)
    ref = _chat_read_ref(monkeypatch, suffix)
    nonce = "m" * 32
    store, _bucket, row = _setup_store(tmp_path, ref, suffix, nonce)
    job = {
        "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"],
        "kind": "read", "status": "ok", "exit_code": 0,
        "stdout_b64": base64.b64encode(raw).decode("ascii"),
        "stdout_sha256": hashlib.sha256(raw).hexdigest(),
        "stderr_b64": "", "stderr_sha256": hashlib.sha256(b"").hexdigest(),
        "tool_request_ref": ref,
    }
    built = helper_result(job, {"dispatch_id": row["dispatch_id"], "node_ref": row["node_ref"]}, raw, b"")
    assert built is not None
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=store, oracle_mesh_return_source=None, pc_device_pairing_store=None,
    )))
    answer = asyncio.run(result_routes.store_helper_result(request, store, built[0], built[1]))
    assert answer.status_code == 200, answer.body
    message = asyncio.run(store._first(
        "SELECT id FROM messages WHERE conversation_id=? ORDER BY sequence_number DESC LIMIT 1",
        CONVERSATION,
    ))
    assert message is not None
    final_row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"],
    ))
    result = _engine_output(store, final_row)
    assert EXPECTED[suffix] in result["output"]
    assert "PADIEM_PC_FILE_ERROR" not in result["output"]


def _long_text(prefix: str, middle: str, suffix: str, total: int = 20_000) -> str:
    filler = total - len(prefix) - len(middle) - len(suffix)
    left = filler // 2
    return prefix + "가" * left + middle + "나" * (filler - left) + suffix


def _lane_docx(text: str) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>" + text + "</w:t></w:r></w:p></w:body></w:document>",
        )
    return output.getvalue()


def _lane_xlsx() -> bytes:
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["번호", "값"])
    for i in range(1, 1201):
        sheet.append([i, f"값-{i}"])
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def _attach_long_output(store, tmp_path):
    outputs = OutputStore(tmp_path / "lane-outputs")

    async def store_pc_output(*, user_id, subject_id, run_id, device_id,
                              dispatch_id="", content, source=""):
        owner = f"{user_id}|{subject_id}|{run_id}|{device_id}"
        return outputs.store(content, owner=owner, source=source or "test")

    store.store_pc_output = store_pc_output


def _engine_output_long(store, dispatch_row: dict) -> dict:
    result, error = asyncio.run(_engine_pc_result_body(
        store, uid=STORE_OWNER, payload={"subject_id": "sub-test", "run_id": STORE_RUN},
        dispatch=dispatch_row, run={"conversation_id": CONVERSATION},
        device_id="dev", mode="result", limits=MEMBER_LIMITS,
    ))
    assert error is None, error.body
    return result


def _lane_helper(tmp_path, monkeypatch, raw: bytes, suffix: str) -> dict:
    ref = _chat_read_ref(monkeypatch, suffix)
    nonce = "m" * 32
    store, _bucket, row = _setup_store(tmp_path, ref, suffix, nonce)
    _attach_long_output(store, tmp_path)
    job = {
        "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"],
        "kind": "read", "status": "ok", "exit_code": 0,
        "stdout_b64": base64.b64encode(raw).decode("ascii"),
        "stdout_sha256": hashlib.sha256(raw).hexdigest(),
        "stderr_b64": "", "stderr_sha256": hashlib.sha256(b"").hexdigest(),
        "tool_request_ref": ref,
    }
    built = helper_result(job, {"dispatch_id": row["dispatch_id"], "node_ref": row["node_ref"]}, raw, b"")
    assert built is not None
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=store, oracle_mesh_return_source=None, pc_device_pairing_store=None,
    )))
    answer = asyncio.run(result_routes.store_helper_result(request, store, built[0], built[1]))
    assert answer.status_code == 200, answer.body
    final_row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"]))
    return _engine_output_long(store, final_row)


def _lane_executor(tmp_path, monkeypatch, raw: bytes, suffix: str) -> dict:
    ref = _chat_read_ref(monkeypatch, suffix)
    nonce = "n" * 32
    store, _bucket, row = _setup_store(tmp_path, ref, suffix, nonce)
    _attach_long_output(store, tmp_path)
    dispatch_row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"]))
    executor, sent = _executor_with_raw(raw)
    dispatch = OracleMeshDispatch(
        dispatch_id=row["dispatch_id"], nonce=nonce, node_ref=row["node_ref"],
        file_path=READ_ROOT + "/sample." + suffix, command_id=row["command_id"],
        run_id=STORE_RUN, kind="read", tool_request_ref=dispatch_row["tool_request_ref"],
    )
    outcome = executor.execute(dispatch)
    assert outcome.exit_code == 0, (suffix, outcome.body)
    executor.submit(dispatch, outcome)
    header, blob = _frame(sent[-1][1])
    assert blob == raw
    assert header["content_blob_media_type"] == PC_ORIGINAL_FILE_MEDIA
    wire = {**header, "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"]}
    resp, bundle = asyncio.run(projection._oracle_mesh_read_result_outcome(dispatch_row, blob, wire))
    assert resp is None, resp.body
    resp, claimed, stored_raw = asyncio.run(receive_result_attempt(store, wire, bundle))
    assert resp is None, resp.body
    message_id = result_message_id(
        conversation_id=CONVERSATION, command_id=row["command_id"], revision_ref=row["revision_ref"],
    )
    asyncio.run(store_result_attempt(
        store, claimed, CONVERSATION, message_id, stored_raw, PC_ORIGINAL_FILE_MEDIA,
    ))
    asyncio.run(store.finish_oracle_mesh_dispatch(
        dispatch_id=row["dispatch_id"], outcome="done",
        receipt_ref=claimed["receipt_ref"], original_message_id=message_id,
    ))
    final_row = asyncio.run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=STORE_OWNER, dispatch_id=row["dispatch_id"]))
    return _engine_output_long(store, final_row)


@pytest.mark.parametrize("lane", ["helper", "executor"])
def test_long_docx_preview_note_arrives_through_both_real_lanes(tmp_path, monkeypatch, lane):
    raw = _lane_docx(_long_text("BEGIN-LANE|", "|MIDDLE-LANE|", "|END-LANE|"))
    result = (_lane_helper if lane == "helper" else _lane_executor)(
        tmp_path, monkeypatch, raw, "docx")
    output = result["output"]
    assert "BEGIN-LANE" in output and "END-LANE" in output
    assert "전체 20,000자" in output and "offset=1638" in output
    assert "claw.pc.read_file_chunk" in output


@pytest.mark.parametrize("lane", ["helper", "executor"])
def test_long_xlsx_sheet_rows_note_arrives_through_both_real_lanes(tmp_path, monkeypatch, lane):
    raw = _lane_xlsx()
    result = (_lane_helper if lane == "helper" else _lane_executor)(
        tmp_path, monkeypatch, raw, "xlsx")
    output = result["output"]
    assert "[시트 목록]" in output and "Data" in output
    assert "1200행" in output and 'range="A502:B1201"' in output
    assert "claw.pc.read_file_chunk" in output
