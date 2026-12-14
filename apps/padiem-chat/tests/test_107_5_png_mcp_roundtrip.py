"""Large synthetic PNG results through the read and MCP response boundaries."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from _support.mcp_gateway_transport import gateway, post  # noqa: F401
from _support.pc_read_dispatch import (
    DEVICE, OWNER, READ_CALL, RUN, SUBJECT, _History, _SignedRequest, _state,
)
from app import member_grade_access, oracle_mesh_read_return_routes as routes
from kagent.local_agent_pc_image_transport import image_for_transport
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS


ROOT = Path(__file__).resolve().parents[3]
ENGINE = ROOT / "apps" / "padiem-ai-engine"
SCOPE = {"version": 1, "requested": "files", "admitted": "files",
         "source": "declared", "ops": ["list", "read"], "app_id": "padiem-chat"}


@pytest.fixture(autouse=True)
def clear_grade_cache():
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
    yield
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()


def make_png(side):
    pixels = random.Random(side).randbytes(side * side * 3)
    stream = io.BytesIO()
    Image.frombytes("RGB", (side, side), pixels).save(stream, format="PNG")
    return stream.getvalue()


def read_result(monkeypatch, image, mime="image/png", *, content_is_image=None, wire_content=None):
    history = _History()
    state = _state(monkeypatch, history)

    def call(mode, **values):
        payload = {"subject_id": SUBJECT, "run_id": RUN, "mode": mode, **values}
        if mode == "job_start":
            payload["device_id"] = DEVICE
        request = _SignedRequest(state, payload, scope=SCOPE)
        response = asyncio.run(routes.oracle_mesh_engine_chat_files_call(request))
        assert response.status_code == 200, response.body
        return json.loads(response.body)

    started = call("job_start", operation={"op": "read", "path": "picture.png"},
                   tool_call_ref=READ_CALL)
    job = started["result"]["job_id"]
    envelope = f"PADIEM_IMAGE_CONTENT:{mime}:" + base64.b64encode(image).decode("ascii")
    encoded = (envelope if wire_content is None else wire_content).encode("utf-8")
    history.rows[job].update(state="done", termination="exited", exit_code=0,
                             result_sha256=hashlib.sha256(encoded).hexdigest())
    history.originals[job] = encoded
    if content_is_image is not None:
        history.rows[job]["content_is_image"] = content_is_image
    return call("result", dispatch_id=job)["dispatch"]


ENGINE_PROJECTION = r'''
import asyncio, json, sys
from app.claw_pc_query_step_driver import _project_pc_file_result
from app.pc_gateway_action import PcGatewayAction

final = json.load(sys.stdin)
async def main():
    output = await _project_pc_file_result(
        op="read", path="picture.png", final=final,
        dispatch_id=final["dispatch_id"], granted=(), service=None,
        request_factory=None, secret=None, owner=None,
        emit_progress=lambda *_: None, first_chunk=None, first_chunk_fallback=None)
    action = PcGatewayAction({"version": 1, "source": "mcp", "token_id": "fixture",
        "request_id": "fixture", "tool_id": "claw.pc.read_file",
        "arguments": {"path": "picture.png"}})
    action.selected = True
    decision = action.decision([{"tool_id": "claw.pc.read_file", "output": output}])
    return json.loads(decision["answer"])
sys.stdout.buffer.write(json.dumps(asyncio.run(main()), ensure_ascii=False).encode("utf-8"))
'''


def engine_answer(dispatch):
    result = subprocess.run(
        [sys.executable, "-c", ENGINE_PROJECTION], cwd=ENGINE,
        input=json.dumps(dispatch).encode("utf-8"), capture_output=True, check=True,
    )
    return json.loads(result.stdout)


def set_grade(monkeypatch, admin):
    async def authority(_request, _user_id):
        return admin

    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
    monkeypatch.setattr(member_grade_access, "is_model_admin", authority)


def call_mcp(gateway, monkeypatch, outcome, *, admin=False):
    set_grade(monkeypatch, admin)

    async def executor(*_args, **_kwargs):
        return outcome

    gateway.app.state.mcp_gateway_executor = executor
    response = post(gateway, "tools/call", params={
        "name": "pc_read", "arguments": {"path": "picture.png"},
    })
    assert response.status_code == 200
    return response.json()["result"], len(response.content)


def test_explicit_text_containing_valid_image_envelope_stays_text(gateway, monkeypatch):
    set_grade(monkeypatch, False)
    png = make_png(16)
    text = "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(png).decode("ascii")
    dispatch = read_result(monkeypatch, png, content_is_image=False)
    assert dispatch["output"] == text
    assert "_pc_image" not in dispatch
    assert dispatch["content_is_image"] is False
    outcome = engine_answer(dispatch)
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is False
    assert not any(block["type"] == "image" for block in result["content"])
    assert result["structuredContent"]["output"]["content"] == text


def test_explicit_text_stored_output_never_becomes_an_image(gateway, monkeypatch):
    png = make_png(16)
    text = "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(png).decode("ascii")
    digest = hashlib.sha256(text.encode()).hexdigest()
    dispatch = {"dispatch_id": "fixture", "output": text, "content_is_image": False,
        "termination": "exited", "exit_code": 0, "result_sha256": digest,
        "content_sha256": digest, "content_bytes": len(text.encode()),
        "_pc_image": {"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode()},
        "output_ref": {"handle": "a" * 64, "size": len(text.encode()),
                       "head": text, "tail": "", "truncated": False}}
    outcome = engine_answer(dispatch)
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is False
    assert not any(block["type"] == "image" for block in result["content"])
    assert result["structuredContent"]["output"]["output"] == text
    assert result["structuredContent"]["output"]["content_sha256"] == digest
    assert result["structuredContent"]["output"]["content_bytes"] == len(text.encode())


def test_tagged_image_does_not_leak_duplicate_image_block(gateway, monkeypatch):
    data = base64.b64encode(make_png(16)).decode("ascii")
    image = {"type": "image", "mimeType": "image/png", "data": data}
    outcome = {"status": "completed", "answer": "file read", "content_is_image": True,
               "_pc_image": image, "output": {"_pc_image": dict(image)}}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is False
    assert len([block for block in result["content"] if block["type"] == "image"]) == 1
    assert data not in json.dumps(result["structuredContent"])
    assert "content_is_image" not in json.dumps(result["structuredContent"])


def test_explicit_text_wins_over_conflicting_image_block(gateway, monkeypatch):
    text = "PADIEM_IMAGE_CONTENT:image/png:aGVsbG8="
    outcome = {"status": "completed", "answer": "file read", "output": {
        "content_is_image": False, "content": text,
        "_pc_image": {"type": "image", "mimeType": "image/png", "data": "aGVsbG8="}}}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is False
    assert not any(block["type"] == "image" for block in result["content"])
    assert result["structuredContent"]["output"]["content"] == text


@pytest.mark.parametrize("case", ["bad_frame", "bad_base64", "bad_image", "wrong_mime"])
def test_tagged_invalid_image_fails_without_reflecting_wire(gateway, monkeypatch, case):
    set_grade(monkeypatch, False)
    png = make_png(16)
    wire = {
        "bad_frame": "not-an-image-envelope",
        "bad_base64": "PADIEM_IMAGE_CONTENT:image/png:not!base64",
        "bad_image": "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(b"not a PNG").decode("ascii"),
        "wrong_mime": "PADIEM_IMAGE_CONTENT:image/jpeg:" + base64.b64encode(png).decode("ascii"),
    }[case]
    dispatch = read_result(monkeypatch, png, content_is_image=True, wire_content=wire)
    assert dispatch["_pc_image"]["type"] == "error"
    assert "보내지 못" in dispatch["output"]
    assert wire not in json.dumps(dispatch, ensure_ascii=False)
    outcome = {"status": "completed", "answer": "파일을 읽었습니다.", "output": dispatch}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is True
    assert not any(block["type"] == "image" for block in result["content"])
    assert "보내지 못" in result["content"][0]["text"]
    assert wire not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("side", [512, 836])
@pytest.mark.parametrize("content_is_image", [None, True])
def test_large_png_read_reaches_mcp_as_bounded_image(gateway, monkeypatch, side, content_is_image):
    set_grade(monkeypatch, False)
    png = make_png(side)
    assert side * side * 3 <= len(png)
    dispatch = read_result(monkeypatch, png, content_is_image=content_is_image)
    assert dispatch["_pc_image"]["type"] == "image"
    outcome = engine_answer(dispatch)
    assert outcome["status"] == "completed"
    result, reply_bytes = call_mcp(gateway, monkeypatch, outcome)
    images = [block for block in result["content"] if block["type"] == "image"]
    assert not result["isError"]
    assert len(images) == 1
    image = images[0]
    decoded = base64.b64decode(image["data"], validate=True)
    assert len(decoded) <= MEMBER_LIMITS.image_byte_cap
    assert len(image["data"]) <= 4 * ((MEMBER_LIMITS.image_byte_cap + 2) // 3)
    assert len(decoded) < len(png)
    assert image["mimeType"] == "image/jpeg"
    assert image["data"] not in json.dumps(result["structuredContent"])
    with Image.open(io.BytesIO(decoded)) as delivered:
        delivered.verify()
    print(f"input_png={len(png)} image_bytes={len(decoded)} base64_bytes={len(image['data'])} mcp_bytes={reply_bytes}")


@pytest.mark.parametrize("side", [512, 836])
@pytest.mark.parametrize("content_is_image", [None, True])
def test_admin_preserves_actual_pc_read_result_in_mcp(gateway, monkeypatch, side, content_is_image):
    set_grade(monkeypatch, True)
    png = make_png(side)
    dispatch = read_result(monkeypatch, png, content_is_image=content_is_image)
    assert dispatch["read_unbounded"] is True
    outcome = engine_answer(dispatch)
    result, reply_bytes = call_mcp(gateway, monkeypatch, outcome, admin=True)
    images = [block for block in result["content"] if block["type"] == "image"]
    assert not result["isError"]
    assert len(images) == 1
    assert images[0]["mimeType"] == "image/png"
    assert base64.b64decode(images[0]["data"], validate=True) == png
    assert images[0]["data"] not in json.dumps(result["structuredContent"])
    print(f"admin_input_png={len(png)} base64_bytes={len(images[0]['data'])} mcp_bytes={reply_bytes}")


def test_large_png_with_pc_preview_reaches_mcp(gateway, monkeypatch):
    set_grade(monkeypatch, False)
    png = make_png(836)
    wire, mime = image_for_transport(png, "image/png")
    assert mime == "image/jpeg"
    assert len(wire) < len(png)
    dispatch = read_result(monkeypatch, wire, mime)
    outcome = engine_answer(dispatch)
    result, reply_bytes = call_mcp(gateway, monkeypatch, outcome)
    images = [block for block in result["content"] if block["type"] == "image"]
    assert not result["isError"]
    assert len(images) == 1
    decoded = base64.b64decode(images[0]["data"], validate=True)
    assert len(decoded) <= MEMBER_LIMITS.image_byte_cap
    print(f"pc_png={len(png)} pc_preview={len(wire)} image_bytes={len(decoded)} mcp_bytes={reply_bytes}")


@pytest.mark.parametrize("case", ["plain", "prefix_text", "image", "invalid", "oversized", "null"])
def test_legacy_mcp_response_wire_is_unchanged(gateway, monkeypatch, case):
    set_grade(monkeypatch, False)
    outcomes = {
        "plain": {"status": "completed", "answer": "file read", "output": {"content": "ordinary text"}},
        "prefix_text": {"status": "completed", "answer": "file read", "output": {"content": "PADIEM_IMAGE_CONTENT:image/png:not!base64"}},
        "image": {"status": "completed", "answer": "file read", "_pc_image": {"type": "image", "mimeType": "image/png", "data": "aW1hZ2U="}},
        "invalid": {"status": "completed", "answer": "file read", "_pc_image": {"type": "image", "mimeType": "image/png", "data": "invalid!"}},
        "oversized": {"status": "completed", "answer": "file read", "_pc_image": {"type": "image", "mimeType": "image/png", "data": base64.b64encode(b"x" * (MEMBER_LIMITS.image_byte_cap + 1)).decode("ascii")}},
        "null": {"status": "completed", "answer": "file read", "_pc_image": None},
    }
    async def executor(*_args, **_kwargs):
        return outcomes[case]
    gateway.app.state.mcp_gateway_executor = executor
    response = post(gateway, "tools/call", params={"name": "pc_read", "arguments": {"path": "picture.png"}})
    assert response.status_code == 200
    expected = {
        "plain": "ef989af5a32df37fa13ac4e36ec6063efd2f633aeea8631ea362ea8e2cde23cb",
        "prefix_text": "7c8ce4e80823f5fc914cc25a96091e026b0613cb1b5952e807b2f4868cfbd6c7",
        "image": "7e88461480f40c636446758b6b378599e917744ee5d3ccc1cf1fa43c200a2561",
        "invalid": "812b5ecd121027e6b7205366a54c86245a7ba03ecc60f0d70493fc0586d4c26f",
        "oversized": "ab4c3855abe209839a7384649ccdbb9a4cca92c69be17954d454d4adaa1c94f2",
        "null": "422651d38a4a29195af95aeb8acdf5df22a2ab3c0e3d1f51a5795c20cd62a8ab",
    }
    assert hashlib.sha256(response.content).hexdigest() == expected[case]


def test_gateway_refused_oversized_image_has_clear_explanation(gateway, monkeypatch):
    data = base64.b64encode(b"x" * (MEMBER_LIMITS.image_byte_cap + 1)).decode("ascii")
    outcome = {"status": "completed", "answer": "이미지 파일을 읽었습니다.", "content_is_image": True,
               "_pc_image": {"type": "image", "mimeType": "image/png", "data": data}}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is True
    assert not any(item["type"] == "image" for item in result["content"])
    assert "보내지 못" in result["content"][0]["text"]
    assert result["structuredContent"]["code"] == "pc_image_size_limit_exceeded"


def test_invalid_image_data_gets_a_failure_explanation(gateway, monkeypatch):
    outcome = {"status": "completed", "answer": "이미지 파일을 읽었습니다.", "content_is_image": True,
               "_pc_image": {"type": "image", "mimeType": "image/png", "data": "invalid!"}}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is True
    assert not any(item["type"] == "image" for item in result["content"])
    assert "보내지 못" in result["content"][0]["text"]
    assert result["structuredContent"]["code"] == "pc_image_size_limit_exceeded"


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("bad_block", [
    None, "not-an-image", {"type": "unknown"}, {},
    {"type": "image", "data": "YQ=="}, {"type": "image", "mimeType": "image/png"},
])
def test_malformed_image_block_is_not_silently_dropped(gateway, monkeypatch, bad_block, nested):
    outcome: dict[str, object] = {"status": "completed", "answer": "이미지 파일을 읽었습니다.", "content_is_image": True}
    if nested:
        outcome["output"] = {"_pc_image": bad_block}
    else:
        outcome["_pc_image"] = bad_block
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is True
    assert not any(item["type"] == "image" for item in result["content"])
    assert "보내지 못" in result["content"][0]["text"]


def test_engine_failure_code_has_clear_explanation(gateway, monkeypatch):
    outcome = {"status": "failed", "code": "pc_image_size_limit_exceeded", "answer": "generic failure", "content_is_image": True}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is True
    assert "보내지 못" in result["content"][0]["text"]
    assert result["structuredContent"]["code"] == "pc_image_size_limit_exceeded"


def test_other_read_failure_keeps_its_original_answer(gateway, monkeypatch):
    outcome = {"status": "failed", "answer": "different failure", "output": {"stage": "other_error"}}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"] is True
    assert result["structuredContent"]["answer"] == "different failure"


def test_uncompressible_image_error_is_not_silent_at_final_gateway(gateway, monkeypatch):
    set_grade(monkeypatch, False)
    png = make_png(512)
    def broken_open(*_args, **_kwargs):
        raise OSError("synthetic decoder failure")
    monkeypatch.setattr(Image, "open", broken_open)
    dispatch = read_result(monkeypatch, png, content_is_image=True)
    assert dispatch["_pc_image"]["type"] == "error"
    outcome = {"status": "completed", "answer": "PC 작업 결과를 확인했습니다.", "output": dispatch}
    result, _ = call_mcp(gateway, monkeypatch, outcome)
    assert result["isError"]
    assert not any(block["type"] == "image" for block in result["content"])
    assert "보내지 못했습니다" in json.dumps(result["content"], ensure_ascii=False)
    assert result["structuredContent"]["code"] == "pc_image_size_limit_exceeded"
