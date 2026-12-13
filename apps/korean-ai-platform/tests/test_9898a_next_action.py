"""Ask next actions are filtered and passed through without applying changes."""
import asyncio
import json

import pytest

from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger, LovetreeAssistantModel, LovetreeAssistantService,
    render_ask_prompt, validate_ask_model_answer,
)

from app.pilot.lovetree_assistant_routes import _stream_answer

REQUEST = {"mode": "ask", "user_hash": "b" * 64,
           "item": {"type": "tree", "id": "tree-1", "title": "tree", "text": ""},
           "question": "question sentinel", "history": []}


async def answer_with(raw):
    async def complete(*, system, user):
        return json.dumps(raw)
    service = LovetreeAssistantService(LovetreeAssistantModel(complete), InMemoryLovetreeLedger())
    return await service.assist(REQUEST)


@pytest.mark.parametrize("mode", ["tree_tidy", "tree_review", "find"])
def test_valid_action_passes_service(mode):
    action = {"mode": mode, "scope": "tree"}
    answer = asyncio.run(answer_with({"text": "reply", "proposals": {}, "next_action": action}))
    assert answer["next_action"] == action
    assert answer["status"] == "ok"
    assert answer["proposals"] == {}


@pytest.mark.parametrize("action", [None, "tree_tidy", [], {"mode": "unknown", "scope": "tree"},
                                    {"mode": "find", "scope": "unknown"}, {"mode": [], "scope": "tree"},
                                    {"mode": "tree_tidy", "scope": "tree", "extra": True}])
def test_invalid_action_becomes_null_without_partial(action):
    answer = validate_ask_model_answer({"text": "reply", "proposals": {}, "next_action": action}, REQUEST)
    assert answer["next_action"] is None
    assert answer["status"] == "ok"


def test_legacy_answer_has_null_action():
    answer = asyncio.run(answer_with({"text": "reply", "proposals": {}}))
    assert answer["next_action"] is None
    assert answer["status"] == "ok"


def test_prompt_requests_action_without_nonexistent_button():
    system, _ = render_ask_prompt(REQUEST)
    assert "3~6문장" in system
    assert "제안 단추" not in system
    assert "next_action" in system


def test_stream_complete_keeps_action():
    async def run():
        async def complete(*, system, user):
            return json.dumps({"text": "reply", "proposals": {},
                               "next_action": {"mode": "tree_tidy", "scope": "tree"}})
        service = LovetreeAssistantService(LovetreeAssistantModel(complete), InMemoryLovetreeLedger())
        return [frame async for frame in _stream_answer(service, REQUEST)]
    frames = asyncio.run(run())
    result = json.loads(frames[-1].split("data: ", 1)[1])
    assert result["next_action"] == {"mode": "tree_tidy", "scope": "tree"}


def test_action_log_has_no_question_or_answer(caplog):
    caplog.set_level("INFO", logger="korean-ai-platform.pilot.lovetree-assistant")
    asyncio.run(answer_with({"text": "reply sentinel", "proposals": {},
                             "next_action": {"mode": "tree_tidy", "scope": "tree"}}))
    action_logs = [record.getMessage() for record in caplog.records
                   if record.getMessage().startswith("lovetree_ask_next_action")]
    assert action_logs == ["lovetree_ask_next_action mode=tree_tidy"]
    assert "question sentinel" not in caplog.text
    assert "reply sentinel" not in caplog.text
