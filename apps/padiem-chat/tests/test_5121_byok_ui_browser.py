"""#5121 PADIEM Custom customer UI in a real Chromium at PC and mobile sizes.

The real product-capabilities.js and mode-presentation.css run in Chromium. All
API calls are intercepted by Playwright: no PADIEM backend, B14, Engine or
provider is contacted, and no paid provider call is made.

#5824 rewrote the lane into one simple form: a single key input with a single
등록 button, the advanced section collapsed until the user opens it or the
detection fails, a one-line status plus 삭제 once registered, and no
provider/model name as a default, placeholder or pre-selection anywhere.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "static"
FAKE_KEY = "test-5121-synthetic-key-0123456789abcdef"
PROVIDER = "opencode-go"
MODEL = "opencode-go/beam-free"
DISPLAY_NAME = "Padiem Custom"
DEFAULT_ENDPOINT = "https://opencode.ai/inference/go/v1"
MANUAL_PROVIDER = "qa-manual"
MANUAL_DISPLAY_NAME = "QA Manual Provider"
MANUAL_MODELS = ["qa-model-1", "qa-model-2"]
CUSTOM_ENDPOINT = "https://gateway.example.test/v1"
REGISTERED_STATUS = "등록됨 · 사용 가능"

HARNESS = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>#5121 BYOK UI harness</title>
<style>
  :root {
    --line: #d9dee5;
    --text: #1c2530;
    --muted: #5b6672;
    --panel: rgba(255, 255, 255, .96);
    --accent: #79bce7;
    --accent-strong: #2f6f99;
  }
  html, body { height: 100%; margin: 0; }
  body {
    display: flex;
    flex-direction: column;
    justify-content: flex-end;
    font-family: sans-serif;
    color: var(--text);
  }
  .composer { padding: 16px; border-top: 1px solid var(--line); }
  .composer-tools { display: flex; gap: 8px; }
  .model-pill {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    min-height: 40px;
    padding: 0 12px;
    border: 1px solid var(--line);
    border-radius: 999px;
    background: #fff;
  }
</style>
</head>
<body>
  <main class="composer">
    <div class="composer-tools">
      <button type="button" class="model-pill">
        <span>Padiem Free</span>
        <span class="conversation-chip-depth" id="conversationChipDepth"></span>
        <span aria-hidden="true">▾</span>
      </button>
    </div>
  </main>
  <script src="./product-capabilities.js"></script>
</body>
</html>
"""


@pytest.fixture(scope="module")
def static_server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = urlsplit(self.path).path
            if path == "/harness.html":
                body = HARNESS.encode("utf-8")
                content_type = "text/html; charset=utf-8"
            else:
                relative = path.lstrip("/")
                target = (STATIC / relative).resolve()
                if not target.is_relative_to(STATIC) or not target.is_file():
                    self.send_error(404)
                    return
                body = target.read_bytes()
                content_type = (
                    "text/javascript; charset=utf-8" if target.suffix == ".js"
                    else "text/css; charset=utf-8" if target.suffix == ".css"
                    else "application/octet-stream"
                )
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        try:
            instance = playwright.chromium.launch()
        except Exception as exc:  # browser binary absent in a lean CI image
            pytest.skip(f"Chromium is unavailable: {exc}")
        yield instance
        instance.close()


def _provider_rows() -> list[dict]:
    return [
        {
            "provider": PROVIDER,
            "display_name": DISPLAY_NAME,
            "model": MODEL,
            "models": [MODEL],
            "default_endpoint": DEFAULT_ENDPOINT,
            "supports_custom_endpoint": True,
            "supports_model_listing": False,
            "supports_connection_test": False,
            "manual_model": False,
        },
        {
            "provider": MANUAL_PROVIDER,
            "display_name": MANUAL_DISPLAY_NAME,
            "model": "",
            "models": [],
            "default_endpoint": "https://qa-provider.example.test/v1",
            "supports_custom_endpoint": True,
            "supports_model_listing": True,
            "supports_connection_test": True,
            "manual_model": True,
        },
    ]


