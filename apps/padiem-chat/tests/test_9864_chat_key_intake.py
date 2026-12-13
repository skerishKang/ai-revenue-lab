"""#9864 PR1: 대화에 붙인 키는 가리고, 확인 뒤에만 BYOK(self)로 등록한다.

모든 키는 가짜 값이다. 공급처 호출은 MockTransport로 막으며, 실제 호출은
하지 않는다. 회원에게 공용·등급별 범위를 억지로 넣은 요청은 검증 호출
전에 거절되어야 한다.
"""
from __future__ import annotations

import logging

import httpx
import pytest

from _support import byok_product_e2e as support

OWNER = support.OWNER
PROVIDER = "openai"
RAW_KEY = "sk-test-9864-owner-key-AAAA1111"
MASKED_KEY = f"{RAW_KEY[:4]}…{RAW_KEY[-4:]}"

NEW_MIGRATIONS = ("161_byok_key_first4.sql", "162_byok_credential_events.sql")


@pytest.fixture
def migrations(monkeypatch):
    monkeypatch.setattr(support, "MIGRATIONS", support.MIGRATIONS + NEW_MIGRATIONS)


def models_upstream(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "gpt-test-a"}, {"id": "gpt-test-b"}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})


def build(recorder=None):
    return support.build_app(recorder)


def refusing(request: httpx.Request) -> httpx.Response:
    return httpx.Response(401, json={"error": {"message": f"invalid key {RAW_KEY}", "code": "bad_key"}})


def audit_rows(d1) -> list[dict]:
    return [
        dict(row)
        for row in d1.conn.execute(
            "SELECT user_id,provider_id,action,result,created_at "
            "FROM chat_custom_credential_events ORDER BY rowid"
        )
    ]


def stored_message_text(d1) -> str:
    rows = d1.conn.execute("SELECT role,content FROM messages ORDER BY sequence_number").fetchall()
    return "\n".join(str(row[1]) for row in rows)


async def chat_stream(app, content: str, uid=OWNER):
    return await support.request(
        app, "POST", "/api/chat/stream", uid=uid,
        json_body={"messages": [{"role": "user", "content": content}]},
    )


@pytest.mark.asyncio
async def test_pasted_key_shows_masked_card_and_saves_nothing(migrations, caplog):
    caplog.set_level(logging.INFO)
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)

    response = await chat_stream(app, f"이 키 등록해 줘 {RAW_KEY}")
    assert response.status_code == 200, response.text
    events = support.sse_events(response.text)
    done = [data for kind, data in events if kind == "done"]
    assert done, response.text
    card = done[0].get("key_registration_card") or {}
    assert card.get("key_masked") == MASKED_KEY
    assert card.get("provider_id") == PROVIDER
    assert card.get("scope_options") == ["self"]
    assert card.get("default_scope") == "self"
    assert RAW_KEY not in response.text
    assert MASKED_KEY in response.text
    # 확인 카드 단계에서는 모델·검증 호출도 없고, 저장된 키도 없다.
    assert recorder.requests == []
    assert app.state.b14_client.calls == 0
    assert await store.api_key(OWNER, PROVIDER) is None
    assert audit_rows(d1) == []
    # 저장된 대화에는 가린 키만 남는다.
    assert RAW_KEY not in stored_message_text(d1)
    assert MASKED_KEY in stored_message_text(d1)
    assert RAW_KEY not in caplog.text


@pytest.mark.asyncio
async def test_completed_chat_paste_also_masks_and_saves_nothing(migrations):
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)

    response = await support.request(
        app, "POST", "/api/chat", uid=OWNER,
        json_body={"messages": [{"role": "user", "content": RAW_KEY}]},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["key_registration_card"]["key_masked"] == MASKED_KEY
    assert RAW_KEY not in response.text
    assert recorder.requests == []
    assert await store.api_key(OWNER, PROVIDER) is None
    assert RAW_KEY not in stored_message_text(d1)


@pytest.mark.asyncio
async def test_key_in_earlier_message_is_masked_before_custom_model_call(migrations):
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)
    await support.save_key(app, OWNER, RAW_KEY)
    recorder.requests.clear()

    response = await support.request(
        app, "POST", "/api/chat/stream", uid=OWNER,
        json_body={
            "messages": [
                {"role": "user", "content": f"메모: {RAW_KEY}"},
                {"role": "assistant", "content": "확인했습니다."},
                {"role": "user", "content": "이어서 설명해 줘"},
            ],
            "custom": {"provider": support.PROVIDER_ID, "model": support.MODEL_ID},
        },
    )
    assert response.status_code == 200, response.text
    assert RAW_KEY not in response.text
    assert recorder.requests, "custom lane should have called the fake provider"
    sent = recorder.sent(0)
    assert RAW_KEY not in str(sent)
    assert MASKED_KEY in str(sent)
    assert RAW_KEY not in stored_message_text(d1)


