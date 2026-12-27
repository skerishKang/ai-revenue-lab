"""#9655 short input card: 2-4 fields return "label: value" lines as the next message.

Follows the confirmation (#9989) and choice (#10059) card path: the shared card
guide teaches the Input shape, strict renderer validation accepts only 2-4
single-line text/date/number fields with 40-character labels and placeholders,
and the mount sends the composed lines through the existing composer path once.
No model is called.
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
CONVERSATION_ID = "chat_" + "d" * 32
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
    inputs: Array.from(host.querySelectorAll("input")).map((node) => ({
      type: node.type,
      label: node.getAttribute("data-a2ui-input-label"),
      placeholder: node.placeholder,
      required: node.getAttribute("data-a2ui-input-required"),
      disabled: node.disabled,
    })),
    buttons: Array.from(host.querySelectorAll("button")).map((node) => ({
      text: node.textContent,
      type: node.type,
      disabled: node.disabled,
    })),
    b: host.querySelectorAll("b").length,
    img: host.querySelectorAll("img").length,
    script: host.querySelectorAll("script").length,
  };
}"""

DEFAULT_FIELDS = (
    {"label": "이름", "placeholder": "홍길동", "type": "text", "required": True},
    {"label": "날짜", "placeholder": "2026-12-18", "type": "date", "required": True},
    {"label": "장소", "placeholder": "서울", "type": "text", "required": True},
)


def input_surface(fields=None, prompt="이름·날짜·장소를 알려 주세요.", submit_label="보내기"):
    fields = list(DEFAULT_FIELDS if fields is None else fields)
    components = [
        {"id": "root", "component": "Card", "child": "box"},
        {"id": "box", "component": "Column",
         "children": ["prompt"] + [f"field_{i}" for i in range(len(fields))] + ["actions"]},
        {"id": "prompt", "component": "Text", "text": {"@path": "/input/prompt"}},
    ]
    for i, field in enumerate(fields):
        components.append({"id": f"field_{i}", "component": "Input", **field})
    components.extend([
        {"id": "actions", "component": "Row", "children": ["submit_button"], "justify": "end"},
        {"id": "submit_label", "component": "Text", "text": submit_label},
        {"id": "submit_button", "component": "Button", "child": "submit_label",
         "variant": "primary",
         "action": {"event": {"name": "input_submit", "userMessage": submit_label}}},
    ])
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "input_card",
            "catalogId": CATALOG,
            "components": components,
            "dataModel": {"input": {"prompt": prompt}},
        },
    }]


def fence(payload) -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    return f"몇 가지 알려 주세요.\n\n```a2ui\n{body}\n```\n\n답을 기다리고 있습니다."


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


def test_input_guide_is_in_the_shared_card_guide_and_keeps_existing_blocks():
    from padiem_ai_core.dispatch_preinstruction import (
        CHOICE_CARD_GUIDE,
        CONFIRM_CARD_GUIDE,
        INPUT_CARD_GUIDE,
        MAIL_CARD_GUIDE,
    )

    assert MAIL_CARD_GUIDE.endswith(CONFIRM_CARD_GUIDE)
    assert len(MAIL_CARD_GUIDE.split("```a2ui\n")[1:]) == 4
    assert CHOICE_CARD_GUIDE in MAIL_CARD_GUIDE
    assert INPUT_CARD_GUIDE in MAIL_CARD_GUIDE
    assert "```a2ui" not in INPUT_CARD_GUIDE
    for phrase in (
        "입력 카드 안내",
        "2개 이상 4개 이하",
        "한 줄에 40자 이하",
        "HTML 태그를 넣지 마세요",
        "민감한 정보는 넣지 마세요",
        "민감한 값을 묻는 칸은 만들지 말고",
        "칸 이름: 값",
        "다음 사용자 메시지",
        "삭제·발송·결제",
        "Card/Column/Text/Row/Button",
        "input_submit",
    ):
        assert phrase in INPUT_CARD_GUIDE, phrase


