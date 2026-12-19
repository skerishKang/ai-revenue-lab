"""#9653 follow-up: an untouched new chat must send the depth it shows.

The picker display comes from the server-resolved grade (the GET answers
with the effective grade), while the composer payload carries the pill
tier name. When those names differ, the send path used to drop
conversation_options entirely, so a brand-new conversation (no stored
selection to fall back to) applied the grade default instead of the shown
depth. The server already resolves a mismatched tier name against the
effective grade row, so the shown depth must travel concretely.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

ORIGIN = "https://chat.test"
STATIC = Path(__file__).resolve().parents[1] / "static"
CID = "chat_" + "e" * 32


def _serve_asset(route, path):
    if urlsplit(route.request.url).netloc != urlsplit(ORIGIN).netloc:
        return route.abort()
    local = STATIC / path.lstrip("/")
    if local.is_file() and local.resolve().is_relative_to(STATIC):
        return route.fulfill(path=local)
    return route.fulfill(status=404)


class TierMismatchComposer:
    """Pill tier free, server-resolved grade max, shown depth deep."""

    def __init__(self):
        self.saves = {}
        self.sent = []

    def route(self, route):
        url = urlsplit(route.request.url)
        path, query = url.path, parse_qs(url.query)
        if url.netloc != urlsplit(ORIGIN).netloc:
            return route.abort()
        if path == "/api/auth/status":
            return route.fulfill(json={"ok": True, "ready": True, "authenticated": True,
                "user": {"name": "시험 계정"}, "member_grade": "max", "history_ready": True,
                "project_files_ready": False, "session_state": "signed_in"})
        if path == "/api/account/model-selection":
            return route.fulfill(json={"ok": True, "selection": {"tier": "free"},
                                       "restorable_tier": "free"})
        if path == "/api/chat/conversation-options":
            cid = query.get("conversation_id", [None])[0]
            if route.request.method == "PUT":
                self.saves[cid] = route.request.post_data_json
            selection = {"tier": "max", "model": None, "basis": "fixture-basis-a",
                         "depth": "deep", "input_chars": None}
            saved = self.saves.get(cid) if cid else None
            if isinstance(saved, dict) and saved.get("depth"):
                selection = {**selection, "depth": saved["depth"]}
            return route.fulfill(json={"tier": "max", "models": [
                {"ref": None, "basis": "fixture-basis-a", "label": None,
                 "depth_default": "deep", "depth_choices": ["off", "normal", "deep"],
                 "input_default": None, "input_max": None}],
                "administrator": False, "show_models": False, "grade_label": "Max",
                "selection": selection})
        if path == "/api/chat/stream":
            self.sent.append(route.request.post_data_json)
            return route.fulfill(content_type="text/event-stream", body=(
                'event: meta\ndata: {"stream":true}\n\n'
                'event: delta\ndata: {"delta":"시험 답변"}\n\n'
                'event: done\ndata: {"done":true,"conversation_id":"' + CID + '","answer":"시험 답변"}\n\n'
            ))
        if path == "/api/orchestration/status":
            return route.fulfill(json={"orchestration_ready": False, "authenticated": True})
        if path == "/health":
            return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
        if path.startswith("/api/"):
            return route.fulfill(json={"ok": True, "conversations": [], "list": [],
                                       "items": [], "providers": [], "credentials": []})
        return _serve_asset(route, "/index.html" if path == "/" else path)


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_untouched_new_chat_sends_shown_depth_when_pill_tier_differs():
    fixture = TierMismatchComposer()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => (document.getElementById('conversationChipDepth')||{})"
            ".textContent === '깊게'", timeout=6000)
        assert page.evaluate("window.PadiemTierSelection.get()") == "free"
        assert page.evaluate("document.getElementById('conversationDepth').value") == "deep"
        page.locator("#messageInput").fill("만지지 않고 그대로 보냅니다.")
        page.locator("#sendButton").click()
        expect(page.get_by_text("시험 답변", exact=True)).to_be_visible(timeout=6000)
        assert fixture.sent[-1]["conversation_options"]["depth"] == "deep"
        page.wait_for_function(
            "window.PadiemChatConversationState.getConversationId() !== null", timeout=6000)
        page.wait_for_timeout(500)
        assert page.evaluate("document.getElementById('conversationDepth').value") == "deep"
        expect(page.locator("#conversationChipDepth")).to_have_text("깊게")
