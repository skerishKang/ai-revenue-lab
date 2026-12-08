"""#9623 follow-up: the real Chat orchestration bridge also projects B14 history."""
from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path
import sys

from padiem_ai_core.conversation_bounds import ConversationTurnOptions
from _pilot_lane_paths import chat_surface
from test_9346_conversation_wire import MODEL, recorded_provider  # noqa: F401
from test_9346_provider_register import post, registry, secret_dir  # noqa: F401


def _chat_admin_deep_second_turn():
    """Call Chat's actual orchestration builder, not a copied request fixture."""
    package_root = (
        Path(__file__).resolve().parents[2] / "padiem-chat" / "app"
    )
    package_name = "_b62_admin_deep_test_app"
    engine_client = package_root.parents[1] / "padiem-ai-engine" / "clients" / "python"
    if str(engine_client) not in sys.path:
        sys.path.insert(0, str(engine_client))
    spec = importlib.util.spec_from_file_location(
        package_name,
        package_root / "__init__.py",
        submodule_search_locations=[str(package_root)],
    )
    assert spec is not None and spec.loader is not None
    package = importlib.util.module_from_spec(spec)
    sys.modules[package_name] = package
    spec.loader.exec_module(package)
    skill = importlib.import_module(f"{package_name}.task_modes").get_task_mode()
    builder = importlib.import_module(
        f"{package_name}.orchestration_bridge"
    ).B62EngineOrchestrationBridge.build_engine_request
    options = ConversationTurnOptions(
        grade="admin", administrator=True, text_length=16, depth="deep",
    )
    request = builder(
        user_id="usr_fixture_admin",
        messages=[
            {"role": "user", "content": "fixture first question"},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "hidden thought only"},
                    {"type": "output_text", "text": "visible answer only"},
                    {"type": "evidence", "text": "evidence stays out of the answer"},
                ],
                "reasoning_content": "hidden field only",
            },
            {"role": "user", "content": "fixture follow-up"},
        ],
        skill=skill,
        model_id=MODEL,
        conversation_id="chat_fixture_second_turn",
        product_identity="Fixture product identity",
        conversation_options=options,
    )
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": request["agent"]["system_instruction"]},
            *request["messages"],
        ],
        "stream": True,
        "business14": {
            "product_tier": request["agent"]["model_policy"]["product_tier"],
            "conversation_options": request["agent"]["model_policy"]["conversation_options"],
        },
    }


def test_real_admin_deep_bridge_second_turn_streams_visible_history(recorded_provider):
    client, provider_calls = recorded_provider
    body = _chat_admin_deep_second_turn()
    response = post(client, chat_surface() + "/stream-preview", body)
    assert response.status_code == 200, response.text
    assert [type(message.get("content")).__name__ for message in body["messages"]] == [
        "str", "str", "str", "str",
    ]
    assert body["business14"]["conversation_options"]["grade"] == "admin"
    assert body["business14"]["conversation_options"]["depth"] == "deep"
    assert len(provider_calls) == 1
