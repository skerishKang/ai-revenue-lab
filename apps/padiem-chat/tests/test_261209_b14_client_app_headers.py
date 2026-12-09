"""Admin metrics 1: Chat's B14 calls carry fixed attribution headers.

The B14 ledger (``b14_model_call.client_app`` / ``product``) read empty for
Chat-originated calls because the Chat server never sent
``x-padiem-client-app`` / ``x-padiem-product``. These tests pin the contract
end to end for the streamed and completed lanes:

* the completed lane (service transport) forwards
  ``client_app="padiem-chat"`` plus the request product, when the request
  surface declares one through the telemetry context;
* the streamed lane puts the same headers on the HTTP request;
* the platform ledger half (real ``origin_from_headers`` + store, in a
  subprocess because both apps own a package called ``app``) records those
  exact values in ``b14_model_call``;
* with no headers at all the ledger keeps its pre-existing ``unknown`` /
  empty reading.

No provider is contacted: transports are local fakes. Headers carry fixed
strings only — never a user identifier or conversation content.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from app.b14_client import B14Client
from app.config import Settings
from app.model_policy import DEFAULT_B14_MODEL_ID
from app.request_telemetry import set_current_product

MODELS = DEFAULT_B14_MODEL_ID
MESSAGES = [{"role": "user", "content": "안녕하세요"}]
PLATFORM_ROOT = Path(__file__).resolve().parents[2] / "korean-ai-platform"


def _completion_body() -> bytes:
    return json.dumps(
        {
            "choices": [
                {"message": {"role": "assistant", "content": "서비스 응답입니다."}}
            ],
            "business14": {
                "request_id": "b14req_261209",
                "route_mode": "manual",
                "selected_model": MODELS,
                "selected_provider": "Agnes AI",
            },
        }
    ).encode("utf-8")


class CapturingServiceTransport:
    """Service-binding fake that records the attribution headers it receives."""

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    async def post_json(self, url, payload, headers=None):
        self.calls.append(dict(headers or {}))
        return 200, _completion_body()


class LegacyServiceTransport:
    """A pre-attribution service transport (two-argument post_json)."""

    def __init__(self) -> None:
        self.calls = 0

    async def post_json(self, url, payload):
        self.calls += 1
        return 200, _completion_body()


def _service_client(service) -> B14Client:
    return B14Client(
        Settings(runtime_mode="b14", b14_base_url="https://b14.internal"),
        service_transport=service,
        require_service_binding=True,
    )


@pytest.mark.asyncio
async def test_completed_lane_sends_client_app_and_request_product():
    service = CapturingServiceTransport()
    token = set_current_product("chat")
    try:
        await _service_client(service).complete(MESSAGES)
    finally:
        token_reset = token
        from app.request_telemetry import reset_current_product

        reset_current_product(token_reset)
    assert service.calls == [
        {"x-padiem-client-app": "padiem-chat", "x-padiem-product": "chat"}
    ]


@pytest.mark.asyncio
async def test_completed_lane_without_surface_sends_client_app_only():
    service = CapturingServiceTransport()
    await _service_client(service).complete(MESSAGES)
    assert service.calls == [{"x-padiem-client-app": "padiem-chat"}]


@pytest.mark.asyncio
async def test_completed_lane_still_works_with_a_legacy_service_transport():
    service = LegacyServiceTransport()
    result = await _service_client(service).complete(MESSAGES)
    assert result["answer"] == "서비스 응답입니다."
    assert service.calls == 1


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        pass


def _frame(content: str) -> bytes:
    payload = {
        "id": "b62_stream_261209",
        "object": "chat.completion.chunk",
        "model": MODELS,
        "choices": [
            {"index": 0, "delta": {"content": content}, "finish_reason": None}
        ],
        "business14": {
            "request_id": "b14req_261209_stream",
            "route_mode": "manual",
            "selected_provider": "Agnes AI",
            "selected_model": MODELS,
            "selected_upstream_model": MODELS,
            "selected_route_id": f"agnes:{MODELS}",
            "fallback_used": False,
            "attempt_count": 1,
            "route_evidence_status": "stream_preview",
        },
    }
    return b"data: " + json.dumps(payload).encode("utf-8") + b"\n\n"


@pytest.mark.asyncio
async def test_streamed_lane_sends_client_app_and_request_product():
    seen: dict[str, str] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=ChunkStream([_frame("첫 토큰"), b"data: [DONE]\n\n"]),
        )

    client = B14Client(
        Settings(runtime_mode="b14", b14_base_url="https://b14.internal"),
        stream_transport=httpx.MockTransport(handler),
        require_service_binding=True,
    )
    token = set_current_product("claw")
    try:
        events = [
            event
            async for event in client.stream_text_preview(MESSAGES, model=MODELS)
        ]
    finally:
        from app.request_telemetry import reset_current_product

        reset_current_product(token)
    assert events[-1].done is True
    assert seen["x-padiem-client-app"] == "padiem-chat"
    assert seen["x-padiem-product"] == "claw"


CHILD_SCRIPT = """
import asyncio, json, sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])  # platform root: its ``app`` is the ledger side

from app.local_runtime import SqliteLedger
from app.pilot.call_ledger import (
    LedgerDraft, new_log_id, origin_from_headers, utc_now_iso,
)
from app.pilot.call_ledger_store import CallLedgerStore

WIRE = json.load(open(sys.argv[2], encoding="utf-8"))


async def main():
    ledger = SqliteLedger(Path(sys.argv[3]))
    ledger.apply_migrations()
    store = CallLedgerStore(ledger)
    printed = {}
    for label, headers in WIRE.items():
        origin = origin_from_headers(headers)
        draft = LedgerDraft(
            log_id=new_log_id(), request_id="b14req_contract_261209_" + label,
            endpoint="/api/pilot/v1/chat/completions",
            protocol="chat/completions", streaming=False,
            requested_model_id="synthetic", started_at=utc_now_iso(),
            origin=origin,
        )
        record = draft.finish(outcome="success", http_status=200)
        await store.record(record)
        stored = await store.get_call(record.log_id)
        printed[label] = {
            "client_app": stored["client_app"],
            "product": stored["product"],
            "origin_source": stored["origin_source"],
        }
    print(json.dumps(printed, ensure_ascii=True))


asyncio.run(main())
"""


def test_chat_headers_land_in_the_b14_ledger_row(tmp_path):
    """The exact headers Chat sends are what the ledger stores; absent
    headers keep the pre-existing unknown/empty reading."""
    wire = {
        "chat": {
            "x-padiem-client-app": "padiem-chat",
            "x-padiem-product": "chat",
            "content-type": "application/json",
        },
        "absent": {"content-type": "application/json"},
    }
    wire_file = tmp_path / "wire.json"
    wire_file.write_text(json.dumps(wire, ensure_ascii=True), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-c", CHILD_SCRIPT, str(PLATFORM_ROOT),
         str(wire_file), str(tmp_path / "ledger.sqlite3")],
        capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    printed = json.loads(completed.stdout.strip().splitlines()[-1])
    assert printed["chat"] == {
        "client_app": "padiem-chat",
        "product": "chat",
        "origin_source": "caller_declared",
    }
    assert printed["absent"] == {
        "client_app": None,
        "product": "unknown",
        "origin_source": "unknown",
    }