def _open_harness(browser, base_url: str, *, viewport: dict, auth_mode: str = "signed_in"):
    state = {
        "credentials": {},
        "put_bodies": [],
        "delete_urls": [],
        "credential_gets": 0,
        "model_gets": [],
        "test_gets": [],
        "request_urls": [],
        "byok_counts": {"detect": 0, "register": 0},
        "byok_detect_result": None,
        "verify_bodies": [],
        "verify_fail": None,
    }
    context = browser.new_context(viewport=viewport)
    page = context.new_page()
    page.on("dialog", lambda dialog: dialog.accept())
    page.on("request", lambda request: state["request_urls"].append(request.url))

    def handle(route, request):
        path = urlsplit(request.url).path
        if path == "/health":
            route.fulfill(status=200, json={"web_tools_ready": True, "deep_research_ready": True})
            return
        if path == "/api/auth/status":
            if auth_mode == "expired":
                route.fulfill(status=200, json={
                    "ready": True,
                    "authenticated": False,
                    "session_state": "expired",
                    "user": None,
                    "member_grade": "free",
                    "history_ready": False,
                    "project_files_ready": False,
                })
            else:
                route.fulfill(status=200, json={
                    "ready": True,
                    "authenticated": True,
                    "session_state": "signed_in",
                    "user": {"name": "테스터"},
                    "member_grade": "free",
                    "history_ready": True,
                    "project_files_ready": False,
                })
            return
        if path == "/api/b66/admin/me":
            route.fulfill(status=200, json={"ok": True, "admin": False})
            return
        if path == "/api/byok/detect":
            state["byok_counts"]["detect"] += 1
            body = json.loads(request.post_data or "{}")
            assert body.get("key") == FAKE_KEY
            result = state["byok_detect_result"] or {
                "provider": MANUAL_PROVIDER,
                "endpoint": CUSTOM_ENDPOINT,
                "models": MANUAL_MODELS,
                "verified": True,
                "reason": "공급자 연결을 확인했습니다.",
            }
            route.fulfill(status=200, json=result)
            return
        if path == "/api/byok/register":
            state["byok_counts"]["register"] += 1
            body = json.loads(request.post_data or "{}")
            state["credentials"][body["provider"]] = {
                "last4": str(body.get("key", ""))[-4:],
                "endpoint": CUSTOM_ENDPOINT,
            }
            route.fulfill(status=200, json={
                "ok": True,
                "selection": {"provider": body["provider"], "model": body["model"]},
                "models": MANUAL_MODELS,
            })
            return
        if path == "/api/chat/custom/credential/verify":
            body = json.loads(request.post_data or "{}")
            state["verify_bodies"].append(body)
            if state["verify_fail"]:
                status, payload = state["verify_fail"]
                route.fulfill(status=status, json=payload)
                return
            models = [MODEL] if body.get("provider") == PROVIDER else MANUAL_MODELS
            route.fulfill(status=200, json={
                "ok": True,
                "verified": True,
                "provider": body.get("provider"),
                "endpoint": body.get("endpoint") or "https://example.test/v1",
                "endpoint_is_default": not body.get("endpoint"),
                "key_first4": "test",
                "key_last4": "cdef",
                "key_masked": "test…cdef",
                "models_count": len(models),
                "models": models,
            })
            return
        if path == "/api/chat/custom/credential":
            if request.method == "GET":
                state["credential_gets"] += 1
                credentials = [
                    {
                        "provider": provider,
                        "key_last4": row["last4"],
                        "endpoint": row.get("endpoint", ""),
                        "endpoint_is_default": not row.get("endpoint"),
                    }
                    for provider, row in state["credentials"].items()
                ]
                route.fulfill(status=200, json={
                    "ok": True,
                    "credentials": credentials,
                    "providers": _provider_rows(),
                })
                return
            if request.method == "PUT":
                body = request.post_data or ""
                state["put_bodies"].append(body)
                payload = json.loads(body)
                provider = str(payload.get("provider", ""))
                state["credentials"][provider] = {
                    "last4": str(payload.get("api_key", ""))[-4:],
                    "endpoint": str(payload.get("endpoint", "")),
                }
                route.fulfill(status=200, json={
                    "ok": True,
                    "credential": {
                        "provider": provider,
                        "key_last4": state["credentials"][provider]["last4"],
                        "endpoint": state["credentials"][provider]["endpoint"],
                        "endpoint_is_default": not state["credentials"][provider]["endpoint"],
                    },
                })
                return
            if request.method == "DELETE":
                state["delete_urls"].append(request.url)
                provider = urlsplit(request.url).query.removeprefix("provider=")
                state["credentials"].pop(provider, None)
                route.fulfill(status=200, json={"ok": True, "deleted": True})
                return
        if path == "/api/chat/custom/models":
            provider = urlsplit(request.url).query.removeprefix("provider=")
            state["model_gets"].append(provider)
            route.fulfill(status=200, json={
                "ok": True,
                "provider": provider,
                "models": MANUAL_MODELS,
                "source": "provider",
            })
            return
        if path == "/api/chat/custom/credential/test":
            provider = urlsplit(request.url).query.removeprefix("provider=")
            state["test_gets"].append(provider)
            route.fulfill(status=200, json={
                "ok": True,
                "provider": provider,
                "models_count": len(MANUAL_MODELS),
                "source": "provider",
            })
            return
        route.fulfill(status=404, json={"error": {"code": "not_found"}})

    page.route("**/api/**", handle)
    page.goto(base_url + "/harness.html", wait_until="domcontentloaded")
    page.wait_for_function(
        "() => document.querySelector('.model-pill')?.dataset.modeControl === 'true'"
    )
    return page, state, context


