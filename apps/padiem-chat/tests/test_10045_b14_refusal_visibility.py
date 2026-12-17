"""#10045: B14's refusal reason reaches the Chat log and splits the user copy.

B14 answers a refusal with its own code in the body (``error.code``, and
``no_safe_route`` also carries ``error.reason_code``) plus ``error.request_id``.
The shared Core execution client collapses every 4xx/5xx into its own upstream
class, so Chat records those two bounded identifiers itself: one log line with
only the code and the B14 request id, and a second fixed user sentence for a
refusal that proves the route or model is missing. The public error code and
status stay exactly as before, and an unknown or missing code keeps the copy it
already had.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path

import httpx
import pytest

from app import request_telemetry
from app.attachments import ImageAttachment
from app.b14_client import (
    B14_ROUTE_NOT_READY_MESSAGE,
    B14Client,
    ChatRuntimeError,
    _b14_refusal_code,
    _b14_refusal_request_id,
)
from app.config import Settings
from app.model_policy import FREE_B14_MODEL_ID
from app.task_modes import get_task_mode

MESSAGES = [{"role": "user", "content": "안녕하세요"}]
TRACE_ID = "req_10045_trace_id"
OLD_SERVER_COPY = "AI 모델 제공자 측에서 일시적 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."
OLD_ROUTE_COPY = "현재 AI 모델이 요청을 처리할 수 없습니다. 잠시 후 다시 시도해 주세요."
STATIC = Path(__file__).resolve().parents[1] / "static"


class Observed:
    """Captured ``ai_stage`` events for one traced call."""

    def __init__(self, monkeypatch):
        self.events: list[dict[str, object]] = []
        monkeypatch.setattr(request_telemetry, "default_emitter", self.events.append)
        self._token = request_telemetry._CURRENT_REQUEST_ID.set(TRACE_ID)

    def close(self) -> None:
        request_telemetry._CURRENT_REQUEST_ID.reset(self._token)

    @property
    def refusals(self) -> list[dict[str, object]]:
        return [item for item in self.events if item.get("stage") == "b14.refusal"]


@pytest.fixture
def observed(monkeypatch):
    capture = Observed(monkeypatch)
    try:
        yield capture
    finally:
        capture.close()


def _settings() -> Settings:
    return Settings(
        runtime_mode="b14",
        b14_base_url="https://b14.example",
        live_enabled=True,
    )


def _transport(status: int, body: bytes):
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers={"content-type": "application/json"})

    return httpx.MockTransport(handler)


def _refusal(code: str | None, *, status_field: str | None = None) -> bytes:
    error: dict[str, object] = {
        "message": "PRIVATE-B14-BODY-MESSAGE",
        "request_id": "b14stream_abc123",
        "api_key": "sk-not-a-real-token",
    }
    if code is not None:
        error["code"] = code
    if status_field is not None:
        error["reason_code"] = status_field
    return json.dumps({"error": error}, ensure_ascii=False).encode("utf-8")


def _run_stream(transport, observed: Observed) -> ChatRuntimeError:
    client = B14Client(_settings(), stream_transport=transport)

    async def scenario():
        async for _event in client.stream_text_preview(MESSAGES, model="b14-test-model"):
            pass

    with pytest.raises(ChatRuntimeError) as info:
        asyncio.run(scenario())
    return info.value


def _run_complete(transport, observed: Observed, *, service_transport=None) -> ChatRuntimeError:
    client = B14Client(
        _settings(),
        transport=transport,
        service_transport=service_transport,
        require_service_binding=service_transport is not None,
    )

    async def scenario():
        return await client._complete_text(
            MESSAGES,
            skill=get_task_mode(),
            model="b14-test-model",
            additional_system_context=None,
        )

    with pytest.raises(ChatRuntimeError) as info:
        asyncio.run(scenario())
    return info.value


def _run_image(transport, observed: Observed) -> ChatRuntimeError:
    client = B14Client(_settings(), transport=transport)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8).decode("ascii")
    attachment = ImageAttachment(name="photo.png", media_type="image/png", base64_data=png)

    async def scenario():
        return await client._complete_image(
            MESSAGES,
            skill=get_task_mode(),
            model=FREE_B14_MODEL_ID,
            attachment=attachment,
            additional_system_context=None,
        )

    with pytest.raises(ChatRuntimeError) as info:
        asyncio.run(scenario())
    return info.value


def test_a_missing_route_splits_the_user_sentence_on_every_b14_path(observed):
    body = _refusal("no_safe_route")
    stream_error = _run_stream(_transport(503, body), observed)
    assert (stream_error.status_code, stream_error.code) == (502, "provider_server_error")
    assert stream_error.user_message == B14_ROUTE_NOT_READY_MESSAGE

    complete_error = _run_complete(_transport(503, _refusal("no_safe_route")), observed)
    assert (complete_error.status_code, complete_error.code) == (502, "provider_server_error")
    assert complete_error.user_message == B14_ROUTE_NOT_READY_MESSAGE

    image_error = _run_image(_transport(503, _refusal("no_safe_route")), observed)
    assert (image_error.status_code, image_error.code) == (502, "provider_server_error")
    assert image_error.user_message == B14_ROUTE_NOT_READY_MESSAGE


def test_a_tool_refusal_keeps_its_code_and_gets_the_missing_route_sentence(observed):
    error = _run_stream(_transport(400, _refusal("tools_not_supported")), observed)
    assert (error.status_code, error.code) == (502, "provider_route_error")
    assert error.user_message == B14_ROUTE_NOT_READY_MESSAGE


def test_a_service_binding_refusal_reports_through_the_same_path(observed):
    class ServiceTransport:
        async def post_json(self, url, payload):
            return 503, _refusal("no_safe_route")

    error = _run_complete(None, observed, service_transport=ServiceTransport())
    assert (error.status_code, error.code) == (502, "provider_server_error")
    assert error.user_message == B14_ROUTE_NOT_READY_MESSAGE
    assert [item["code"] for item in observed.refusals] == ["no_safe_route"]


def test_a_transient_provider_failure_keeps_the_existing_sentence(observed):
    transient = _run_stream(_transport(502, _refusal("upstream_server_error")), observed)
    assert (transient.status_code, transient.code) == (502, "provider_server_error")
    assert transient.user_message == OLD_SERVER_COPY

    busy = _run_stream(_transport(503, _refusal("internal_error")), observed)
    assert busy.user_message == OLD_SERVER_COPY

    limited = _run_stream(_transport(429, _refusal("kilo_free_rate_limited")), observed)
    assert (limited.status_code, limited.code) == (503, "upstream_busy")
    assert limited.user_message == "지금 사용자가 많습니다. 잠시 후 다시 시도해 주세요."
    assert [item["code"] for item in observed.refusals] == [
        "upstream_server_error", "internal_error", "kilo_free_rate_limited",
    ]


def test_a_timeout_keeps_its_existing_copy_and_logs_no_refusal(observed):
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("PRIVATE-TIMEOUT-DETAIL", request=request)

    error = _run_stream(httpx.MockTransport(handler), observed)
    assert (error.status_code, error.code) == (504, "upstream_timeout")
    assert error.user_message == "답변 준비가 오래 걸리고 있습니다. 잠시 후 다시 시도해 주세요."
    assert observed.refusals == []


def test_a_response_without_a_reason_code_keeps_the_existing_sentence(observed):
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, content=b"PRIVATE plain text failure")

    error = _run_stream(httpx.MockTransport(handler), observed)
    assert (error.status_code, error.code) == (502, "provider_server_error")
    assert error.user_message == OLD_SERVER_COPY
    [line] = observed.refusals
    assert line["code"] == "unknown"
    assert line["b14_request_id"] is None
    assert "PRIVATE" not in json.dumps(observed.events, ensure_ascii=False)


def test_a_reason_code_field_stands_in_only_when_the_code_is_absent(observed):
    body = _refusal(None, status_field="provider_secret_missing")
    error = _run_stream(_transport(503, body), observed)
    assert error.user_message == B14_ROUTE_NOT_READY_MESSAGE
    assert [item["code"] for item in observed.refusals] == ["provider_secret_missing"]


def test_the_log_line_keeps_only_the_code_and_request_id(observed):
    body = _refusal("no_safe_route")
    _run_stream(_transport(503, body), observed)
    [line] = observed.refusals
    assert line["request_id"] == TRACE_ID
    assert line["code"] == "no_safe_route"
    assert line["b14_request_id"] == "b14stream_abc123"
    rendered = json.dumps(line, ensure_ascii=False)
    assert "PRIVATE-B14-BODY-MESSAGE" not in rendered
    assert "sk-not-a-real-token" not in rendered
    assert "안녕하세요" not in rendered
    assert line["model"] is None


def test_a_successful_completion_logs_no_refusal(observed):
    answer = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")
    client = B14Client(_settings(), transport=_transport(200, answer))

    async def scenario():
        return await client._complete_text(
            MESSAGES, skill=get_task_mode(), model="b14-test-model",
            additional_system_context=None,
        )

    result = asyncio.run(scenario())
    assert result["answer"] == "ok"
    assert observed.refusals == []


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("no_safe_route", "no_safe_route"),
        ("tools_not_supported", "tools_not_supported"),
        ("NoSafeRoute", "unknown"),
        ("no-safe-route", "unknown"),
        ("no safe route", "unknown"),
        ("no_safe_route\n", "unknown"),
        ("", "unknown"),
        ("a" * 200, "unknown"),
        (123, "unknown"),
        (None, "unknown"),
    ],
)
def test_only_a_plain_lowercase_code_survives(raw, expected):
    assert _b14_refusal_code({"error": {"code": raw}}) == expected


def test_a_malformed_request_id_is_dropped():
    payload = {"error": {"code": "no_safe_route", "request_id": "b14stream ok\n"}}
    assert _b14_refusal_request_id(payload) is None
    assert _b14_refusal_request_id({"error": {"code": "no_safe_route"}}) is None
    assert _b14_refusal_request_id(None) is None


def test_a_weird_code_logs_unknown_and_keeps_the_existing_sentence(observed):
    error = _run_stream(_transport(503, _refusal("NO_SAFE_ROUTE")), observed)
    assert error.user_message == OLD_SERVER_COPY
    [line] = observed.refusals
    assert line["code"] == "unknown"
    assert line["b14_request_id"] == "b14stream_abc123"


def test_the_browser_copy_matches_the_server_sentence_and_keeps_the_old_copy():
    script = """
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const staticDir = process.argv[2];
const serverCopy = process.argv[3];
const sandbox = { document: { documentElement: { lang: "ko" } } };
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(path.join(staticDir, "locale-chat.js"), "utf8"), sandbox);
vm.runInNewContext(fs.readFileSync(path.join(staticDir, "chat-transport.js"), "utf8"), sandbox);
const transport = sandbox.PadiemChatTransport;
const chat = sandbox.PadiemLocaleGroups.chat;
assert.equal(chat.ko["model-route-not-ready"], serverCopy);
assert.equal(transport.streamErrorMessage({error: {code: "provider_server_error", message: serverCopy}}, 502), serverCopy);
sandbox.document.documentElement.lang = "en";
assert.equal(transport.streamErrorMessage({error: {code: "provider_server_error", message: serverCopy}}, 502), chat.en["model-route-not-ready"]);
sandbox.document.documentElement.lang = "ja";
assert.equal(transport.streamErrorMessage({error: {code: "provider_route_error", message: serverCopy}}, 502), chat.en["model-route-not-ready"]);
sandbox.document.documentElement.lang = "ko";
assert.equal(transport.streamErrorMessage({error: {code: "provider_server_error", message: "AI 모델 제공자 측에서 일시적 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."}}, 502), "지금은 서비스를 이용할 수 없습니다. 잠시 후 다시 시도해 주세요.");
assert.equal(transport.streamErrorMessage({error: {code: "provider_route_error", message: "현재 AI 모델이 요청을 처리할 수 없습니다. 잠시 후 다시 시도해 주세요."}}, 502), "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.");
const bare = { document: { documentElement: { lang: "ko" } } };
bare.window = bare;
vm.runInNewContext(fs.readFileSync(path.join(staticDir, "chat-transport.js"), "utf8"), bare);
assert.equal(bare.PadiemChatTransport.streamErrorMessage({error: {code: "provider_server_error", message: serverCopy}}, 502), serverCopy);
console.log("b14 refusal copy verified");
"""
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".cjs", delete=False, encoding="utf-8", newline="\n",
    )
    try:
        handle.write(script)
        handle.close()
        completed = subprocess.run(
            ["node", handle.name, str(STATIC), B14_ROUTE_NOT_READY_MESSAGE],
            check=True, capture_output=True, text=True, encoding="utf-8",
        )
    finally:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
    assert "b14 refusal copy verified" in completed.stdout
