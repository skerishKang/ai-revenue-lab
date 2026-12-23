"""#10290 BOM·CRLF 글자 첨부가 원본 바이트 그대로 PC 저장까지 이어지는지."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from _support.pc_attachment_save import PcSave
from app.documents import build_document_context, parse_document_item

ORIGIN = "https://chat.test"
STATIC = Path(__file__).resolve().parents[1] / "static"
CID = "chat_" + "b" * 32
SAVE = "첨부를 바탕화면에 저장해줘"

CASES = [
    ("bom.csv", "text/csv", "\ufeff이름,값\r\n사과,1\r\n".encode("utf-8"), True),
    ("lf.txt", "text/plain", "첫 줄\n둘째 줄\n".encode("utf-8"), True),
    ("crlf.txt", "text/plain", "첫 줄\r\n둘째 줄\r\n".encode("utf-8"), True),
    ("cp949.txt", "text/plain", "한글".encode("cp949"), False),
]


class _Fixture:
    def __init__(self):
        self.posts = []

    def route(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if path == "/api/auth/status":
            return route.fulfill(json={
                "ok": True, "ready": True, "authenticated": True,
                "user": {"name": "시험 계정"}, "member_grade": "plus",
                "history_ready": True, "project_files_ready": False,
                "session_state": "signed_in", "model_requires_session": False,
            })
        if path == "/api/account/model-selection":
            return route.fulfill(json={
                "ok": True, "selection": {"tier": "plus"}, "restorable_tier": "plus",
            })
        if path == "/api/chat/conversation-options":
            tier = parse_qs(url.query).get("tier", ["plus"])[0]
            return route.fulfill(json={
                "tier": tier,
                "models": [{
                    "ref": None, "basis": "fixture-basis-a", "label": None,
                    "depth_default": "normal", "depth_choices": ["normal"],
                    "input_default": None, "input_max": None,
                }],
                "administrator": False, "show_models": False, "grade_label": "Plus",
                "selection": {
                    "tier": tier, "model": None, "basis": "fixture-basis-a",
                    "depth": None, "input_chars": None,
                },
            })
        if path == "/api/orchestration/status":
            return route.fulfill(json={"orchestration_ready": False, "authenticated": True})
        if path == "/api/chat" and route.request.method == "POST":
            self.posts.append(route.request.post_data_json)
            return route.fulfill(json={"answer": "확인", "conversation_id": CID})
        if path == "/health":
            return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
        if path.startswith("/api/"):
            return route.fulfill(json={
                "ok": True, "conversations": [], "list": [], "items": [],
                "providers": [], "credentials": [],
            })
        if urlsplit(route.request.url).netloc != "chat.test":
            return route.abort()
        local = STATIC / path.lstrip("/")
        if path == "/" or not local.is_file() or not local.resolve().is_relative_to(STATIC):
            local = STATIC / "index.html"
        return route.fulfill(path=local)


@pytest.mark.parametrize("filename,media_type,data,is_utf8", CASES)
def test_file_input_keeps_original_text_bytes_and_server_save_matches_sha(
        monkeypatch, filename, media_type, data, is_utf8):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    fixture = _Fixture()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.route("**/*", fixture.route)
            page.goto(ORIGIN + "/", wait_until="domcontentloaded")
            page.locator("#attachmentFileInput").set_input_files({
                "name": filename, "mimeType": media_type, "buffer": data,
            })
            page.locator(".attachment-chip").wait_for(state="visible", timeout=15000)
            page.locator("#messageInput").fill(SAVE)
            with page.expect_response(lambda response: urlsplit(response.url).path == "/api/chat"):
                page.locator("#sendButton").click()
            page.wait_for_timeout(100)
        finally:
            browser.close()
    assert fixture.posts, "no /api/chat request"
    item = fixture.posts[-1]["attachments"][0]
    assert item["name"] == filename and item["media_type"] == media_type
    if is_utf8:
        assert item["text"].encode("utf-8") == data
    else:
        assert "\ufffd" in item["text"]

    # 서버: 실제 요청 모양 그대로 문서를 읽고 PC 저장까지 이어 본다.
    attachment = parse_document_item(item)
    assert "\ufeff" not in attachment.text and "\r" not in attachment.text
    context = build_document_context(attachment)
    assert "\ufeff" not in context and "\r" not in context
    assert attachment.text in context
    pc = PcSave(monkeypatch, confirm_writes=False, inline=True)
    told = asyncio.run(pc.ask(SAVE, attachment))
    if is_utf8:
        assert told["turn_status"] == "complete"
        operation = pc.sent[0]["operation"]
        assert operation["expected_bytes"] == len(data)
        assert operation["expected_sha256"] == hashlib.sha256(data).hexdigest()
    else:
        assert pc.sent == []
        assert told["turn_status"] == "failed"
        assert "원본을 읽을 수 없어 저장하지 못했" in told["answer"]


def test_project_file_server_keeps_normalizing_bom_and_crlf():
    from app.project_file_routes import _parse_project_file_item

    raw = "\ufeff이름,값\r\n사과,1\r\n"
    name, media_type, text, _country, _kind = _parse_project_file_item({
        "name": "bom.csv", "media_type": "text/csv", "text": raw,
    })
    assert (name, media_type) == ("bom.csv", "text/csv")
    assert text == "이름,값\n사과,1\n"
    assert "\ufeff" not in text and "\r" not in text