def _open_picker(page) -> None:
    page.locator(".model-pill").click()
    expect(page.locator(".mode-presentation-panel")).to_be_visible()
    page.wait_for_function(
        "() => getComputedStyle(document.querySelector('.mode-custom-section')).borderTopWidth === '1px'"
    )


def _open_custom(page) -> None:
    page.locator('[data-mode-value="custom"]').click()
    # #9346 2단계: the flow starts at the provider choice on the main screen.
    expect(page.locator("#modeCustomProvider")).to_be_focused()


def _assert_first_open_shape(page) -> None:
    """#9346 2단계 acceptance: the provider select is on the main screen, one
    key input, 키 확인+저장 buttons (저장 disabled until verified), the model
    control hidden until a verify succeeds, advanced collapsed."""
    credential = page.locator(".mode-custom-credential")
    inputs = credential.locator("input:visible")
    assert inputs.count() == 1
    assert inputs.first.get_attribute("id") == "modeAutoByokKey"
    expect(page.locator("#modeCustomProvider")).to_be_visible()
    expect(page.locator("#modeCustomModelSelect")).to_be_hidden()
    expect(page.locator("#modeCustomModelInput")).to_be_hidden()
    buttons = credential.locator("button:visible")
    assert buttons.count() == 2
    assert page.locator("#modeAutoByokVerify").inner_text().strip() == "키 확인"
    save_button = page.locator("#modeAutoByokRegister")
    assert save_button.inner_text().strip() == "저장"
    expect(save_button).to_be_disabled()
    # No second key form anywhere: the old 자동 확인 action and the old
    # 고급 key input do not exist in the module at all.
    html = page.locator(".mode-custom-credential").inner_html()
    assert "modeCustomApiKey" not in html
    assert "modeAutoByokResult" not in html
    assert page.get_by_text("자동 확인").count() == 0
    assert page.locator("#modeCustomAdvanced").evaluate("el => el.open") is False
    expect(page.locator(".mode-custom-status")).to_be_hidden()
    expect(page.locator(".mode-custom-message")).to_be_hidden()
    expect(page.locator(".mode-custom-delete")).to_be_hidden()
    expect(page.locator(".mode-custom-test")).to_be_hidden()
    # No provider/model id leaks as a default: display names in the select
    # are the member's own choices, never ids, and no model is pre-picked.
    panel_text = page.locator(".mode-presentation-panel").inner_text()
    assert PROVIDER not in panel_text
    assert MODEL not in panel_text


