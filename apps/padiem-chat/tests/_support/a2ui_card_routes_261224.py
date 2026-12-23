"""Drives both Chat routes for real and returns the system context each one sent.

The chat route uses an in-memory transport and the orchestration route a
recording bridge, so no model is called.
"""
from __future__ import annotations

import json


def run_in_thread(factory):
    import asyncio as _asyncio
    import threading

    outcome: dict = {}

    def target():
        try:
            outcome["value"] = _asyncio.run(factory())
        except BaseException as exc:  # noqa: BLE001 - re-raised on the test thread
            outcome["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(timeout=120)
    assert not thread.is_alive()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


async def chat_route_systems(monkeypatch, *, declared, question="표로 비교해줘"):
    import httpx
    from app import chat_routes
    from app.auto_grounding import AutoGroundingService
    from app.config import Settings
    from app.evidence import Evidence
    from app.grounding import GroundedChatService
    from app.main import create_app
    import app.model_policy as model_policy_module
    from app.model_policy import DEFAULT_B14_MODEL_ID

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)
    monkeypatch.setattr(
        model_policy_module, "EXECUTABLE_B14_MODEL_IDS",
        frozenset({DEFAULT_B14_MODEL_ID}))
    monkeypatch.delenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", raising=False)

    class _Provider:
        async def search(self, query: str, limit: int = 5):
            return [
                Evidence(
                    id=f"auto_{index}", title=f"Verified source {index}",
                    url=f"https://example.com/source/{index}",
                    snippet=f"Verified current fact {index}",
                    retrieved_at="2026-09-01T00:00:00Z", provider="test",
                    source_type="search",
                )
                for index in range(1, limit + 1)
            ]

        async def fetch(self, url: str):
            raise AssertionError("an automatic simple search must not fetch pages")

    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "답변입니다."}}],
            "business14": {
                "request_id": "b14req_table_guide",
                "route_mode": "manual",
                "selected_model": DEFAULT_B14_MODEL_ID,
                "selected_provider": "Poolside",
            },
        })

    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example",
                 web_provider="mock"),
        transport=httpx.MockTransport(b14_handler),
    )
    app.state.grounded_chat = GroundedChatService(app.state.b14_client, _Provider())
    app.state.auto_grounding = AutoGroundingService(_Provider())
    payload = {"messages": [{"role": "user", "content": question}]}
    if declared:
        payload["a2ui_cards"] = True

    async def run():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test") as client:
            response = await client.post("/api/chat", json=payload)
        assert response.status_code == 200, response.text
        systems = []
        for item in seen:
            systems += [m["content"] for m in item["messages"]
                        if m.get("role") == "system"]
        return systems

    return await run()


async def orchestration_route_systems(monkeypatch, *, declared, question="표로 비교해줘"):
    from types import SimpleNamespace

    from starlette.requests import Request

    from app import orchestration_routes as routes
    import app.chat_pc_drive as drive

    class _Bridge:
        ready = True

        def __init__(self):
            self.started = []

        async def start(self, **kwargs):
            self.started.append(kwargs)
            return SimpleNamespace(
                answer="오케스트레이션 답변",
                orchestration={"events": [], "answer": "오케스트레이션 답변"},
                decision_status=None,
                conversation_id="chat_" + "1" * 32,
                user_text=kwargs.get("user_text"),
            )

    bridge = _Bridge()
    monkeypatch.setattr(
        routes, "_bridge", lambda request: request.app.state.orchestration_bridge)
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        routes, "current_user_id", lambda request: "usr_" + "7" * 32)

    async def _no_pc_context(request, *, uid, requested_device_id=None, user_text=None):
        return None

    monkeypatch.setattr(drive, "resolve_chat_pc_stream_context", _no_pc_context)
    monkeypatch.delenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", raising=False)
    body = {"messages": [{"role": "user", "content": question}],
            "tier": "free"}
    if declared:
        body["a2ui_cards"] = True
    request = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration",
        "headers": [(b"content-type", b"application/json")],
    })
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=bridge,
        orchestration_stream_enabled=False,
        orchestration_stream_users=frozenset(),
        model_first_enabled=False,
        history_store=None,
        usage_gate_enforced=False,
        settings=SimpleNamespace(runtime_mode="mock"),
    ))
    request._body = json.dumps(body).encode("utf-8")
    response = await routes.api_orchestration(request)
    assert response.status_code == 200
    assert bridge.started, "the direct orchestration lane must reach the bridge"
    context = bridge.started[0].get("additional_system_context") or ""
    return [context]
