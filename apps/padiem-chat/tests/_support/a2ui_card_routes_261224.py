"""Inspect real chat and chat stream requests at the in-memory model transport."""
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


async def chat_route_systems(monkeypatch, *, declared, question="표로 비교해줘", stream=False, form="content"):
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
        if stream:
            chunk = {
                "id": "s", "object": "chat.completion.chunk", "model": DEFAULT_B14_MODEL_ID,
                "choices": [{"index": 0, "delta": {"content": "답변입니다."}, "finish_reason": "stop"}],
                "business14": {"request_id": "b14req_table_guide", "route_mode": "manual",
                               "selected_provider": "Poolside", "selected_model": DEFAULT_B14_MODEL_ID,
                               "fallback_used": False},
            }
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=b"data: " + json.dumps(chunk).encode() + b"\n\ndata: [DONE]\n\n")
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
            response = await client.post("/api/chat/stream" if stream else "/api/chat", json=payload,
                                         headers={"X-Padiem-Card-Form": form} if form else {})
        assert response.status_code == 200, response.text
        if stream:
            assert "event: done" in response.text and "event: error" not in response.text
        systems = []
        for item in seen:
            systems += [m["content"] for m in item["messages"]
                        if m.get("role") == "system"]
        return systems

    return await run()
