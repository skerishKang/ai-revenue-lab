"""#9693 lovetree assistant shares the scout's free-rank streaming call args.

Providers are fake; no live network call. The depth fake mimics the
production shape from #9586: a rank whose wire carries a registry-default
reasoning value answers HTTP 400, while an empty WireDepth sends nothing.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging

import pytest

from app.pilot import lovetree_assistant as contract
from app.pilot.conversation_policy import WireDepth
from app.pilot.lovetree_assistant import (
    LovetreeRequestError,
    render_assistant_prompt,
    validate_lovetree_input,
)
from app.pilot.lovetree_assistant_runtime import (
    LOVETREE_MAX_OUTPUT_TOKENS,
    FormalFreeLovetreeClient,
)
from app.pilot.stream_types import StreamEvent, StreamUsage

from test_9622_lovetree_assistant import (
    GOOD,
    install_rank_walk,
    make_client,
    post,
    req,
)

_GOOD_JSON = json.dumps(GOOD, ensure_ascii=False)


class FakeUpstreamError(RuntimeError):
    """Provider-shaped error: structured attrs only, message may carry junk."""

    def __init__(self, message="sentinel-boom-9693", *, code="bad_request", status_code=400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _stream(events):
    async def gen():
        for event in events:
            yield event

    return gen()


def _depth_is_empty_sent(depth) -> bool:
    return (
        isinstance(depth, WireDepth)
        and depth.effort is None
        and depth.level is None
        and depth.budget is None
    )


def test_rank1_succeeds_when_depth_sends_nothing(monkeypatch):
    install_rank_walk(monkeypatch)
    captured: list[dict] = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        if not _depth_is_empty_sent(kwargs.get("conversation_depth")):
            # The registry default reasoning value reached the wire.
            raise FakeUpstreamError(status_code=400)
        return _stream([
            StreamEvent(delta_content=_GOOD_JSON[:20]),
            StreamEvent(delta_content=_GOOD_JSON[20:]),
            StreamEvent(done=True),
        ])

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0,
    )
    result = asyncio.run(client.complete(system="s", user="u"))
    assert json.loads(result)["text"] == GOOD["text"]
    assert client.last_rank == 1
    assert captured and captured[0]["conversation_depth"] == WireDepth()
    assert captured[0]["max_tokens"] == LOVETREE_MAX_OUTPUT_TOKENS == 1500
    # Undocumented provider in the fake route: prompt-only JSON, no field.
    assert "response_format" not in captured[0]


def test_reasoning_heavy_reply_is_not_truncated_at_raised_bound(monkeypatch):
    install_rank_walk(monkeypatch)
    needed_tokens = 1200

    def fake_call(**kwargs):
        if kwargs.get("max_tokens", 0) < needed_tokens:
            truncated = _GOOD_JSON[:40]
            return _stream([
                StreamEvent(
                    delta_content=truncated,
                    finish_reason="length",
                    usage=StreamUsage(completion_tokens=kwargs["max_tokens"]),
                ),
                StreamEvent(done=True),
            ])
        return _stream([
            StreamEvent(
                delta_content=_GOOD_JSON,
                finish_reason="stop",
                usage=StreamUsage(completion_tokens=needed_tokens, reasoning_tokens=900),
            ),
            StreamEvent(done=True),
        ])

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0,
    )
    result = asyncio.run(client.complete(system="s", user="u"))
    assert json.loads(result)["proposals"]["memo"] == GOOD["proposals"]["memo"]
    first = client.last_attempts[0]
    assert first["outcome"] == "success"
    assert first["finish_reason"] == "stop"
    assert first["completion_tokens"] == needed_tokens


def test_attempt_log_carries_error_fields_without_content(monkeypatch, caplog):
    install_rank_walk(monkeypatch)
    calls = {"count": 0}

    def fake_call(**kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise FakeUpstreamError(code="rate_limited", status_code=429)
        return _stream([
            StreamEvent(
                delta_content=_GOOD_JSON,
                finish_reason="stop",
                usage=StreamUsage(completion_tokens=42),
            ),
            StreamEvent(done=True),
        ])

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0,
    )
    with caplog.at_level(logging.WARNING, logger="korean-ai-platform.pilot.lovetree-assistant"):
        result = asyncio.run(client.complete(system="s", user="u"))
    assert json.loads(result)["text"] == GOOD["text"]
    assert client.last_rank == 2
    first = client.last_attempts[0]
    assert first == {
        **{k: first[k] for k in ("rank", "outcome", "first_token_ms", "elapsed_ms")},
        "error_type": "FakeUpstreamError",
        "error_code": "rate_limited",
        "http_status": 429,
    }
    logged = caplog.text
    assert "error_type=FakeUpstreamError" in logged
    assert "error_code=rate_limited" in logged
    assert "http_status=429" in logged
    assert "finish_reason=stop" in logged
    assert "completion_tokens=42" in logged
    assert client.last_attempts[1]["finish_reason"] == "stop"
    assert client.last_attempts[1]["completion_tokens"] == 42
    # Neither the error message junk nor any reply content reaches the log.
    assert "sentinel-boom-9693" not in logged
    assert "answer-9622" not in logged


@pytest.mark.parametrize("locale", ["ko", "en", "ja", "th"])
def test_locale_is_accepted_and_reaches_the_prompt(locale):
    normalized = validate_lovetree_input(req(locale=locale))
    assert normalized["locale"] == locale
    system, _user = render_assistant_prompt(normalized)
    language = {"ko": "한국어", "en": "영어", "ja": "일본어", "th": "태국어"}[locale]
    assert f"text는 {language}로 작성하세요" in system


def test_locale_absent_keeps_question_language_behaviour():
    normalized = validate_lovetree_input(req())
    assert "locale" not in normalized
    assert "locale" not in contract.assistant_prompt_context(normalized)
    system, _user = render_assistant_prompt(normalized)
    assert "로 작성하세요" not in system


@pytest.mark.parametrize("bad_locale", ["fr", "", None, 123, "KO"])
def test_locale_other_values_are_rejected_with_field_name(bad_locale):
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(req(locale=bad_locale))
    assert caught.value.field == "locale"
    assert caught.value.reason == "invalid_value"


def test_unknown_top_level_field_is_still_rejected():
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(req(private_note="x"))
    assert caught.value.field == "private_note"
    assert caught.value.reason == "unknown_field"
    assert "request fields are invalid" in str(caught.value)


def test_route_400_details_name_the_locale_field(monkeypatch):
    client, fake, _ledger = make_client(monkeypatch)
    response = post(client, req(locale="fr"))
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "lovetree_request_invalid"
    assert error["details"] == [{"field": "locale", "reason": "invalid_value"}]
    assert fake.calls == []


def test_route_valid_locale_reaches_the_model_prompt(monkeypatch):
    client, fake, _ledger = make_client(monkeypatch)
    response = post(client, req(locale="en"))
    assert response.status_code == 200
    assert "text는 영어로 작성하세요" in fake.calls[0]["system"]


def test_shared_kwargs_match_scout_lane():
    from app.pilot.scout_draft_runtime import free_rank_stream_kwargs

    kwargs = free_rank_stream_kwargs(
        model_id="m", upstream_model="up", provider="p",
        platform_provider_id="tokenrouter",
        messages=[{"role": "user", "content": "u"}], max_tokens=1500,
    )
    assert kwargs["conversation_depth"] == WireDepth()
    assert kwargs["response_format"] == {"type": "json_object"}
    assert kwargs["max_tokens"] == 1500
    undocumented = free_rank_stream_kwargs(
        model_id="m", upstream_model="up", provider="p",
        platform_provider_id="someone-else",
        messages=[], max_tokens=1500, transport=object(),
    )
    assert "response_format" not in undocumented
    assert "transport" in undocumented


# #9935: JSON lanes ask for a shallow reasoning effort; ask/capture and
# import_sort keep today's empty depth, and a model that declares no
# reasoning support is called exactly as today.
_JSON_REPLY = {
    "tree_tidy": {"tag_proposals": []},
    "tree_review": {"findings": [], "proposals": []},
    "intro": {"blurb_proposals": []},
    "find": {"queries": []},
    "import_sort": {"trees": []},
}


def _run_lane(monkeypatch, *, lane, mode, supported, reply):
    import app.pilot.reasoning_policy as policy

    install_rank_walk(monkeypatch)
    monkeypatch.setattr(
        policy, "reasoning_effort_for_model",
        lambda model_id: "high" if supported else None,
    )
    captured: list[dict] = []

    def fake_call(**kwargs):
        captured.append(kwargs)
        return _stream([
            StreamEvent(delta_content=reply),
            StreamEvent(done=True),
        ])

    client = FormalFreeLovetreeClient(
        caller=fake_call, lane=lane,
        first_byte_seconds=1.0, attempt_seconds=5.0, budget_seconds=10.0,
    )
    user = json.dumps(
        {"mode": mode, "tidy": {"moments": []}, "review": {"moments": []}},
        ensure_ascii=False,
    )
    result = asyncio.run(client.complete(system="s", user=user))
    return client, captured, result


@pytest.mark.parametrize("mode", ["find", "tree_review", "tree_tidy", "intro"])
def test_json_lane_sends_low_effort_only_when_supported(monkeypatch, caplog, mode):
    with caplog.at_level(logging.WARNING, logger="korean-ai-platform.pilot.lovetree-assistant"):
        client, captured, result = _run_lane(
            monkeypatch, lane="json", mode=mode, supported=True,
            reply=json.dumps(_JSON_REPLY[mode], ensure_ascii=False),
        )
    assert json.loads(result) == _JSON_REPLY[mode]
    assert captured[0]["conversation_depth"] == WireDepth(effort="low")
    assert client.last_attempts[0]["reasoning_effort"] == "low"
    assert "reasoning_effort=low" in caplog.text


@pytest.mark.parametrize("mode", ["find", "tree_review", "tree_tidy", "intro"])
def test_json_lane_without_reasoning_support_sends_nothing(monkeypatch, caplog, mode):
    with caplog.at_level(logging.WARNING, logger="korean-ai-platform.pilot.lovetree-assistant"):
        client, captured, result = _run_lane(
            monkeypatch, lane="json", mode=mode, supported=False,
            reply=json.dumps(_JSON_REPLY[mode], ensure_ascii=False),
        )
    assert json.loads(result) == _JSON_REPLY[mode]
    assert captured[0]["conversation_depth"] == WireDepth()
    assert "reasoning_effort" not in client.last_attempts[0]
    assert "reasoning_effort=none" in caplog.text


def test_capture_lane_keeps_empty_depth_even_when_supported(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="korean-ai-platform.pilot.lovetree-assistant"):
        client, captured, result = _run_lane(
            monkeypatch, lane="capture", mode="ask", supported=True,
            reply=_GOOD_JSON,
        )
    assert json.loads(result)["text"] == GOOD["text"]
    assert captured[0]["conversation_depth"] == WireDepth()
    assert "reasoning_effort" not in client.last_attempts[0]
    assert "reasoning_effort=none" in caplog.text


def test_import_sort_lane_keeps_empty_depth(monkeypatch):
    _client, captured, result = _run_lane(
        monkeypatch, lane="json", mode="import_sort", supported=True,
        reply=json.dumps(_JSON_REPLY["import_sort"], ensure_ascii=False),
    )
    assert json.loads(result) == _JSON_REPLY["import_sort"]
    assert captured[0]["conversation_depth"] == WireDepth()


def test_shared_kwargs_pass_an_explicit_depth_through():
    from app.pilot.scout_draft_runtime import free_rank_stream_kwargs

    kwargs = free_rank_stream_kwargs(
        model_id="m", upstream_model="up", provider="p",
        platform_provider_id="someone-else",
        messages=[], max_tokens=1500,
        conversation_depth=WireDepth(effort="low"),
    )
    assert kwargs["conversation_depth"] == WireDepth(effort="low")
