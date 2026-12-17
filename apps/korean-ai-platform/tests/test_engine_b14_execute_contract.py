"""Engine -> B14: the general answer turn the Engine sends is read whole by B14.

2026-12-17: a Chat turn and a B14 turn each passed their own tests while the
body one side really sent was refused by the other. Nothing compared what the
Engine hands B14 with what B14 reads.

``fixtures/engine_b14_chat_completion_requests.json`` is written by the Engine's
``tests/test_chat_general_turn_engine_contract.py``: Chat's recorded answer
turns (grade free/plus/pro/max, the verified administrator grade, a member
model override, a turn with no conversation options) run through the Engine's
real handler, Core's real B14 client and the production Service Binding
transport, and the exact URL, headers and body bytes are kept. No field here is
hand-written.

This side feeds those bytes into B14's own code:

* the deployed app's route table (``create_app``) must send the URL to
  ``pilot_chat_completions``;
* ``service_proof_denial`` must accept the Engine's proof headers over the
  exact bytes (the administrator grade and the catalog lane need it);
* ``_validate_body`` must read model, retry budget, product grade and the
  signed conversation options exactly as the Engine sent them.

Network-free: no provider call, no secret other than the contract-only value in
the record.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from padiem_ai_core.conversation_bounds import ConversationTurnOptions
from starlette.requests import Request
from starlette.routing import Match

import app.pilot.service_proof as service_proof
from app.factory import create_app
from app.pilot import gateway

RECORD = json.loads(
    (Path(__file__).with_name("fixtures") / "engine_b14_chat_completion_requests.json")
    .read_text(encoding="utf-8")
)
PROVENANCE = RECORD["_provenance"]
CASES = sorted(name for name in RECORD if not name.startswith("_"))


def _request(case: dict) -> Request:
    raw = case["body"].encode("utf-8")
    url = urlsplit(case["url"])
    scope = {
        "type": "http",
        "method": case["method"],
        "path": url.path,
        "raw_path": url.path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "scheme": url.scheme,
        "server": (url.hostname, 443),
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in case["headers"].items()
        ],
    }
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(scope, receive)


@pytest.fixture
def proven_clock(monkeypatch):
    monkeypatch.setenv(service_proof.SERVICE_PROOF_BINDING, PROVENANCE["proof_secret"])
    monkeypatch.setattr(
        service_proof, "time", SimpleNamespace(time=lambda: int(PROVENANCE["proof_time"]))
    )


def test_the_record_covers_every_grade_override_and_omission():
    assert PROVENANCE["producer"] == "apps/padiem-ai-engine/tests/test_chat_general_turn_engine_contract.py"
    tiers = set()
    for name in CASES:
        b14 = json.loads(RECORD[name]["body"])["business14"]
        tiers.add(b14.get("product_tier"))
    assert tiers == {"free", "plus", "pro", "max", "admin", None}


@pytest.mark.parametrize("name", CASES)
def test_the_engine_url_reaches_the_chat_completions_endpoint(name):
    case = RECORD[name]
    url = urlsplit(case["url"])
    scope = {"type": "http", "method": case["method"], "path": url.path, "root_path": ""}
    endpoints = []
    for route in create_app().router.routes:
        match, child = route.matches(scope)
        if match is Match.FULL:
            endpoints.append(child.get("endpoint"))
    assert endpoints and endpoints[0] is gateway.pilot_chat_completions, endpoints


@pytest.mark.parametrize("name", CASES)
async def test_the_engine_proof_headers_admit_the_exact_bytes(name, proven_clock):
    case = RECORD[name]
    raw = case["body"].encode("utf-8")
    assert await service_proof.service_proof_denial(_request(case), raw) is None
    # The proof is bound to the bytes: one changed byte is refused.
    tampered = raw.replace(b'"max_retries":1', b'"max_retries":2', 1)
    assert tampered != raw
    denial = await service_proof.service_proof_denial(_request(case), tampered)
    assert denial is not None and denial.status_code == 401


@pytest.mark.parametrize("name", CASES)
def test_b14_reads_every_engine_field_as_sent(name):
    sent = json.loads(RECORD[name]["body"])
    read = gateway._validate_body(json.loads(RECORD[name]["body"]))

    assert read["model"] == sent["model"]
    assert "requested_model_id" not in read  # the Engine named the model
    assert "user_credential" not in read
    assert read["messages"][-1]["content"] == sent["messages"][-1]["content"]
    assert len(read["messages"]) == len(sent["messages"])

    options = read["business14"]
    sent_b14 = sent["business14"]
    assert options["max_retries"] == sent_b14["max_retries"]
    if "product_tier" in sent_b14:
        assert options["product_tier"] == sent_b14["product_tier"]
        turn = options["conversation_options"]
        assert isinstance(turn, ConversationTurnOptions)
        assert turn.to_dict() == sent_b14["conversation_options"]
    else:
        assert "product_tier" not in options
        assert "conversation_options" not in options
    # Nothing the Engine sent was dropped as an unknown or retired field.
    assert set(sent_b14) == set(options)
