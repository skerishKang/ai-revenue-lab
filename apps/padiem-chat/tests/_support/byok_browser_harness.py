"""Shared BYOK browser harness (#5121/#5824/#9346): real product-capabilities.js
in Chromium, every API intercepted, fake key only. Lives in _support so test
files do not import other test files (ratchet: test-to-test edges). HARNESS is
kept here too; the static server below serves it.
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

STATIC = Path(__file__).resolve().parents[2] / "static"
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
  <div id="messageList" hidden></div>
  <template id="assistantMessageTemplate"><article class="message assistant-message"><div class="assistant-body"><div class="assistant-meta"><span data-assistant-product>Padiem Chat</span><span data-runtime-label></span></div><div class="assistant-content"></div></div></article></template>
  <form class="composer" id="composerForm">
    <input id="messageInput" type="text">
    <button id="sendButton" type="submit">보내기</button>
  </form>
  <script src="./product-capabilities.js"></script>
<script src="./byok-one-screen.js"></script>
<script src="./byok-trash.js"></script>
<script src="./chat-key-card.js"></script>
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
        "trashed": {},
        "restore_urls": [],
        "permanent_urls": [],
        "put_bodies": [],
        "delete_urls": [],
        "credential_gets": 0,
        "model_gets": [],
        "test_gets": [],
        "request_urls": [],
        "credential_mutations": [],
        "byok_counts": {"detect": 0, "register": 0},
        "byok_register_bodies": [],
        "byok_detect_result": None,
        "key_scope_options": ["self"],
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
            state["byok_register_bodies"].append(body)
            provider = str(body.get("provider") or "")
            state["credentials"][provider] = {
                "last4": str(body.get("key", ""))[-4:],
                "endpoint": CUSTOM_ENDPOINT,
            }
            route.fulfill(status=200, json={
                "ok": True,
                "selection": {"provider": provider, "model": body.get("model")},
                "models": MANUAL_MODELS,
            })
            return
        if path == "/api/chat/custom/credential/verify":
            state["credential_mutations"].append(("verify", request.method))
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
                    "trashed_credentials": [
                        {
                            "provider": provider,
                            "key_last4": row["last4"],
                            "deleted_at": row["deleted_at"],
                        }
                        for provider, row in state["trashed"].items()
                    ],
                    "providers": _provider_rows(),
                    "key_scope_options": state["key_scope_options"],
                })
                return
            if request.method == "PUT":
                state["credential_mutations"].append(("save", request.method))
                body = request.post_data or ""
                state["put_bodies"].append(body)
                payload = json.loads(body)
                provider = str(payload.get("provider", ""))
                state["credentials"][provider] = {
                    "last4": str(payload.get("api_key", ""))[-4:],
                    "endpoint": str(payload.get("endpoint", "")),
                }
                # #9911: a fresh save over a trashed row brings the key live.
                state["trashed"].pop(provider, None)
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
                # #9911: delete moves the row to trash; it stays restorable.
                row = state["credentials"].pop(provider, None)
                if row is not None:
                    state["trashed"][provider] = {
                        "last4": row["last4"],
                        "deleted_at": "2026-01-01T00:00:00Z",
                    }
                route.fulfill(status=200, json={"ok": True, "deleted": True})
                return
        if path == "/api/chat/custom/credential/restore":
            state["restore_urls"].append(request.url)
            provider = urlsplit(request.url).query.removeprefix("provider=")
            row = state["trashed"].pop(provider, None)
            if row is not None:
                state["credentials"][provider] = {"last4": row["last4"], "endpoint": ""}
            route.fulfill(status=200, json={"ok": True, "restore": True, "provider": provider})
            return
        if path == "/api/chat/custom/credential/permanent":
            state["permanent_urls"].append(request.url)
            provider = urlsplit(request.url).query.removeprefix("provider=")
            state["trashed"].pop(provider, None)
            route.fulfill(status=200, json={"ok": True, "purge": True, "provider": provider})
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
    expect(page.locator("#modeAutoByokKey")).to_be_focused()


def _assert_first_open_shape(page) -> None:
    """The main form has one key input and one register action."""
    credential = page.locator(".mode-custom-credential")
    inputs = credential.locator("input:visible")
    assert inputs.count() == 1
    assert inputs.first.get_attribute("id") == "modeAutoByokKey"
    expect(page.locator("#modeCustomProvider")).to_be_hidden()
    expect(page.locator("#modeCustomModelSelect")).to_be_hidden()
    expect(page.locator("#modeCustomModelInput")).to_be_hidden()
    buttons = credential.locator("button:visible")
    assert buttons.count() == 1
    save_button = page.locator("#modeAutoByokRegister")
    assert save_button.inner_text().strip() == "등록"
    expect(save_button).to_be_enabled()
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