def _assert_panel_inside_viewport(page, width: int, height: int) -> None:
    box = page.locator(".mode-presentation-panel").bounding_box()
    assert box is not None
    assert box["x"] >= 0
    assert box["y"] >= 0
    assert box["x"] + box["width"] <= width + 0.5
    assert box["y"] + box["height"] <= height + 0.5


def _assert_no_key_leak(page, key: str) -> None:
    assert page.evaluate("needle => document.documentElement.outerHTML.includes(needle)", key) is False
    storage = page.evaluate(
        "() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage })"
    )
    assert key not in storage


def test_first_open_shows_one_input_one_button_and_no_errors(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    try:
        _open_picker(page)
        _assert_panel_inside_viewport(page, 1280, 900)
        expect(page.locator("[data-mode-title]")).to_have_text("모델 · 생각 깊이")
        expect(page.locator("#modeCustomTitle")).to_have_text("내 API 키")
        expect(page.locator(".mode-custom-heading")).not_to_contain_text("(Padiem Custom)")
        assert page.locator(
            ".mode-custom-heading .status-spark, .mode-custom-heading svg,"
            " .mode-custom-heading img, .mode-custom-heading [aria-hidden='true']"
        ).count() == 0
        panel_text = page.locator(".mode-presentation-panel").inner_text()
        assert "업데이트 내역" not in panel_text
        assert "연결 테스트" not in panel_text

        custom_option = page.locator('[data-mode-value="custom"]')
        assert custom_option.is_enabled()
        assert DISPLAY_NAME in custom_option.inner_text()
        # #6828: the grade row never names the supplier or an internal model id.
        assert PROVIDER not in custom_option.inner_text()
        assert MODEL not in custom_option.inner_text()
        assert "Padiem Free" in page.locator('[data-mode-value="free"]').inner_text()

        _open_custom(page)
        _assert_first_open_shape(page)
        assert state["credential_gets"] >= 1
        # Every request stayed on the local harness: no provider endpoint at all.
        assert all(url.startswith(static_server) for url in state["request_urls"])
    finally:
        context.close()


def test_desktop_register_replace_delete_and_selection(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    try:
        _open_picker(page)
        _open_custom(page)
        _assert_first_open_shape(page)

        # #9346 2단계: provider on the main screen, key, one 키 확인, then the
        # model choice appears on the same screen, then 저장.
        provider_select = page.locator("#modeCustomProvider")
        expect(provider_select).to_be_visible()
        assert provider_select.locator("option").nth(0).get_attribute("value") == ""
        assert provider_select.locator("option").nth(0).inner_text() == "선택하세요"
        provider_select.select_option(PROVIDER)
        expect(page.locator("#modeCustomModelSelect")).to_be_hidden()
        key_input = page.locator("#modeAutoByokKey")
        key_input.fill(FAKE_KEY)
        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "키가 확인됐어요. 쓸 모델을 골라 주세요.")
        expect(page.locator(".mode-custom-message")).to_have_attribute("data-state", "ok")
        assert key_input.input_value() == FAKE_KEY  # kept until the save
        model_select = page.locator("#modeCustomModelSelect")
        expect(model_select).to_be_visible()
        assert model_select.input_value() == ""  # no model pre-picked
        model_select.select_option(MODEL)
        page.locator("#modeAutoByokRegister").click()

        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        # success is the one-line status plus 삭제 — no second message
        # repeating it, no key input left behind.
        expect(page.locator(".mode-custom-message")).to_be_hidden()
        expect(key_input).to_be_hidden()
        assert key_input.input_value() == ""
        _assert_no_key_leak(page, FAKE_KEY)
        delete_button = page.locator(".mode-custom-delete")
        expect(delete_button).to_be_visible()
        expect(page.locator("#modeAutoByokRegister")).to_be_hidden()
        expect(page.locator("#modeAutoByokVerify")).to_be_hidden()

        assert state["verify_bodies"] == [{"provider": PROVIDER, "api_key": FAKE_KEY}]
        assert len(state["put_bodies"]) == 1
        assert json.loads(state["put_bodies"][0]) == {"provider": PROVIDER, "api_key": FAKE_KEY}

        # The saved custom provider/model is the selection the Chat request uses.
        custom_option = page.locator('[data-mode-value="custom"]')
        custom_option.click()
        expect(page.locator(".mode-presentation-panel")).to_be_hidden()
        # #9569: 칩은 "등급 · 생각 깊이 ▾" 모양이라 등급 이름은 첫 스팬에 있다.
        assert page.locator(".model-pill span").first.inner_text().strip() == "Padiem Custom"
        assert page.locator(".model-pill").get_attribute("data-model-selection") == "custom"
        selection = page.evaluate("() => window.PadiemCustomSelection.get()")
        assert selection == {"provider": PROVIDER, "model": MODEL, "reasoning_effort": None}

        # Delete uses the provider query parameter and no request body.
        page.locator(".model-pill").click()
        delete_button.click()
        expect(page.locator(".mode-custom-message")).to_have_text("API 키를 삭제했습니다.")
        assert len(state["delete_urls"]) == 1
        deleted = urlsplit(state["delete_urls"][0])
        assert deleted.path == "/api/chat/custom/credential"
        assert deleted.query == f"provider={PROVIDER}"
        # Back to the simple first-open shape after the delete.
        expect(page.locator(".mode-custom-status")).to_be_hidden()
        expect(page.locator("#modeAutoByokKey")).to_be_visible()
        expect(page.locator("#modeAutoByokRegister")).to_be_visible()
        expect(page.locator(".mode-custom-delete")).to_be_hidden()
        _assert_no_key_leak(page, FAKE_KEY)

        assert all(url.startswith(static_server) for url in state["request_urls"])
        assert all(FAKE_KEY not in url for url in state["request_urls"])
    finally:
        context.close()


def test_multi_provider_manual_model_endpoint_model_list_and_connection_test(
    browser, static_server
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1280, "height": 900}
    )
    try:
        _open_picker(page)
        _open_custom(page)
        provider_select = page.locator("#modeCustomProvider")
        expect(provider_select).to_be_visible()
        expect(provider_select.locator("option")).to_have_count(3)
        assert provider_select.locator("option").nth(0).get_attribute("value") == ""
        assert provider_select.locator("option").nth(1).get_attribute("value") == PROVIDER
        assert provider_select.locator("option").nth(2).get_attribute("value") == MANUAL_PROVIDER

        provider_select.select_option(MANUAL_PROVIDER)
        # Before a successful verify the model control stays hidden; the
        # endpoint lives in the advanced section and suggests no address.
        expect(page.locator("#modeCustomModelInput")).to_be_hidden()
        expect(page.locator("#modeCustomModelSelect")).to_be_hidden()
        expect(page.locator("#modeCustomEndpoint")).to_be_hidden()
        page.locator("#modeCustomAdvanced").evaluate("el => { el.open = true; }")
        expect(page.locator("#modeCustomEndpoint")).to_be_visible()
        assert page.locator("#modeCustomEndpoint").get_attribute("placeholder") == (
            "https://<your-endpoint>/v1"
        )
        assert page.locator("#modeCustomEndpoint").input_value() == ""

        # Lane choice without a verified key opens the flow at the key field
        # (provider already chosen) and makes no selection.
        page.locator('[data-mode-value="custom"]').click()
        expect(page.locator("#modeAutoByokKey")).to_be_focused()
        assert page.evaluate("() => window.PadiemCustomSelection.get()") is None

        page.locator("#modeCustomEndpoint").fill(CUSTOM_ENDPOINT)
        page.locator("#modeAutoByokKey").fill(FAKE_KEY)
        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "키가 확인됐어요. 쓸 모델을 골라 주세요.")
        assert state["verify_bodies"] == [{
            "provider": MANUAL_PROVIDER, "api_key": FAKE_KEY, "endpoint": CUSTOM_ENDPOINT}]
        model_input = page.locator("#modeCustomModelInput")
        expect(model_input).to_be_visible()
        model_input.fill(MANUAL_MODELS[0])
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        expect(page.locator(".mode-custom-message")).to_be_hidden()

        saved = json.loads(state["put_bodies"][-1])
        assert saved == {
            "provider": MANUAL_PROVIDER,
            "api_key": FAKE_KEY,
            "endpoint": CUSTOM_ENDPOINT,
        }
        _assert_no_key_leak(page, FAKE_KEY)

        # The model list and the connection test are real server calls made
        # only after a key exists. No provider origin is contacted by the page.
        load_models = page.locator(".mode-custom-model-load")
        expect(load_models).to_be_visible()
        load_models.click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "사용할 수 있는 모델을 불러왔습니다."
        )
        assert state["model_gets"] == [MANUAL_PROVIDER]
        datalist = page.locator("#modeCustomModelOptions option")
        expect(datalist).to_have_count(len(MANUAL_MODELS))
        assert page.locator("#modeCustomModelInput").get_attribute("list") == (
            "modeCustomModelOptions"
        )

        test_button = page.locator(".mode-custom-test")
        expect(test_button).to_be_visible()
        test_button.click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "키가 잘 연결되었습니다."
        )
        assert state["test_gets"] == [MANUAL_PROVIDER]

        page.locator('[data-mode-value="custom"]').click()
        expect(page.locator(".mode-presentation-panel")).to_be_hidden()
        selection = page.evaluate("() => window.PadiemCustomSelection.get()")
        assert selection == {"provider": MANUAL_PROVIDER, "model": MANUAL_MODELS[0], "reasoning_effort": None}
        assert page.locator(".model-pill").get_attribute("data-model-selection") == "custom"

        assert all(url.startswith(static_server) for url in state["request_urls"])
        assert all(FAKE_KEY not in url for url in state["request_urls"])
    finally:
        context.close()


