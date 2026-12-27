"""#9655 choice card: two to six options return the chosen label as the next message.

Uses the same path as the confirmation card (#9989): the shared card guide
teaches the model the choice shape, strict renderer validation accepts only
2-6 event buttons with one-line labels up to 40 characters, and the mount
sends the clicked label through the existing composer path once. No model is
called.
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

HERE = Path(__file__).resolve().parent
SITE = HERE.parent / "static"
WAIT_MS = 10000
CATALOG = "padiem-chat-v1"
CONVERSATION_ID = "chat_" + "c" * 32
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "시험 사용자", "email": "tester@example.com"},
    "history_ready": True, "project_files_ready": True,
    "shared_login_enabled": True, "shared_session_present": True,
}
BLANK_PAGE = (
    '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
    '<link rel="stylesheet" href="./a2ui-surface.css"></head>'
    '<body><div id="host"></div><script src="./a2ui-renderer.js"></script></body></html>'
)
DRAW = """([messages, strict]) => {
  const host = document.getElementById("host");
  host.replaceChildren();
  window.__actions = [];
  const result = PadiemA2ui.render(host, messages, {
    strict,
    copyText: () => true,
    onAction: (payload) => window.__actions.push(payload),
  });
  return {
    ok: result.ok,
    errors: result.errors.map((item) => item.code),
    text: host.textContent,
    buttons: Array.from(host.querySelectorAll("button")).map((node) => ({
      text: node.textContent,
      type: node.type,
      disabled: node.disabled,
    })),
    b: host.querySelectorAll("b").length,
    script: host.querySelectorAll("script").length,
  };
}"""


def choice_surface(options=("A", "B", "C"), prompt="무엇으로 할까요?", messages=None):
    options = list(options)
    messages = list(messages) if messages is not None else list(options)
    children = ["prompt", "actions"]
    components = [
        {"id": "root", "component": "Card", "child": "box"},
        {"id": "box", "component": "Column", "children": children},
        {"id": "prompt", "component": "Text", "text": {"@path": "/choice/prompt"}},
        {"id": "actions", "component": "Row",
         "children": [f"option_{i}_button" for i in range(len(options))], "justify": "end"},
    ]
    for i, (text, message) in enumerate(zip(options, messages)):
        components.extend([
            {"id": f"option_{i}_label", "component": "Text", "text": text},
            {"id": f"option_{i}_button", "component": "Button",
             "child": f"option_{i}_label",
             "variant": "primary" if i == 0 else "default",
             "action": {"event": {"name": f"choice_{i}", "userMessage": message}}},
        ])
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "choice_card",
            "catalogId": CATALOG,
            "components": components,
            "dataModel": {"choice": {"prompt": prompt}},
        },
    }]


def fence(payload) -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    return f"골라 주세요.\n\n```a2ui\n{body}\n```\n\n답을 기다리고 있습니다."


def _stream(answer: str, conversation_id: str = CONVERSATION_ID) -> bytes:
    frames = [
        ("meta", {"stream": True}),
        ("delta", {"delta": answer}),
        ("done", {"done": True, "conversation_id": conversation_id,
                  "turn_status": "complete"}),
    ]
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    ).encode("utf-8")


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
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


@pytest.fixture(autouse=True)
def _close_contexts_after_each_test(browser):
    yield
    for context in list(browser.contexts):
        context.close()


def _blank(browser, base):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.set_default_timeout(WAIT_MS)
    context.route("**/a2ui-blank.html", lambda route: route.fulfill(
        status=200, content_type="text/html; charset=utf-8", body=BLANK_PAGE))
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base}/a2ui-blank.html")
    page.wait_for_function("window.PadiemA2ui !== undefined")
    page.errors = errors
    return page


def _draw(page, messages, strict=True):
    return page.evaluate(DRAW, [messages, strict])


# ---- guide + strict validation -------------------------------------------------


def test_choice_guide_is_in_the_shared_card_guide_with_2_to_6_rule():
    from padiem_ai_core.dispatch_preinstruction import (
        CHOICE_CARD_GUIDE,
        CONFIRM_CARD_GUIDE,
        MAIL_CARD_GUIDE,
    )

    assert MAIL_CARD_GUIDE.endswith(CONFIRM_CARD_GUIDE)
    assert len(MAIL_CARD_GUIDE.split("```a2ui\n")[1:]) == 4
    assert CHOICE_CARD_GUIDE in MAIL_CARD_GUIDE
    assert "선택지 카드 안내" in CHOICE_CARD_GUIDE
    assert "2개 이상 6개 이하" in CHOICE_CARD_GUIDE
    assert "한 줄에 40자 이하" in CHOICE_CARD_GUIDE
    assert "event.userMessage" in CHOICE_CARD_GUIDE
    assert "다음 사용자 메시지" in CHOICE_CARD_GUIDE
    assert "HTML 태그를 넣지 마세요" in CHOICE_CARD_GUIDE
    assert "삭제·발송·결제 같은 동작을 이 카드로 바로 실행하라고" in CHOICE_CARD_GUIDE
    assert "카드가 대신 실행한다고 말하지 마세요" in CHOICE_CARD_GUIDE
    assert "Card/Column/Text/Row/Button" in CHOICE_CARD_GUIDE


@requires_browser
def test_three_choices_render_and_click_returns_the_choice(browser, base):
    page = _blank(browser, base)
    messages = choice_surface(("초안 A", "초안 B", "초안 C"))
    result = _draw(page, messages, strict=True)
    assert result["ok"] is True and result["errors"] == []
    assert [item["text"] for item in result["buttons"]] == ["초안 A", "초안 B", "초안 C"]
    assert all(item["type"] == "button" and item["disabled"] is False for item in result["buttons"])
    page.locator("#host button").nth(1).click()
    page.wait_for_function("window.__actions.length === 1")
    action = page.evaluate("window.__actions[0]")["action"]
    assert action["name"] == "choice_1"
    assert action["sourceComponentId"] == "option_1_button"
    assert action["userMessage"] == "초안 B"
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("count", [1, 7])
def test_one_or_seven_choices_are_not_drawn(browser, base, count):
    page = _blank(browser, base)
    messages = choice_surface(tuple(f"선택 {i}" for i in range(count)))
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert "INVALID_CHOICE_COUNT" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("length,ok", [(40, True), (41, False)])
def test_choice_label_limit_is_one_line_40_chars(browser, base, length, ok):
    page = _blank(browser, base)
    messages = choice_surface(("짧은 선택", "가" * length, "다른 선택"))
    result = _draw(page, messages, strict=True)
    assert result["ok"] is ok
    if not ok:
        assert "INVALID_EVENT_LABEL" in result["errors"]
        assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_choice_with_newline_label_is_not_drawn(browser, base):
    page = _blank(browser, base)
    messages = choice_surface(("A", "B\nC", "D"))
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert "INVALID_EVENT_LABEL" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_choice_with_mismatched_user_message_is_not_drawn(browser, base):
    page = _blank(browser, base)
    messages = choice_surface(("A", "B", "C"), messages=["A", "다른 답", "C"])
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert "INVALID_EVENT_ACTION" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_choice_html_is_text_only(browser, base):
    page = _blank(browser, base)
    hostile = "<b>굵게</b><img src=x>"
    messages = choice_surface(("A", hostile, "C"))
    result = _draw(page, messages, strict=True)
    assert result["ok"] is True and result["errors"] == []
    assert result["b"] == 0 and result["script"] == 0
    assert hostile in result["text"]
    assert page.locator("#host b, #host img, #host script").count() == 0
    page.locator("#host button").nth(1).click()
    page.wait_for_function("window.__actions.length === 1")
    action = page.evaluate("window.__actions[0]")["action"]
    assert action["userMessage"] == hostile
    assert page.errors == []


# ---- real Chat screen: click sends once, locks, marks selected -----------------


def _app(browser, base, *, answers, conversations=None, query=""):
    context = browser.new_context(viewport={"width": 1440, "height": 950})
    context.set_default_timeout(WAIT_MS)
    sent: list[dict] = []
    details = conversations or {}

    def route(handler):
        url = handler.request.url
        path = urlsplit(url).path
        if path.endswith("/api/chat/stream"):
            sent.append(json.loads(handler.request.post_data or "{}"))
            index = len(sent) - 1
            answer = answers[min(index, len(answers) - 1)]
            handler.fulfill(status=200, content_type="text/event-stream", body=_stream(answer))
        elif path.endswith("/api/auth/status"):
            handler.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
        elif path.startswith("/api/conversations/"):
            conversation_id = path.rsplit("/", 1)[-1]
            detail = details.get(conversation_id)
            if detail is not None:
                handler.fulfill(status=200, content_type="application/json",
                                body=json.dumps({"ok": True, "conversation": detail}, ensure_ascii=False))
            else:
                handler.fulfill(status=404, content_type="application/json",
                                body=json.dumps({"error": {"code": "not_found"}}))
        elif path.endswith("/api/conversations"):
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "conversations": [], "has_more": False}))
        elif "/api/projects" in url:
            handler.fulfill(status=200, content_type="application/json",
                            body=json.dumps({"ok": True, "projects": [], "has_more": False}))
        elif "/api/" in url:
            handler.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
        else:
            handler.continue_()

    context.route("**/*", route)
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base}/{query}")
    page.wait_for_selector("#messageInput")
    page.wait_for_timeout(1200)
    page.errors = errors
    return page, sent


def _ask(page, text="무엇으로 할까요?"):
    page.locator("#messageInput").fill(text)
    page.locator("#sendButton").click()
    page.wait_for_selector('.assistant-message[data-rich-response="true"] .a2ui-surface')
    page.wait_for_function("() => !document.getElementById('messageInput').disabled")


def _wait_answer_text(page, text):
    page.wait_for_function(
        """(text) => {
          const items = document.querySelectorAll(".assistant-message .assistant-content");
          return items.length >= 2 && items[items.length - 1].textContent.includes(text);
        }""",
        arg=text,
    )


@requires_browser
def test_press_once_locks_all_choices_marks_selected_and_sends_once(browser, base):
    messages = choice_surface(("계획안", "보고서", "요약"))
    page, sent = _app(browser, base, answers=[fence(messages), "선택했습니다."])
    _ask(page)
    buttons = page.locator(".assistant-content .rich-response .a2ui-surface button")
    assert buttons.count() == 3
    assert [buttons.nth(i).inner_text() for i in range(3)] == ["계획안", "보고서", "요약"]
    buttons.nth(1).click()
    assert buttons.nth(0).is_disabled() and buttons.nth(1).is_disabled() and buttons.nth(2).is_disabled()
    assert buttons.nth(1).get_attribute("aria-pressed") == "true"
    assert buttons.nth(0).get_attribute("aria-pressed") is None
    assert "a2ui-button--primary" in buttons.nth(1).get_attribute("class")
    assert page.locator("[data-a2ui-selected]").inner_text() == "선택됨: 보고서"
    # A second programmatic press after the first must not send again.
    page.evaluate("""() => {
      const nodes = document.querySelectorAll(".assistant-content .rich-response .a2ui-surface button");
      nodes[2].dispatchEvent(new MouseEvent("click", { bubbles: true }));
      nodes[1].dispatchEvent(new MouseEvent("click", { bubbles: true }));
    }""")
    _wait_answer_text(page, "선택했습니다.")
    page.wait_for_timeout(200)
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {"role": "user", "content": "보고서"}
    assert sent[1].get("a2ui_cards") is True
    assert page.errors == []


@requires_browser
def test_choice_click_sends_literal_html_text_as_the_user_message(browser, base):
    hostile = "<b>굵게</b>"
    messages = choice_surface(("A", hostile, "C"))
    page, sent = _app(browser, base, answers=[fence(messages), "선택했습니다."])
    _ask(page)
    card = page.locator(".assistant-content .rich-response .a2ui-surface")
    assert card.locator("b").count() == 0
    assert card.locator("button").nth(1).inner_text() == hostile
    card.locator("button").nth(1).click()
    _wait_answer_text(page, "선택했습니다.")
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {"role": "user", "content": hostile}
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("count", [1, 7])
def test_out_of_range_choice_card_shows_plain_question_and_options(browser, base, count):
    messages = choice_surface(tuple(f"선택 {i}" for i in range(count)))
    page, sent = _app(browser, base, answers=[fence(messages), "확인했습니다."])
    page.locator("#messageInput").fill("무엇으로 할까요?")
    page.locator("#sendButton").click()
    page.wait_for_selector('.assistant-message[data-rich-response="true"]')
    assert page.locator(".a2ui-surface").count() == 0
    assert page.locator('.assistant-content .rich-code-block code[data-language="a2ui"]').count() == 0
    body = page.locator(".assistant-content").last.inner_text()
    assert "무엇으로 할까요?" in body and "선택 0" in body and "createSurface" not in body
    page.wait_for_timeout(300)
    assert len(sent) == 1
    assert page.errors == []


@requires_browser
def test_english_locale_marks_the_selected_choice_in_english(browser, base):
    messages = choice_surface(("Plan A", "Plan B"))
    page, sent = _app(browser, base, answers=[fence(messages), "Done."])
    _ask(page)
    page.evaluate("document.documentElement.lang = 'en'")
    page.locator(".assistant-content .rich-response .a2ui-surface button").nth(0).click()
    _wait_answer_text(page, "Done.")
    assert page.locator("[data-a2ui-selected]").inner_text() == "Selected: Plan A"
    assert page.locator(".a2ui-surface button").nth(0).get_attribute("aria-label") == "Selected: Plan A"
    assert sent[1]["messages"][-1] == {"role": "user", "content": "Plan A"}
    assert page.errors == []


@requires_browser
def test_reopened_choice_card_marks_its_answer_and_blocks_resend(browser, base):
    question = "무엇으로 할까요?"
    answer = fence(choice_surface(("A", "B", "C")))
    detail = {
        "id": CONVERSATION_ID, "title": question, "project_id": None,
        "messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
            {"role": "user", "content": "B"},
            {"role": "assistant", "content": "선택했습니다."},
        ],
    }
    page, sent = _app(
        browser, base,
        answers=["선택했습니다."],
        conversations={CONVERSATION_ID: detail},
        query=f"?notify=conversation&conversation_id={CONVERSATION_ID}",
    )
    page.wait_for_selector(".a2ui-surface", state="attached")
    buttons = page.locator(".a2ui-surface button")
    assert buttons.count() == 3
    assert all(buttons.nth(i).is_disabled() for i in range(3))
    assert buttons.nth(1).get_attribute("aria-pressed") == "true"
    assert page.locator("[data-a2ui-selected]").inner_text() == "선택됨: B"
    assert sent == []
    assert page.errors == []
