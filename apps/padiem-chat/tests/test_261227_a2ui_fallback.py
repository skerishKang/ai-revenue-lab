"""A card that strict validation refuses never leaves its a2ui JSON on screen."""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

requires_browser = pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
SITE = Path(__file__).resolve().parents[1] / "static"
CATALOG = "padiem-chat-v1"
CONVERSATION_ID = "chat_" + "c" * 32
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "시험 사용자", "email": "tester@example.com"},
    "history_ready": True, "project_files_ready": True,
    "shared_login_enabled": True, "shared_session_present": True,
}
NAMES = ["DESK-01 · 사무실", "LAPTOP-02 · 집", "OLD-03"]
PROMPT = "작업할 PC를 선택해 주세요."


def card(options=None, *, prompt=PROMPT, messages=None, extra_component=None, extra_key=None):
    options = list(options or NAMES)
    messages = list(messages or options)
    components = [
        {"id": "root", "component": "Card", "child": "box"},
        {"id": "box", "component": "Column", "children": ["prompt_text", "actions"]},
        {"id": "prompt_text", "component": "Text", "text": prompt},
        {"id": "actions", "component": "Row", "children": [f"pc_{i}" for i in range(len(options))]},
    ]
    for i, (label, message) in enumerate(zip(options, messages)):
        components.extend([
            {"id": f"name_{i}", "component": "Text", "text": label},
            {"id": f"pc_{i}", "component": "Button", "child": f"name_{i}",
             "action": {"event": {"name": f"choose_pc_{i}", "userMessage": message}}},
        ])
    if extra_component:
        components.append(extra_component)
        components[1]["children"].append(extra_component["id"])
    message = {"version": "1.0", "createSurface": {
        "surfaceId": "pc_choice_card", "catalogId": CATALOG,
        "components": components, "dataModel": {},
    }}
    if extra_key:
        message.update(extra_key)
    return [message]


def fence(payload):
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return f"```a2ui\n{body}\n```"


def _stream(answer):
    frames = [
        ("meta", {"stream": True}),
        ("delta", {"delta": answer}),
        ("done", {"done": True, "conversation_id": CONVERSATION_ID, "turn_status": "complete"}),
    ]
    return "".join(f"event: {e}\ndata: {json.dumps(d, ensure_ascii=False)}\n\n" for e, d in frames).encode()


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def base():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{web.server_address[1]}"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


@pytest.fixture(autouse=True)
def _close_contexts(browser):
    yield
    for context in list(browser.contexts):
        context.close()


def open_chat(browser, base, answer, *, conversations=None, query="", outputs_state=None):
    state = outputs_state if outputs_state is not None else {"saved": []}
    context = browser.new_context(viewport={"width": 1440, "height": 950}, accept_downloads=True)
    context.set_default_timeout(10000)

    def route(handler):
        path = urlsplit(handler.request.url).path
        if path.endswith("/api/chat/stream"):
            handler.fulfill(status=200, content_type="text/event-stream", body=_stream(answer))
        elif path.endswith("/api/auth/status"):
            handler.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
        elif path.startswith("/api/conversations/"):
            detail = (conversations or {}).get(path.rsplit("/", 1)[-1])
            if detail is not None:
                handler.fulfill(status=200, content_type="application/json",
                                body=json.dumps({"ok": True, "conversation": detail}, ensure_ascii=False))
            else:
                handler.fulfill(status=404, content_type="application/json", body="{}")
        elif path.endswith("/api/conversations"):
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "conversations": [], "has_more": False}))
        elif "/api/projects" in handler.request.url:
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "projects": [], "has_more": False}))
        elif path.endswith("/api/outputs") and handler.request.method == "POST":
            body = json.loads(handler.request.post_data or "{}")
            state["saved"].append(body)
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "output": {
                                "id": "out_" + "a" * 32, "title": body.get("title", ""),
                                "content": body.get("content", ""), "conversation_id": None, "project_id": None,
                            }}))
        elif path.endswith("/api/outputs") and handler.request.method == "GET":
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"outputs": [], "next_cursor": None}))
        elif "/api/" in handler.request.url:
            handler.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
        else:
            handler.continue_()

    context.route("**/*", route)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base}/{query}")
    page.wait_for_selector("#messageInput")
    page.wait_for_timeout(800)
    page.errors = errors
    return page, state


def send(page, text="PC 파일을 지워줘"):
    page.locator("#messageInput").fill(text)
    page.locator("#sendButton").click()
    page.wait_for_selector('.assistant-message[data-rich-response="true"]')
    page.wait_for_timeout(300)


