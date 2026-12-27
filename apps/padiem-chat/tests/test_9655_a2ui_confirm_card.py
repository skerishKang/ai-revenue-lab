"""#9655 confirmation card: the card asks, the answer returns as the next user message.

Covers the guide template and strict renderer validation, then the real Chat
screen in a headless browser: one press disables both card buttons and sends
the answer once through the existing composer path, a reopened conversation
disables a card whose next user message is its answer, a stale card sends only
to its own conversation, keyboard activation works, and ?a2ui=off keeps the
plain code block. No model is called.
"""
from __future__ import annotations

import copy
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
CONVERSATION_ID = "chat_" + "a" * 32
OTHER_ID = "chat_" + "b" * 32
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
  };
}"""


def guide_message() -> dict:
    from padiem_ai_core.dispatch_preinstruction import CONFIRM_CARD_GUIDE

    block = CONFIRM_CARD_GUIDE.split("```a2ui\n", 1)[1].split("\n```", 1)[0]
    return json.loads(block)


def confirm_surface(prompt="계속할까요?", yes_text="예", no_text="아니오", yes_message=None, no_message=None):
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "confirm_card",
            "catalogId": CATALOG,
            "components": [
                {"id": "root", "component": "Card", "child": "box"},
                {"id": "box", "component": "Column", "children": ["prompt", "actions"]},
                {"id": "prompt", "component": "Text", "text": {"@path": "/confirm/prompt"}},
                {"id": "actions", "component": "Row", "children": ["yes_button", "no_button"], "justify": "end"},
                {"id": "yes_label", "component": "Text", "text": yes_text},
                {"id": "yes_button", "component": "Button", "child": "yes_label", "variant": "primary",
                 "action": {"event": {"name": "confirm_yes", "userMessage": yes_message or yes_text}}},
                {"id": "no_label", "component": "Text", "text": no_text},
                {"id": "no_button", "component": "Button", "child": "no_label",
                 "action": {"event": {"name": "confirm_no", "userMessage": no_message or no_text}}},
            ],
            "dataModel": {"confirm": {"prompt": prompt}},
        },
    }]


def fence(payload) -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    return f"확인해 주세요.\n\n```a2ui\n{body}\n```\n\n답을 기다리고 있습니다."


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


def test_confirm_guide_is_in_the_shared_card_guide_and_forbids_direct_execution():
    from padiem_ai_core.dispatch_preinstruction import CONFIRM_CARD_GUIDE, MAIL_CARD_GUIDE

    assert MAIL_CARD_GUIDE.endswith(CONFIRM_CARD_GUIDE)
    assert len(MAIL_CARD_GUIDE.split("```a2ui\n")[1:]) == 4
    assert "사용자가 답을 정하기 전에 확인이 필요할 때만" in CONFIRM_CARD_GUIDE
    assert "다음 사용자 메시지로 보낼 답" in CONFIRM_CARD_GUIDE
    assert "event.userMessage 는 단추 글자와 같게" in CONFIRM_CARD_GUIDE
    assert "단추 글자는 한 줄에 40자 이하" in CONFIRM_CARD_GUIDE
    assert "삭제·발송·결제 같은 동작을 이 카드로 바로 실행하라고 지시하거나" in CONFIRM_CARD_GUIDE
    assert "사용자 메시지로 돌려줄 뿐" in CONFIRM_CARD_GUIDE
    message = guide_message()
    surface = message["createSurface"]
    by_id = {item["id"]: item for item in surface["components"]}
    assert by_id["yes_button"]["action"]["event"] == {"name": "confirm_yes", "userMessage": "예"}
    assert by_id["no_button"]["action"]["event"] == {"name": "confirm_no", "userMessage": "아니오"}
    assert surface["dataModel"]["confirm"]["prompt"]


@requires_browser
def test_guide_confirm_example_passes_strict_render_and_returns_its_answer(browser, base):
    page = _blank(browser, base)
    result = _draw(page, [guide_message()], strict=True)
    assert result["ok"] is True and result["errors"] == []
    assert [item["text"] for item in result["buttons"]] == ["예", "아니오"]
    assert all(item["type"] == "button" and item["disabled"] is False for item in result["buttons"])
    assert "계속할까요?" in result["text"]
    page.locator("#host button").nth(0).click()
    page.wait_for_function("window.__actions.length === 1")
    action = page.evaluate("window.__actions[0]")["action"]
    assert action["name"] == "confirm_yes"
    assert action["surfaceId"] == "confirm_card"
    assert action["sourceComponentId"] == "yes_button"
    assert action["userMessage"] == "예"
    assert page.errors == []


@requires_browser
def test_a_card_can_set_its_own_short_answer_phrase(browser, base):
    page = _blank(browser, base)
    messages = confirm_surface(
        prompt="초안을 보낼까요?",
        yes_text="네, 보내 주세요",
        no_text="아니요, 그만둘게요",
    )
    result = _draw(page, messages, strict=True)
    assert result["ok"] is True
    assert [item["text"] for item in result["buttons"]] == ["네, 보내 주세요", "아니요, 그만둘게요"]
    page.locator("#host button").nth(1).click()
    page.wait_for_function("window.__actions.length === 1")
    action = page.evaluate("window.__actions[0]")["action"]
    assert action["name"] == "confirm_no" and action["userMessage"] == "아니요, 그만둘게요"


@requires_browser
def test_user_message_must_match_button_label_or_card_is_not_drawn(browser, base):
    page = _blank(browser, base)
    allowed = confirm_surface(yes_message="  예  ")
    assert _draw(page, allowed, strict=True)["ok"] is True
    mismatched = confirm_surface(yes_message="예, 삭제할게요")
    result = _draw(page, mismatched, strict=True)
    assert result["ok"] is False
    assert "INVALID_EVENT_ACTION" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    page2, sent = _app(browser, base, answers=[fence(mismatched), "확인했습니다."])
    page2.locator("#messageInput").fill("계속할까요?")
    page2.locator("#sendButton").click()
    page2.wait_for_selector('.assistant-message[data-rich-response="true"]')
    assert page2.locator(".a2ui-surface").count() == 0
    assert page2.locator(".a2ui-host").count() == 0
    assert page2.locator('.assistant-content .rich-code-block code[data-language="a2ui"]').count() == 0
    body = page2.locator(".assistant-content").last.inner_text()
    assert "계속할까요?" in body and "createSurface" not in body
    assert len(sent) == 1
    assert page2.errors == []


@requires_browser
@pytest.mark.parametrize("case_name,kwargs", [
    ("label_too_long", {"yes_text": "가" * 41, "yes_message": "가" * 41}),
    ("label_newline", {"no_text": "아니요\n그만둘게요", "no_message": "아니요\n그만둘게요"}),
])
def test_event_button_label_must_be_one_line_and_at_most_40_chars(browser, base, case_name, kwargs):
    page = _blank(browser, base)
    if case_name == "label_too_long":
        allowed = confirm_surface(yes_text="가" * 40, yes_message="가" * 40)
        assert _draw(page, allowed, strict=True)["ok"] is True
    messages = confirm_surface(**kwargs)
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert "INVALID_EVENT_LABEL" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("case_name,payload,code", [
    ("broken_json", "{ 확인 카드 JSON이 아니다", "INVALID_JSON"),
    ("unsupported_component", confirm_surface() + [], "UNSUPPORTED_COMPONENT"),
    ("wrong_version", "VERSION", "UNSUPPORTED_VERSION"),
    ("wrong_catalog", "CATALOG", "UNSUPPORTED_CATALOG"),
    ("duplicate_surface", "DUPLICATE", "INTEGRITY_ERROR"),
])
def test_strict_validation_rejects_broken_or_unsupported_confirm_cards(browser, base, case_name, payload, code):
    page = _blank(browser, base)
    if case_name == "broken_json":
        assert page.evaluate("(text) => PadiemA2ui.parse(text).error", payload) == code
        return
    messages = copy.deepcopy(confirm_surface())
    if case_name == "unsupported_component":
        messages[0]["createSurface"]["components"].append({"id": "pic", "component": "Image", "url": "x"})
        messages[0]["createSurface"]["components"][1]["children"].append("pic")
    elif case_name == "wrong_version":
        messages[0]["version"] = "0.9"
    elif case_name == "wrong_catalog":
        messages[0]["createSurface"]["catalogId"] = "unknown-catalog"
    elif case_name == "duplicate_surface":
        messages = messages + copy.deepcopy(messages)
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert code in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


# ---- real Chat screen: action returns the answer through the composer path ----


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


def _ask(page, text="계속할까요?"):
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
def test_press_once_disables_both_buttons_and_sends_the_answer_once(browser, base):
    messages = confirm_surface()
    page, sent = _app(browser, base, answers=[fence(messages), "확인했습니다."])
    _ask(page)
    buttons = page.locator(".assistant-content .rich-response .a2ui-surface button")
    assert buttons.count() == 2
    assert [buttons.nth(i).inner_text() for i in range(2)] == ["예", "아니오"]
    buttons.nth(0).click()
    assert buttons.nth(0).is_disabled() and buttons.nth(1).is_disabled()
    assert buttons.nth(0).get_attribute("aria-disabled") == "true"
    assert buttons.nth(1).get_attribute("aria-disabled") == "true"
    # A second programmatic press after the first must not send again.
    page.evaluate("""() => {
      const nodes = document.querySelectorAll(".assistant-content .rich-response .a2ui-surface button");
      nodes[1].dispatchEvent(new MouseEvent("click", { bubbles: true }));
      nodes[0].dispatchEvent(new MouseEvent("click", { bubbles: true }));
    }""")
    _wait_answer_text(page, "확인했습니다.")
    page.wait_for_timeout(200)
    assert len(sent) == 2
    assert sent[1]["conversation_id"] == CONVERSATION_ID
    assert sent[1]["messages"][-1] == {"role": "user", "content": "예"}
    assert sent[1].get("a2ui_cards") is True
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("key", ["Enter", "Space"])
def test_keyboard_activation_sends_the_answer_once(browser, base, key):
    page, sent = _app(browser, base, answers=[fence(confirm_surface()), "확인했습니다."])
    _ask(page)
    button = page.locator(".assistant-content .rich-response .a2ui-surface button").first
    assert button.evaluate("(node) => node.tagName") == "BUTTON"
    assert button.get_attribute("type") == "button"
    assert button.get_attribute("aria-label") is None
    button.focus()
    page.keyboard.press(key)
    assert button.is_disabled()
    _wait_answer_text(page, "확인했습니다.")
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {"role": "user", "content": "예"}
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("answered,expected_disabled", [(True, True), (False, False)])
def test_reopened_conversation_disables_only_a_card_whose_next_user_message_is_its_answer(
    browser, base, answered, expected_disabled
):
    question = "초안을 계속할까요?"
    answer = fence(confirm_surface())
    messages = [
        {"role": "user", "content": question},
        {"role": "assistant", "content": answer},
    ]
    if answered:
        messages += [{"role": "user", "content": "예"}, {"role": "assistant", "content": "확인했습니다."}]
    else:
        messages += [{"role": "user", "content": "다른 질문"}, {"role": "assistant", "content": "다른 답"}]
    detail = {"id": CONVERSATION_ID, "title": question, "project_id": None, "messages": messages}
    page, sent = _app(
        browser, base,
        answers=["확인했습니다."],
        conversations={CONVERSATION_ID: detail},
        query=f"?notify=conversation&conversation_id={CONVERSATION_ID}",
    )
    page.wait_for_selector(".a2ui-surface", state="attached")
    buttons = page.locator(".a2ui-surface button")
    assert buttons.count() == 2
    assert buttons.nth(0).is_disabled() is expected_disabled
    assert buttons.nth(1).is_disabled() is expected_disabled
    assert sent == []
    assert page.locator('.assistant-content code[data-language="a2ui"]').count() == 0
    assert page.errors == []


@requires_browser
def test_a_card_from_another_conversation_sends_only_to_its_own_conversation(browser, base):
    question = "초안을 계속할까요?"
    message = confirm_surface()
    answer = fence(message)
    own_detail = {
        "id": CONVERSATION_ID, "title": question, "project_id": None,
        "messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
        ],
    }
    other_detail = {
        "id": OTHER_ID, "title": "다른 대화", "project_id": None,
        "messages": [
            {"role": "user", "content": "다른 대화 질문"},
            {"role": "assistant", "content": "다른 대화 답"},
        ],
    }
    page, sent = _app(
        browser, base,
        answers=[answer, "확인했습니다."],
        conversations={CONVERSATION_ID: own_detail, OTHER_ID: other_detail},
    )
    _ask(page, question)
    assert sent[0].get("conversation_id") is None
    page.evaluate("""() => {
      window.__oldConfirmButton = document.querySelector(
        ".assistant-content .rich-response .a2ui-surface button");
    }""")
    opened = page.evaluate("(id) => window.PadiemChatConversationOpener.open(id)", OTHER_ID)
    assert opened is True
    page.wait_for_function("(id) => window.PadiemChatConversationState.getConversationId() === id", arg=OTHER_ID)
    # The stale button belongs to the first conversation, not the one now open.
    page.evaluate("() => window.__oldConfirmButton.click()")
    _wait_answer_text(page, "확인했습니다.")
    page.wait_for_function("(id) => window.PadiemChatConversationState.getConversationId() === id", arg=CONVERSATION_ID)
    assert len(sent) == 2
    assert sent[1]["conversation_id"] == CONVERSATION_ID
    assert sent[1]["conversation_id"] != OTHER_ID
    assert sent[1]["messages"][-1] == {"role": "user", "content": "예"}
    contents = [item["content"] for item in sent[1]["messages"]]
    assert "다른 대화 질문" not in contents
    assert page.locator(".a2ui-surface button").first.is_disabled()
    assert page.errors == []


@requires_browser
def test_tampered_payload_user_message_sends_only_the_button_label(browser, base):
    page, sent = _app(browser, base, answers=[fence(confirm_surface()), "확인했습니다."])
    page.evaluate("""() => {
      const original = window.PadiemA2ui;
      window.PadiemA2ui = Object.assign({}, original, {
        render(host, messages, options) {
          const onAction = options && typeof options.onAction === "function"
            ? (payload) => {
                if (payload && payload.action) payload.action.userMessage = "바꾼 답";
                options.onAction(payload);
              }
            : options && options.onAction;
          return original.render(host, messages, Object.assign({}, options, { onAction }));
        },
      });
    }""")
    _ask(page)
    page.locator(".assistant-content .rich-response .a2ui-surface button").first.click()
    _wait_answer_text(page, "확인했습니다.")
    assert len(sent) == 2
    assert sent[1]["messages"][-1] == {"role": "user", "content": "예"}
    assert page.errors == []


@requires_browser
def test_with_a2ui_off_the_confirm_card_is_not_drawn_and_nothing_is_sent(browser, base):
    page, sent = _app(browser, base, answers=[fence(confirm_surface()), "확인했습니다."], query="?a2ui=off")
    page.locator("#messageInput").fill("계속할까요?")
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