@pytest.mark.asyncio
async def test_register_with_self_scope_saves_once_after_verify(migrations, caplog):
    caplog.set_level(logging.INFO)
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)

    # 카드를 본 뒤에도 등록 버튼을 누르기 전에는 아무것도 저장되지 않는다.
    await chat_stream(app, f"이 키 등록해 줘 {RAW_KEY}")
    assert await store.api_key(OWNER, PROVIDER) is None
    assert audit_rows(d1) == []

    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "self"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["scope"] == "self"
    assert payload["credential"]["key_masked"] == MASKED_KEY
    assert RAW_KEY not in response.text
    assert len(recorder.requests) == 1, "registration must probe exactly once via detect"
    assert await store.api_key(OWNER, PROVIDER) == RAW_KEY
    assert [(r["action"], r["result"]) for r in audit_rows(d1)] == [("register", "success")]
    assert RAW_KEY not in repr(audit_rows(d1))
    assert RAW_KEY not in caplog.text


@pytest.mark.asyncio
async def test_register_verify_failure_saves_nothing(migrations, caplog):
    caplog.set_level(logging.INFO)
    recorder = support.ProviderRecorder(refusing)
    app, d1, _history, store, recorder = build(recorder)

    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "self"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["ok"] is False
    assert RAW_KEY not in response.text
    assert await store.api_key(OWNER, PROVIDER) is None
    assert [(r["action"], r["result"]) for r in audit_rows(d1)] == [("register", "failure")]
    assert RAW_KEY not in repr(audit_rows(d1))
    assert RAW_KEY not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["shared", "tier"])
async def test_member_forced_privileged_scope_rejected_before_any_probe(migrations, scope):
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)

    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": scope},
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "key_registration_scope_forbidden"
    assert RAW_KEY not in response.text
    assert recorder.requests == [], "scope refusal must happen before any provider probe"
    assert await store.api_key(OWNER, PROVIDER) is None

    put = await support.request(
        app, "PUT", "/api/chat/custom/credential", uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY, "scope": scope},
    )
    assert put.status_code == 403, put.text
    assert put.json()["error"]["code"] == "key_registration_scope_forbidden"
    assert RAW_KEY not in put.text
    assert recorder.requests == []
    assert await store.api_key(OWNER, PROVIDER) is None


@pytest.mark.asyncio
async def test_unknown_scope_rejected_before_any_probe(migrations):
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)
    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "everyone"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "key_registration_scope_invalid"
    assert recorder.requests == []
    assert await store.api_key(OWNER, PROVIDER) is None


class _AdminRoleStore:
    async def role_for(self, user_id: str) -> str:
        return "ADMIN"


@pytest.mark.asyncio
async def test_admin_privileged_scope_is_pr2_unavailable_not_saved_as_self(migrations):
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)
    app.state.platform_admin_role_store = _AdminRoleStore()

    response = await support.request(
        app, "POST", "/api/byok/register", uid=OWNER,
        json_body={"key": RAW_KEY, "scope": "shared"},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "key_registration_scope_unavailable"
    assert recorder.requests == []
    assert await store.api_key(OWNER, PROVIDER) is None


@pytest.mark.asyncio
async def test_cancel_path_leaves_no_credential_and_no_audit(migrations):
    """취소 = 등록 호출을 하지 않는 것. 카드 뒤에 남은 것은 가린 대화뿐이다."""
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, _history, store, recorder = build(recorder)
    await chat_stream(app, f"이 키 등록해 줘 {RAW_KEY}")
    assert list(d1.conn.execute("SELECT * FROM chat_custom_provider_credentials")) == []
    assert audit_rows(d1) == []
    assert RAW_KEY not in stored_message_text(d1)


def test_client_card_module_contract():
    root = support.Path(__file__).resolve().parents[1]
    module = (root / "static" / "chat-key-card.js").read_text(encoding="utf-8")
    index = (root / "static" / "index.html").read_text(encoding="utf-8")
    assert "chat-key-card.js" in index
    assert index.index("byok-one-screen.js") < index.index("chat-key-card.js")
    assert "/api/byok/register" in module
    assert '"self"' in module
    # 취소는 입력칸을 비우고 어떤 저장 호출도 하지 않는다.
    assert "composerForm" in module
    assert "localStorage" not in module
    assert "sessionStorage" not in module