@requires_browser
def test_three_fields_render_with_three_types_and_submit(browser, base):
    page = _blank(browser, base)
    result = _draw(page, input_surface(), strict=True)
    assert result["ok"] is True and result["errors"] == []
    assert [item["label"] for item in result["inputs"]] == ["이름", "날짜", "장소"]
    assert [item["type"] for item in result["inputs"]] == ["text", "date", "text"]
    assert [item["placeholder"] for item in result["inputs"]] == ["홍길동", "2026-12-18", "서울"]
    assert [item["required"] for item in result["inputs"]] == ["true", "true", "true"]
    assert all(item["disabled"] is False for item in result["inputs"])
    assert [item["text"] for item in result["buttons"]] == ["보내기"]
    assert "이름·날짜·장소를 알려 주세요." in result["text"]
    page.locator("#host button").click()
    page.wait_for_function("window.__actions.length === 1")
    action = page.evaluate("window.__actions[0]")["action"]
    assert action["name"] == "input_submit"
    assert action["sourceComponentId"] == "submit_button"
    assert action["userMessage"] == "보내기"
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("count", [1, 5])
def test_one_or_five_fields_are_not_drawn(browser, base, count):
    page = _blank(browser, base)
    fields = [
        {"label": f"칸 {i}", "placeholder": f"값 {i}", "type": "text", "required": True}
        for i in range(count)
    ]
    result = _draw(page, input_surface(fields), strict=True)
    assert result["ok"] is False
    assert "INVALID_INPUT_COUNT" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("field_type", ["email", "password", "textarea"])
def test_unknown_field_type_is_not_drawn(browser, base, field_type):
    page = _blank(browser, base)
    fields = [dict(DEFAULT_FIELDS[0]), dict(DEFAULT_FIELDS[1]), {**DEFAULT_FIELDS[2], "type": field_type}]
    result = _draw(page, input_surface(fields), strict=True)
    assert result["ok"] is False
    assert "INVALID_INPUT_TYPE" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("label,placeholder", [
    ("비밀번호", "입력"),
    ("카드번호", "1234"),
    ("주민번호", "입력"),
    ("Password", "input"),
    ("Card number", "1234"),
])
def test_sensitive_fields_are_not_drawn(browser, base, label, placeholder):
    page = _blank(browser, base)
    fields = [dict(DEFAULT_FIELDS[0]), {**DEFAULT_FIELDS[1], "label": label, "placeholder": placeholder}]
    result = _draw(page, input_surface(fields), strict=True)
    assert result["ok"] is False
    assert "SENSITIVE_INPUT" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("kind,length,ok", [
    ("label", 40, True), ("label", 41, False),
    ("placeholder", 40, True), ("placeholder", 41, False),
])
def test_label_and_placeholder_limit_is_one_line_40_chars(browser, base, kind, length, ok):
    page = _blank(browser, base)
    field = {**DEFAULT_FIELDS[1], kind: "가" * length}
    result = _draw(page, input_surface([DEFAULT_FIELDS[0], field]), strict=True)
    assert result["ok"] is ok
    if not ok:
        expected = "INVALID_INPUT_LABEL" if kind == "label" else "INVALID_INPUT_PLACEHOLDER"
        assert expected in result["errors"]
        assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_label_with_newline_is_not_drawn(browser, base):
    page = _blank(browser, base)
    field = {**DEFAULT_FIELDS[1], "label": "이름\n날짜"}
    result = _draw(page, input_surface([DEFAULT_FIELDS[0], field]), strict=True)
    assert result["ok"] is False
    assert "INVALID_INPUT_LABEL" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_input_html_is_text_only(browser, base):
    page = _blank(browser, base)
    hostile_label = "<b>이름</b><img src=x>"
    hostile_placeholder = "<i>홍길동</i>"
    field = {**DEFAULT_FIELDS[0], "label": hostile_label, "placeholder": hostile_placeholder}
    result = _draw(page, input_surface([field, DEFAULT_FIELDS[1]]), strict=True)
    assert result["ok"] is True and result["errors"] == []
    assert result["b"] == 0 and result["img"] == 0 and result["script"] == 0
    assert hostile_label in result["text"]
    assert result["inputs"][0]["label"] == hostile_label
    assert result["inputs"][0]["placeholder"] == hostile_placeholder
    assert page.locator("#host b, #host img, #host script").count() == 0
    assert page.errors == []


# ---- real Chat screen: submit sends lines once, locks, keeps values -----------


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