def test_verify_then_choose_model_then_save_without_exposing_the_key(
    browser, static_server
) -> None:
    """#9346 2단계: provider → paste → 키 확인(verify 1회) → model choice on the
    same screen → 저장(PUT). The advanced section stays collapsed throughout."""
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    console = []
    page.on("console", lambda message: console.append(message.text))
    try:
        _open_picker(page)
        _open_custom(page)
        assert page.locator("#modeCustomAdvanced").evaluate("el => el.open") is False
        page.locator("#modeCustomProvider").select_option(MANUAL_PROVIDER)
        key = page.locator("#modeAutoByokKey")
        key.fill(FAKE_KEY)
        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "키가 확인됐어요. 쓸 모델을 골라 주세요.")
        expect(page.locator("#modeCustomModelInput")).to_be_visible()
        page.locator("#modeCustomModelInput").fill(MANUAL_MODELS[0])
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        expect(page.locator(".mode-custom-message")).to_be_hidden()
        assert key.input_value() == ""
        expect(key).to_be_hidden()
        assert page.locator("#modeCustomAdvanced").evaluate("el => el.open") is False
        assert page.evaluate("window.PadiemCustomSelection.get()") == {
            "provider": MANUAL_PROVIDER, "model": MANUAL_MODELS[0], "reasoning_effort": None,
        }
        assert state["verify_bodies"] == [{"provider": MANUAL_PROVIDER, "api_key": FAKE_KEY}]
        assert len(state["put_bodies"]) == 1
        assert state["byok_counts"] == {"detect": 0, "register": 0}
        assert not any(FAKE_KEY in line for line in console)
        _assert_no_key_leak(page, FAKE_KEY)
        assert all(url.startswith(static_server) for url in state["request_urls"])
    finally:
        context.close()