@requires_browser
@pytest.mark.parametrize("variant", ["mismatch", "seven", "unsupported", "extra_key"])
def test_rejected_pc_card_shows_its_question_and_options_as_plain_text(browser, base, variant):
    if variant == "mismatch":
        messages = card(messages=[NAMES[0], "다른 답", NAMES[2]])
    elif variant == "seven":
        messages = card([f"PC-{i}" for i in range(1, 8)])
    elif variant == "unsupported":
        messages = card(extra_component={"id": "picked_list", "component": "Select", "options": NAMES})
    else:
        messages = card(extra_key={"metadata": {"note": "x"}})
    page, _ = open_chat(browser, base, fence(messages))
    send(page)
    body = page.locator(".assistant-content").last.inner_text()
    assert "createSurface" not in body and '"component"' not in body
    assert page.locator('.rich-code-block code[data-language="a2ui"]').count() == 0
    assert PROMPT in body
    for name in (NAMES if variant != "seven" else [f"PC-{i}" for i in range(1, 8)]):
        assert name in body
    assert page.errors == []


@requires_browser
def test_unreadable_card_shows_notice_only_when_answer_has_no_other_text(browser, base):
    page, _ = open_chat(browser, base, fence("{ broken json"))
    send(page)
    content = page.locator(".assistant-content").last.inner_text()
    assert "broken json" not in content and "createSurface" not in content
    assert "카드를 보여 주지 못했어요. 다시 부탁해 주세요." in content
    assert page.errors == []
    page2, _ = open_chat(browser, base, "현재 온라인 상태인 PC가 3대 있습니다.\n\n" + fence("{ broken json"))
    send(page2)
    content2 = page2.locator(".assistant-content").last.inner_text()
    assert "현재 온라인 상태인 PC가 3대 있습니다." in content2
    assert "선택 카드를 보여 주지 못했어요" not in content2
    assert "broken json" not in content2


@requires_browser
def test_json_code_block_and_unclosed_card_block_in_plain_ai_answer(browser, base):
    json_answer = '보여 드릴게요.\n\n```json\n{"version":"1.0"}\n```'
    page, _ = open_chat(browser, base, json_answer)
    send(page)
    code = page.locator('.assistant-content .rich-code-block code[data-language="json"]')
    assert code.count() == 1 and '"version":"1.0"' in code.inner_text()

    unclosed = "답입니다.\n\n```a2ui\n" + json.dumps(card(messages=[NAMES[0], "다른 답", NAMES[2]]), ensure_ascii=False)
    page2, _ = open_chat(browser, base, unclosed)
    send(page2)
    content = page2.locator(".assistant-content").last.inner_text()
    assert "답입니다." in content and PROMPT in content and "createSurface" not in content
    assert page2.locator('.rich-code-block code[data-language="a2ui"]').count() == 0


@requires_browser
def test_reopened_conversation_uses_the_same_fallback(browser, base):
    answer = fence(card(messages=[NAMES[0], "다른 답", NAMES[2]]))
    detail = {"id": CONVERSATION_ID, "title": "지난 질문", "project_id": None, "messages": [
        {"role": "user", "content": "지난 질문"},
        {"role": "assistant", "content": answer},
    ]}
    page, _ = open_chat(browser, base, "무시됨", conversations={CONVERSATION_ID: detail},
                        query=f"?notify=conversation&conversation_id={CONVERSATION_ID}")
    page.wait_for_selector(".a2ui-fallback")
    body = page.locator(".assistant-content").last.inner_text()
    assert PROMPT in body and NAMES[0] in body and "createSurface" not in body
    assert page.locator('.rich-code-block code[data-language="a2ui"]').count() == 0


@requires_browser
def test_exported_answer_uses_the_same_safe_fallback(browser, base):
    page, state = open_chat(browser, base, fence(card(messages=[NAMES[0], "다른 답", NAMES[2]])))
    send(page)
    page.wait_for_function(
        "() => { const b = document.querySelector('.answer-actions .answer-save'); return b && !b.hidden && !b.disabled; }")
    page.locator(".answer-actions .answer-more").click()
    page.locator(".answer-actions .answer-save").click()
    for _ in range(50):
        if state["saved"]:
            break
        page.wait_for_timeout(100)
    assert state["saved"], "save request never reached the fixture"
    saved = state["saved"][0]
    assert "createSurface" not in saved["content"] and "createSurface" not in saved["title"]
    assert PROMPT in saved["content"] and NAMES[0] in saved["content"]


NOTICE = "카드를 보여 주지 못했어요. 다시 부탁해 주세요."