def _ask(page, text="이름과 날짜를 알려 주세요."):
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
def test_submit_sends_label_value_lines_locks_card_and_blocks_resend(browser, base):
    page, sent = _app(browser, base, answers=[fence(input_surface()), "알겠습니다."])
    _ask(page)
    card = page.locator(".assistant-content .rich-response .a2ui-surface")
    inputs = card.locator("input")
    assert inputs.count() == 3
    assert card.locator("[data-a2ui-input-notice]").inner_text() == "민감한 정보는 넣지 마세요"
    inputs.nth(0).fill("홍길동")
    inputs.nth(1).fill("2026-12-18")
    inputs.nth(2).fill("서울")
    card.locator("button").click()
    assert all(inputs.nth(i).is_disabled() for i in range(3))
    assert card.locator("button").is_disabled()
    assert card.locator("button").get_attribute("aria-disabled") == "true"
    assert inputs.nth(0).get_attribute("aria-disabled") == "true"
    # A second programmatic press after the first must not send again.
    page.evaluate("""() => {
      const nodes = document.querySelectorAll(".assistant-content .rich-response .a2ui-surface button");
      nodes[0].dispatchEvent(new MouseEvent("click", { bubbles: true }));
    }""")
    _wait_answer_text(page, "알겠습니다.")
    page.wait_for_timeout(200)
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {
        "role": "user", "content": "이름: 홍길동\n날짜: 2026-12-18\n장소: 서울",
    }
    assert sent[1].get("a2ui_cards") is True
    assert "보냄" in card.locator("[data-a2ui-sent]").inner_text()
    assert "이름: 홍길동" in card.locator("[data-a2ui-sent]").inner_text()
    assert page.errors == []


@requires_browser
def test_missing_required_field_shows_hint_and_does_not_send(browser, base):
    fields = [
        dict(DEFAULT_FIELDS[0]),
        dict(DEFAULT_FIELDS[1]),
        {**DEFAULT_FIELDS[2], "required": False},
    ]
    page, sent = _app(browser, base, answers=[fence(input_surface(fields)), "알겠습니다."])
    _ask(page)
    card = page.locator(".assistant-content .rich-response .a2ui-surface")
    inputs = card.locator("input")
    inputs.nth(0).fill("홍길동")
    card.locator("button").click()
    page.wait_for_timeout(300)
    assert len(sent) == 1
    second = card.locator("[data-a2ui-field]").nth(1)
    assert second.locator("[data-a2ui-input-error]").inner_text() == "이 칸을 채워 주세요"
    assert second.locator("input").get_attribute("aria-invalid") == "true"
    assert inputs.nth(1).is_disabled() is False
    assert card.locator("button").is_disabled() is False
    inputs.nth(1).fill("2026-12-18")
    card.locator("button").click()
    _wait_answer_text(page, "알겠습니다.")
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {"role": "user", "content": "이름: 홍길동\n날짜: 2026-12-18"}
    assert page.errors == []


@requires_browser
def test_html_label_and_value_stay_literal_text_in_message(browser, base):
    hostile_label = "<b>이름</b>"
    hostile_value = "<img src=x>"
    field = {**DEFAULT_FIELDS[0], "label": hostile_label, "placeholder": "이름"}
    page, sent = _app(browser, base, answers=[fence(input_surface([field, DEFAULT_FIELDS[1]])), "알겠습니다."])
    _ask(page)
    card = page.locator(".assistant-content .rich-response .a2ui-surface")
    assert card.locator("b, img, script").count() == 0
    card.locator("input").nth(0).fill(hostile_value)
    card.locator("input").nth(1).fill("2026-12-18")
    card.locator("button").click()
    _wait_answer_text(page, "알겠습니다.")
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {
        "role": "user", "content": f"{hostile_label}: {hostile_value}\n날짜: 2026-12-18",
    }
    assert card.locator("b, img, script").count() == 0
    assert page.errors == []