def test_mobile_custom_key_form_fits_and_stays_touch_sized(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 390, "height": 844})
    try:
        _open_picker(page)
        _assert_panel_inside_viewport(page, 390, 844)
        _open_custom(page)
        _assert_first_open_shape(page)

        key_input = page.locator("#modeAutoByokKey")
        box = page.locator(".mode-presentation-panel").bounding_box()
        assert box is not None
        assert box["width"] <= 390
        register_box = page.locator("#modeAutoByokRegister").bounding_box()
        assert register_box is not None and register_box["height"] >= 44
        assert key_input.bounding_box()["height"] >= 44

        page.locator("#modeCustomProvider").select_option(PROVIDER)
        key_input.fill(FAKE_KEY)
        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "키가 확인됐어요. 쓸 모델을 골라 주세요.")
        page.locator("#modeCustomModelSelect").select_option(MODEL)
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        assert key_input.input_value() == ""
        _assert_no_key_leak(page, FAKE_KEY)
        _assert_panel_inside_viewport(page, 390, 844)
    finally:
        context.close()


def test_mobile_picker_scrolls_internally_to_reach_the_key_actions(
    browser, static_server
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 390, "height": 560}
    )
    try:
        _open_picker(page)
        _open_custom(page)

        metrics = page.evaluate(
            """() => {
              const panel = document.querySelector('.mode-presentation-panel');
              const style = getComputedStyle(panel);
              return {
                scrollHeight: panel.scrollHeight,
                clientHeight: panel.clientHeight,
                overflowY: style.overflowY,
                overscroll: style.overscrollBehavior,
                pageY: window.scrollY,
              };
            }"""
        )
        assert metrics["overflowY"] == "auto"
        assert metrics["overscroll"] == "contain"
        assert metrics["scrollHeight"] > metrics["clientHeight"]
        assert metrics["pageY"] == 0

        page.evaluate(
            "() => { const panel = document.querySelector('.mode-presentation-panel'); panel.scrollTop = panel.scrollHeight; }"
        )
        assert page.evaluate(
            "() => document.querySelector('.mode-presentation-panel').scrollTop"
        ) > 0
        assert page.evaluate("() => window.scrollY") == 0

        register = page.locator("#modeAutoByokRegister")
        register.scroll_into_view_if_needed()
        expect(register).to_be_visible()
        panel_box = page.locator(".mode-presentation-panel").bounding_box()
        register_box = register.bounding_box()
        assert panel_box is not None and register_box is not None
        assert register_box["y"] >= panel_box["y"] - 0.5
        assert register_box["y"] + register_box["height"] <= panel_box["y"] + panel_box["height"] + 0.5
        _assert_panel_inside_viewport(page, 390, 560)
        _assert_no_key_leak(page, FAKE_KEY)
    finally:
        context.close()


