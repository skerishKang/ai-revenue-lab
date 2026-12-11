"""Lovetree #2538 lovetree_assistant ask lane. Providers are fake."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import SqliteLedger
from app.pilot.lovetree_assistant import (
    LOVETREE_ANSWER_MAX_CHARS,
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeRequestError,
    render_ask_prompt,
    validate_lovetree_input,
)
from app.pilot.lovetree_assistant_runtime import D1LovetreeStore
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "b" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"

ASK_REQUEST = {
    "mode": "ask",
    "user_hash": USER_HASH,
    "item": {
        "type": "tree",
        "id": "tree-known",
        "title": "도우미 시험 트리",
        "text": "화면 글 sentinel-ask-item-2538",
    },
    "question": "이 트리를 어떻게 소개할까요? sentinel-ask-question-2538",
    "history": [
        {"role": "user", "content": "앞선 질문 sentinel-ask-history-2538"},
        {"role": "assistant", "content": "앞선 답"},
    ],
}
GOOD_ASK = {"text": "첫 순간부터 차례로 보여 주며 소개해 보세요. 고친 글은 카드에서 저장할 수 있어요.", "proposals": {}}
SENTINELS = ("sentinel-ask-item-2538", "sentinel-ask-question-2538", "sentinel-ask-history-2538")


class FakeAskModel:
    def __init__(self, result):
        self.result = result
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def complete(self, *, system, user):
        self.calls.append({"system": system, "user": user})
        if isinstance(self.result, Exception):
            raise self.result
        if isinstance(self.result, str):
            return self.result
        return json.dumps(self.result, ensure_ascii=False)


def make_client(monkeypatch, result=None, *, daily_limit=20):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    fake = FakeAskModel(GOOD_ASK if result is None else result)
    ledger = InMemoryLovetreeLedger()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, ledger, daily_limit=daily_limit
    )
    return TestClient(app), fake, ledger


def _events(text):
    out = []
    for frame in text.split("\n\n"):
        if not frame.startswith("event: "):
            continue
        lines = frame.splitlines()
        out.append((lines[0][7:], json.loads(lines[1][6:])))
    return out


def test_ask_streams_delta_then_complete_without_proposals(monkeypatch):
    client, fake, ledger = make_client(monkeypatch)
    res = client.post(PATH, json=ASK_REQUEST, headers=AUTH)
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    events = _events(res.text)
    assert "".join(p["delta"] for n, p in events if n == "delta") == GOOD_ASK["text"]
    assert events[-1][0] == "complete"
    assert events[-1][1]["status"] == "ok"
    assert events[-1][1]["proposals"] == {}
    assert len(fake.calls) == 1
    assert [row["feature"] for row in ledger.rows] == ["ask"]
    assert ledger.rows[0]["char_count"] == len(GOOD_ASK["text"])
    serialized = json.dumps(ledger.rows, ensure_ascii=False)
    for marker in SENTINELS:
        assert marker not in serialized


def test_ask_prompt_carries_item_question_history_but_not_user_hash():
    request = validate_lovetree_input(copy.deepcopy(ASK_REQUEST))
    system, user = render_ask_prompt(request)
    context = json.loads(user)
    assert context["mode"] == "ask"
    assert context["item"]["title"] == "도우미 시험 트리"
    assert context["question"].startswith("이 트리를")
    assert len(context["history"]) == 2
    assert USER_HASH not in user
    assert "proposals" in system


def test_ask_model_proposals_are_dropped_and_partial(monkeypatch):
    client, _, _ = make_client(
        monkeypatch, {"text": "답이에요.", "proposals": {"title": "바꾸면 안 됨"}})
    res = client.post(f"{PATH}?format=json", json=ASK_REQUEST, headers=AUTH)
    body = res.json()
    assert body["status"] == "partial"
    assert body["proposals"] == {}
    assert body["text"] == "답이에요."


def test_ask_overlong_answer_is_cut_and_partial(monkeypatch):
    client, _, _ = make_client(monkeypatch, {"text": "가" * (LOVETREE_ANSWER_MAX_CHARS + 50), "proposals": {}})
    body = client.post(f"{PATH}?format=json", json=ASK_REQUEST, headers=AUTH).json()
    assert body["status"] == "partial"
    assert len(body["text"]) == LOVETREE_ANSWER_MAX_CHARS


def test_ask_bad_model_reply_is_unavailable(monkeypatch):
    client, _, _ = make_client(monkeypatch, "not json")
    body = client.post(f"{PATH}?format=json", json=ASK_REQUEST, headers=AUTH).json()
    assert body["status"] == "unavailable"


def test_ask_shares_the_daily_limit(monkeypatch):
    client, fake, _ = make_client(monkeypatch, daily_limit=1)
    first = client.post(f"{PATH}?format=json", json=ASK_REQUEST, headers=AUTH).json()
    second = client.post(f"{PATH}?format=json", json=ASK_REQUEST, headers=AUTH).json()
    assert first["status"] == "ok"
    assert second["status"] == "limited"
    assert len(fake.calls) == 1


def test_ask_unlimited_tier_skips_the_daily_limit(monkeypatch):
    client, fake, _ = make_client(monkeypatch, daily_limit=1)
    body = dict(ASK_REQUEST, user_tier="admin")
    for _ in range(3):
        assert client.post(f"{PATH}?format=json", json=body, headers=AUTH).json()["status"] == "ok"
    assert len(fake.calls) == 3


def _mutated(path, value):
    body = copy.deepcopy(ASK_REQUEST)
    target = body
    for key in path[:-1]:
        target = target[key]
    if value is _DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return body


_DELETE = object()


@pytest.mark.parametrize(("body", "field", "reason"), [
    (_mutated(("question",), "가" * 501), "question", "too_long"),
    (_mutated(("question",), "  "), "question", "invalid_value"),
    (_mutated(("question",), _DELETE), "question", "missing"),
    (_mutated(("history",), [{"role": "user", "content": "x"}] * 11), "history", "too_many"),
    (_mutated(("history",), [{"role": "system", "content": "x"}]), "history[0].role", "invalid_value"),
    (_mutated(("history",), [{"role": "user", "content": "x" * 1001}]), "history[0].content", "too_long"),
    (_mutated(("item", "text"), "x" * 2001), "item.text", "too_long"),
    (_mutated(("item", "extra"), "x"), "item.extra", "unknown_field"),
    (_mutated(("item", "email"), "x"), "item.email", "private_field"),
    (_mutated(("capture",), {}), "capture", "unknown_field"),
])
def test_ask_field_errors_name_field_and_reason(body, field, reason):
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(body)
    assert caught.value.field == field
    assert caught.value.reason == reason


def test_ask_route_400_does_not_echo_values(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    body = _mutated(("question",), "sentinel-echo-2538" + "가" * 600)
    res = client.post(PATH, json=body, headers=AUTH)
    assert res.status_code == 400
    assert "sentinel-echo-2538" not in res.text
    assert fake.calls == []


def test_ask_empty_item_text_is_allowed():
    request = validate_lovetree_input(_mutated(("item", "text"), ""))
    assert request["item"]["text"] == ""


def test_d1_store_accepts_the_ask_feature_label(tmp_path):
    path = tmp_path / "assistant-2538.sqlite3"
    binding = SqliteLedger(path)
    binding.apply_migrations()
    store = D1LovetreeStore(binding)
    fake = FakeAskModel(GOOD_ASK)
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    service = LovetreeAssistantService(model, store, day_factory=lambda: "2026-12-12")
    asyncio.run(service.assist(copy.deepcopy(ASK_REQUEST)))
    connection = binding.connect()
    rows = connection.execute(
        "SELECT feature,status,char_count FROM lovetree_assistant_calls ORDER BY id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [("ask", "ok", len(GOOD_ASK["text"]))]
    raw = path.read_bytes()
    for marker in SENTINELS:
        assert marker.encode() not in raw
    binding.close()