@requires_browser
def test_reopened_conversation_shows_sent_values_and_locks_card(browser, base):
    question = "이름과 날짜를 알려 주세요."
    answer = fence(input_surface())
    detail = {
        "id": CONVERSATION_ID, "title": question, "project_id": None,
        "messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
            {"role": "user", "content": "이름: 홍길동\n날짜: 2026-12-18\n장소: 서울"},
            {"role": "assistant", "content": "알겠습니다."},
        ],
    }
    page, sent = _app(
        browser, base,
        answers=["알겠습니다."],
        conversations={CONVERSATION_ID: detail},
        query=f"?notify=conversation&conversation_id={CONVERSATION_ID}",
    )
    page.wait_for_selector(".a2ui-surface", state="attached")
    inputs = page.locator(".a2ui-surface input")
    assert inputs.count() == 3
    assert all(inputs.nth(i).is_disabled() for i in range(3))
    assert [inputs.nth(i).input_value() for i in range(3)] == ["홍길동", "2026-12-18", "서울"]
    assert page.locator(".a2ui-surface button").is_disabled()
    sent_text = page.locator("[data-a2ui-sent]").inner_text()
    assert "보냄" in sent_text and "이름: 홍길동" in sent_text and "장소: 서울" in sent_text
    assert sent == []
    assert page.errors == []


@requires_browser
def test_english_locale_uses_english_notice_hint_and_sent_copy(browser, base):
    page, sent = _app(browser, base, answers=[fence(input_surface()), "Done."])
    page.evaluate("document.documentElement.lang = 'en'")
    _ask(page)
    card = page.locator(".assistant-content .rich-response .a2ui-surface")
    assert card.locator("[data-a2ui-input-notice]").inner_text() == "Do not enter sensitive information"
    card.locator("button").click()
    page.wait_for_timeout(200)
    assert card.locator("[data-a2ui-input-error]").first.inner_text() == "Please fill in this field"
    inputs = card.locator("input")
    inputs.nth(0).fill("Hong")
    inputs.nth(1).fill("2026-12-18")
    inputs.nth(2).fill("Seoul")
    card.locator("button").click()
    _wait_answer_text(page, "Done.")
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {"role": "user", "content": "이름: Hong\n날짜: 2026-12-18\n장소: Seoul"}
    assert card.locator("[data-a2ui-sent]").inner_text().startswith("Sent")
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("case", ["one_field", "five_fields", "unknown_type"])
def test_invalid_input_card_keeps_the_plain_code_block(browser, base, case):
    if case == "one_field":
        messages = input_surface([DEFAULT_FIELDS[0]])
    elif case == "five_fields":
        messages = input_surface([
            {"label": f"칸 {i}", "placeholder": f"값 {i}", "type": "text", "required": True}
            for i in range(5)
        ])
    else:
        messages = input_surface([DEFAULT_FIELDS[0], {**DEFAULT_FIELDS[1], "type": "email"}])
    page, sent = _app(browser, base, answers=[fence(messages), "확인했습니다."])
    page.locator("#messageInput").fill("이름과 날짜를 알려 주세요.")
    page.locator("#sendButton").click()
    page.wait_for_selector('.assistant-message[data-rich-response="true"]')
    assert page.locator(".a2ui-surface").count() == 0
    assert page.locator(".a2ui-host").count() == 0
    assert page.locator('.assistant-content .rich-code-block code[data-language="a2ui"]').count() == 0
    assert page.locator(".a2ui-fallback").count() == 1
    page.wait_for_timeout(300)
    assert len(sent) == 1
    assert page.errors == []


@requires_browser
def test_with_a2ui_off_input_card_is_not_drawn_and_nothing_is_sent(browser, base):
    page, sent = _app(
        browser, base,
        answers=[fence(input_surface()), "알겠습니다."],
        query="?a2ui=off",
    )
    page.locator("#messageInput").fill("이름과 날짜를 알려 주세요.")
    page.locator("#sendButton").click()
    page.wait_for_selector('.assistant-message[data-rich-response="true"]')
    assert page.locator(".a2ui-surface").count() == 0
    assert page.locator(".a2ui-host").count() == 0
    assert page.locator('.assistant-content .rich-code-block code[data-language="a2ui"]').count() == 0
    assert page.locator(".a2ui-fallback").count() == 1
    page.wait_for_timeout(300)
    assert len(sent) == 1
    assert "a2ui_cards" not in sent[0]
    assert page.errors == []
