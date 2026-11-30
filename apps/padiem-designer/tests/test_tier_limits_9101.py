"""#9101: the administrator row has no Designer bound of ours; a member keeps today's.

Each test builds its own input and ends on a fixed assertion; none imports another test.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any, Mapping

import httpx
import pytest
from starlette.testclient import TestClient

from app.app_factory import build_app
from app.config import Settings
from app.contracts import DesignerError, ModelTurn, UiRequest
from app.limits import ADMIN_LIMITS, MEMBER_LIMITS
from app.model_route import ModelRequest, OpenAICompatibleRoute, ui_from_tool_arguments


def test_a_member_keeps_every_designer_value_and_the_administrator_has_none() -> None:
    names = (
        "designer_model_request_seconds",
        "designer_generated_html_chars",
        "designer_generated_css_chars",
        "designer_generated_js_chars",
        "designer_prompt_chars",
        "designer_state_value_chars",
        "designer_state_values",
    )
    assert tuple(getattr(MEMBER_LIMITS, name) for name in names) == (
        120, 200_000, 120_000, 120_000, 8_000, 4_000, 200,
    )
    assert all(getattr(ADMIN_LIMITS, name) is None for name in names)
    assert Settings().model_timeout_seconds == 120


def test_a_prompt_over_8000_is_refused_for_a_member_and_accepted_for_the_administrator() -> None:
    assert UiRequest.from_payload({"prompt": "x" * 8_000}).prompt == "x" * 8_000
    with pytest.raises(DesignerError) as refused:
        UiRequest.from_payload({"prompt": "x" * 8_001})
    assert (refused.value.status_code, refused.value.code) == (413, "prompt_too_long")
    with pytest.raises(DesignerError):
        UiRequest.from_payload({"prompt": "x" * 8_001}, limits=MEMBER_LIMITS)
    admin = UiRequest.from_payload({"prompt": "x" * 50_000}, limits=ADMIN_LIMITS)
    assert len(admin.prompt) == 50_000


def test_a_history_entry_is_cut_for_a_member_and_whole_for_the_administrator() -> None:
    payload = {"prompt": "hi", "history": [{"role": "user", "content": "y" * 30_000}]}
    assert len(UiRequest.from_payload(payload).history[0]["content"]) == 8_000
    assert len(UiRequest.from_payload(payload, limits=ADMIN_LIMITS).history[0]["content"]) == 30_000


def test_interaction_state_is_cut_for_a_member_and_whole_for_the_administrator() -> None:
    values = {f"k{i}": "v" * 6_000 for i in range(250)}
    payload = {"prompt": "hi", "interaction_state": {"values": values}}
    member = UiRequest.from_payload(payload).interaction_state.values
    admin = UiRequest.from_payload(payload, limits=ADMIN_LIMITS).interaction_state.values
    assert (len(member), len(member["k0"])) == (200, 4_000)
    assert (len(admin), len(admin["k249"])) == (250, 6_000)


def test_a_generated_ui_is_cut_for_a_member_and_whole_for_the_administrator() -> None:
    arguments = {"html": "h" * 250_000, "css": "c" * 150_000, "jsFunctions": "j" * 150_000}
    member = ui_from_tool_arguments(arguments)
    assert (len(member.html), len(member.css), len(member.js_functions)) == (200_000, 120_000, 120_000)
    admin = ui_from_tool_arguments(arguments, limits=ADMIN_LIMITS)
    assert (len(admin.html), len(admin.css), len(admin.js_functions)) == (250_000, 150_000, 150_000)


class _Route:
    """A route that records the request it was given and returns one tool call."""

    kind = "openai_compatible"
    supports_tool_calls = True

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    async def generate(self, request: ModelRequest) -> ModelTurn:
        self.requests.append(request)
        call: Mapping[str, Any] = {
            "function": {
                "name": "generateSandboxedUi",
                "arguments": json.dumps({"css": "", "html": "<div>" + "h" * 250_000 + "</div>"}),
            }
        }
        return ModelTurn(text="ok", tool_calls=(call,), model_id="stub", route_kind=self.kind)


def _turn(limits_for: Any, prompt_chars: int) -> tuple[int, Any, _Route]:
    route = _Route()
    settings = Settings(dev_tenant_id="tenant-a", dev_user_id="user-a")
    app = build_app(settings=settings, model_route=route, limits_for=limits_for)
    with TestClient(app) as client:
        response = client.post("/api/designer/turn", json={"prompt": "p" * prompt_chars})
    return response.status_code, response.json(), route


def test_a_turn_without_a_grade_decision_is_a_member_turn() -> None:
    status, body, route = _turn(None, 8_001)
    assert status == 413 and body["error"]["code"] == "prompt_too_long"
    assert route.requests == []
    status, body, route = _turn(None, 100)
    assert status == 200
    assert len(body["ui"]["html"]) == 200_000
    assert route.requests[0].limits is MEMBER_LIMITS


def test_the_verified_administrator_row_opens_the_whole_turn() -> None:
    async def verified(request: Any, identity: Any) -> Any:
        return ADMIN_LIMITS

    status, body, route = _turn(verified, 20_000)
    assert status == 200
    assert len(body["ui"]["html"]) == 250_011
    assert route.requests[0].limits is ADMIN_LIMITS


def test_a_failing_or_look_alike_grade_decision_stays_a_member_turn() -> None:
    async def broken(request: Any, identity: Any) -> Any:
        raise RuntimeError("authority unreachable")

    async def look_alike(request: Any, identity: Any) -> Any:
        return replace(ADMIN_LIMITS)

    async def claim(request: Any, identity: Any) -> Any:
        return True

    for resolver in (broken, look_alike, claim):
        status, body, route = _turn(resolver, 8_001)
        assert status == 413 and body["error"]["code"] == "prompt_too_long"
        assert route.requests == []


def _timeout_seen_by_the_http_client(monkeypatch, limits) -> object:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        call = {"function": {"name": "generateSandboxedUi", "arguments": "{}"}}
        return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [call]}}]})

    original = httpx.AsyncClient

    class _Client(original):  # type: ignore[misc,valid-type]
        def __init__(self, *args, **kwargs):
            seen["timeout"] = kwargs.get("timeout", "unset")
            kwargs.pop("transport", None)
            super().__init__(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    settings = Settings(model_base_url="https://model.example", model_api_key="k", model_id="m")
    route = OpenAICompatibleRoute(settings)
    asyncio.run(route.generate(ModelRequest(system_prompt="s", user_prompt="u", limits=limits)))
    return seen["timeout"]


def test_the_model_request_has_a_120_second_clock_for_a_member_and_none_for_the_administrator(monkeypatch) -> None:
    assert _timeout_seen_by_the_http_client(monkeypatch, MEMBER_LIMITS) == 120
    assert _timeout_seen_by_the_http_client(monkeypatch, ADMIN_LIMITS) is None
