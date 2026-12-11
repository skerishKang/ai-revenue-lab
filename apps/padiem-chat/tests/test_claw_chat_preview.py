from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from _android_handoff_storage_guard import assert_session_storage_is_handoff_only
from app.app_factory import create_app
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings

# #9663 stage 4: the Claw manual preview route is removed. The same handler
# contract is now exercised through the signed-in Util preview route, which
# delegates to claw_manual_intake_preview unchanged.
PREVIEW_PATH = "/api/util/quote/preview"
SESSION_SECRET = "preview-contract-session-secret-not-real-0000"
OWNER = "usr_" + "b" * 32


class _History:
    def __init__(self):
        self.users = {OWNER: SimpleNamespace(id=OWNER, email="owner@example.test")}

    async def get_user(self, user_id):
        return self.users.get(user_id)


@pytest.fixture
def client() -> TestClient:
    settings = Settings.from_values(
        runtime_mode="mock",
        live_enabled="false",
        auth_mode="google",
        public_base_url="https://chat.example.test",
        google_client_id="phase-quote.apps.googleusercontent.com",
        google_client_secret="unit-secret",
        session_secret=SESSION_SECRET,
        web_provider="off",
    )
    app = create_app(settings=settings, history_store=_History())
    test_client = TestClient(app, base_url="https://chat.example.test")
    test_client.cookies.set(
        SESSION_COOKIE,
        create_session_token(settings, OWNER, canonical_session_id="session_test_a"),
    )
    return test_client


def test_kagent_dependency_available() -> None:
    import pathlib
    import kagent
    from app.main import app as main_app

    assert main_app is not None
    assert hasattr(kagent, "__file__") and kagent.__file__ is not None
    kagent_path = pathlib.Path(kagent.__file__).resolve()
    assert "kagent" in str(kagent_path)


def test_claw_manual_intake_preview_success_quote(client: TestClient) -> None:
    payload = {
        "content": "가상 테스트: A업체가 9월 말까지 샘플 20개 견적서를 요청함.",
        "channel": "kakao",
        "action": "quote",
        "sender_hint": "A업체",
    }
    resp = client.post(PREVIEW_PATH, json=payload)
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store, max-age=0"
    data = resp.json()
    assert data["ok"] is True
    preview = data["preview"]
    assert "A업체" in preview["title"]
    assert "견적서 초안" in preview["title"]
    assert "가상 테스트" in preview["result_text"]
    assert preview["channel"] == "kakao"
    assert preview["action"] == "quote_draft"
    assert preview["connector_required"] is False
    assert preview["direct_kakao_send"] is False
    assert preview["direct_sms_send"] is False
    assert len(preview["disabled_actions"]) > 0


def test_claw_manual_intake_preview_all_actions(client: TestClient) -> None:
    actions = [
        ("quote", "견적서"),
        ("order", "발주서"),
        ("reply", "답장"),
        ("summary", "요청 사항 요약"),
    ]
    for act_key, expected_word in actions:
        payload = {
            "content": "업무 관련 테스트 본문 내용입니다.",
            "channel": "email",
            "action": act_key,
            "sender_hint": "B고객",
        }
        resp = client.post(PREVIEW_PATH, json=payload)
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert expected_word in data["preview"]["title"] or expected_word in data["preview"]["result_text"]


def test_claw_manual_intake_preview_requires_json(client: TestClient) -> None:
    resp = client.post(
        PREVIEW_PATH,
        content="not json",
        headers={"Content-Type": "text/plain"},
    )
    # #9663 stage 4: through the signed-in Util route the same-origin guard
    # owns the JSON-media rule, so its error shape has no "ok" flag; the
    # status and code contract is unchanged.
    assert resp.status_code == 415
    data = resp.json()
    assert data["error"]["code"] == "unsupported_media_type"


def test_claw_manual_intake_preview_empty_content_rejected(client: TestClient) -> None:
    payload = {
        "content": "   ",
        "channel": "sms",
        "action": "order",
    }
    resp = client.post(PREVIEW_PATH, json=payload)
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["error"]["code"] == "invalid_content"


def test_claw_manual_intake_preview_oversized_content_rejected(client: TestClient) -> None:
    payload = {
        "content": "A" * 12_010,
        "channel": "sms",
        "action": "order",
    }
    resp = client.post(PREVIEW_PATH, json=payload)
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["error"]["code"] == "content_too_long"


def test_claw_manual_intake_preview_invalid_channel_rejected(client: TestClient) -> None:
    payload = {
        "content": "샘플 주문 요청",
        "channel": "unsupported_channel",
        "action": "order",
    }
    resp = client.post(PREVIEW_PATH, json=payload)
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["error"]["code"] == "invalid_channel"


def test_claw_manual_intake_preview_invalid_action_rejected(client: TestClient) -> None:
    payload = {
        "content": "샘플 주문 요청",
        "channel": "kakao",
        "action": "forbidden_action",
    }
    resp = client.post(PREVIEW_PATH, json=payload)
    assert resp.status_code == 400
    data = resp.json()
    assert data["ok"] is False
    assert data["error"]["code"] == "invalid_action"


def test_claw_manual_intake_preview_oversized_body_rejected(client: TestClient) -> None:
    big_str = "x" * 70_000
    resp = client.post(
        PREVIEW_PATH,
        content=f'{{"content": "{big_str}"}}',
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code in (400, 413)
    data = resp.json()
    assert data["ok"] is False


def test_claw_static_assets_preserve_safe_dom_sinks() -> None:
    # #8060: shipped-source reads live in _support; assertions stay here.
    from _support.claw_chat_preview_source import app_js as _app_js
    from _support.claw_chat_preview_source import index_html as _index_html
    from _support.claw_chat_preview_source import run_js as _run_js
    from _support.claw_chat_preview_source import util_quote_js as _util_quote_js

    index_html = _index_html()
    app_js = _app_js()
    # #9663 stage 4: preview lives in the Util quote screen; the run module
    # owns the remaining Claw result-card DOM writes.
    run_js = _run_js()
    util_quote_js = _util_quote_js()

    # The never-wired disabled controls are gone; the false "Markdown download"
    # claim goes with them, while the real DOCX action stays in the result card.
    assert 'claw-disabled-control' not in index_html
    assert 'Markdown 다운로드' not in index_html
    assert 'id="clawResultDocx"' in index_html
    assert '메모리 저장 후보' not in index_html
    assert '이메일 발송' not in index_html
    assert '공유 링크' not in index_html

    # Endpoint must be wired in the shipped client code
    assert PREVIEW_PATH in util_quote_js
    assert "/api/claw/manual-intake/execute" in run_js

    # Preview must use textContent only
    assert "clawResultPreview.textContent =" in app_js + run_js
    assert "clawResultPreview.innerHTML" not in app_js + run_js

    # Browser persistence primitives forbidden
    forbidden_tokens = [
        "localStorage",
        "indexedDB",
        "cookieStore",
        "caches.open",
    ]
    for token in forbidden_tokens:
        assert token not in app_js
    assert_session_storage_is_handoff_only(app_js)



def test_claw_manual_preview_accepts_longer_than_legacy_4k(client: TestClient) -> None:
    content = "valid-user-message-" * 300 + chr(0xAC00) * 800
    assert len(content) > 4_000
    response = client.post(PREVIEW_PATH, json={
        "content": content, "channel": "kakao", "action": "reply",
    })
    assert response.status_code == 200
    assert content in response.json()["preview"]["result_text"]