def test_dark_mode_keeps_the_picker_and_key_form_readable(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    try:
        page.evaluate(
            """() => {
              document.documentElement.dataset.theme = 'dark';
              document.documentElement.style.setProperty('--text', '#eef2f7');
              document.documentElement.style.setProperty('--muted', '#a9b4c0');
            }"""
        )
        _open_picker(page)
        background = page.evaluate(
            "() => getComputedStyle(document.querySelector('.mode-presentation-panel')).backgroundColor"
        )
        assert "14, 18, 26" in background
        expect(page.locator("#modeCustomTitle")).to_be_visible()
        _open_custom(page)
        _assert_first_open_shape(page)
    finally:
        context.close()


def test_expired_session_shows_the_login_state_without_opening_the_key_form(
    browser, static_server
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1280, "height": 900}, auth_mode="expired"
    )
    try:
        _open_picker(page)
        custom_option = page.locator('[data-mode-value="custom"]')
        expect(custom_option).to_be_disabled()
        assert "세션 만료" in custom_option.inner_text()
        guest_note = page.locator(".mode-custom-guest-note")
        expect(guest_note).to_be_visible()
        expect(guest_note).to_contain_text("로그인이 만료되었습니다")
        expect(page.locator(".mode-custom-credential")).to_be_hidden()
        assert state["credential_gets"] == 0
    finally:
        context.close()