@requires_browser
def test_broken_card_with_other_text_and_export_copy_keeps_both(browser, base):
    answer = "메일 초안입니다.\n\n" + fence("{ broken json")
    page, state = open_chat(browser, base, answer)
    send(page)
    content = page.locator(".assistant-content").last.inner_text()
    assert "메일 초안입니다." in content and NOTICE in content
    assert "broken json" not in content
    assert page.locator("[data-a2ui-fallback-notice]").count() == 1
    page.wait_for_function(
        "() => { const b = document.querySelector('.answer-actions .answer-copy'); return b && !b.hidden && !b.disabled; }")
    page.evaluate("window.PadiemAnswerCopy = { copyText: (text) => { window.__copied = text; return true; } }")
    page.locator(".answer-actions .answer-copy").click()
    page.wait_for_function("typeof window.__copied === 'string'")
    copied = page.evaluate("window.__copied")
    assert "메일 초안입니다." in copied and NOTICE in copied and "broken json" not in copied
    page.wait_for_function(
        "() => { const b = document.querySelector('.answer-actions .answer-save'); return b && !b.hidden && !b.disabled; }")
    page.locator(".answer-actions .answer-more").click()
    page.locator(".answer-actions .answer-save").click()
    for _ in range(50):
        if state["saved"]:
            break
        page.wait_for_timeout(100)
    assert state["saved"]
    saved = state["saved"][0]["content"]
    assert "메일 초안입니다." in saved and NOTICE in saved and "broken json" not in saved


@requires_browser
def test_multiline_body_inside_rejected_card_keeps_line_breaks(browser, base):
    messages = card(messages=[NAMES[0], "다른 답", NAMES[2]])
    body = {"id": "body", "component": "Text", "text": "첫째 줄\n둘째 줄"}
    messages[0]["createSurface"]["components"].append(body)
    messages[0]["createSurface"]["components"][1]["children"].append("body")
    page, _ = open_chat(browser, base, fence(messages))
    send(page)
    wrap = page.locator(".a2ui-fallback").last
    lines = wrap.inner_text().splitlines()
    assert "첫째 줄" in lines and "둘째 줄" in lines
    assert page.locator(".rich-code-block code[data-language='a2ui']").count() == 0


@requires_browser
def test_card_components_follow_root_screen_order_after_rejection(browser, base):
    messages = [{
        "version": "1.0", "createSurface": {
            "surfaceId": "order_card", "catalogId": CATALOG, "dataModel": {},
            "components": [
                {"id": "choice_b", "component": "Text", "text": "둘째 선택지"},
                {"id": "choice_a", "component": "Text", "text": "첫째 질문"},
                {"id": "root", "component": "Card", "child": "box"},
                {"id": "box", "component": "Column", "children": ["choice_a", "choice_b", "actions"]},
                {"id": "actions", "component": "Row", "children": ["b1", "b2"]},
                {"id": "lb1", "component": "Text", "text": "선택 B"},
                {"id": "lb2", "component": "Text", "text": "선택 A"},
                {"id": "b1", "component": "Button", "child": "lb1",
                 "action": {"event": {"name": "x", "userMessage": "다른 답"}}},
                {"id": "b2", "component": "Button", "child": "lb2",
                 "action": {"event": {"name": "y", "userMessage": "선택 A"}}},
            ],
        },
    }]
    page, _ = open_chat(browser, base, fence(messages))
    send(page)
    text = page.locator(".a2ui-fallback").inner_text()
    assert text.index("첫째 질문") < text.index("둘째 선택지") < text.index("선택 B") < text.index("선택 A")


@requires_browser
def test_cycle_card_finishes_and_shows_safe_text(browser, base):
    messages = [{
        "version": "1.0", "createSurface": {
            "surfaceId": "cycle_card", "catalogId": CATALOG, "dataModel": {},
            "components": [
                {"id": "root", "component": "Card", "child": "loop"},
                {"id": "loop", "component": "Column", "children": ["loop", "question"]},
                {"id": "question", "component": "Text", "text": "순환 카드 질문"},
            ],
        },
    }]
    page, _ = open_chat(browser, base, fence(messages))
    send(page)
    page.wait_for_selector(".a2ui-fallback")
    body = page.locator(".assistant-content").last.inner_text()
    assert "순환 카드 질문" in body and "createSurface" not in body
    assert page.errors == []


@requires_browser
def test_valid_card_and_plain_json_block_stay_as_before(browser, base):
    valid = card()
    page, _ = open_chat(browser, base, fence(valid) + "\n\n```json\n{\"a\":1}\n```")
    send(page)
    assert page.locator(".a2ui-surface button").count() == 3
    code = page.locator('.rich-code-block code[data-language="json"]')
    assert code.count() == 1 and '"a":1' in code.inner_text()
    assert page.locator(".a2ui-fallback, [data-a2ui-fallback-notice]").count() == 0
