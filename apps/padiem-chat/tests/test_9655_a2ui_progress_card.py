"""#9655 progress card: a view-only card that shows 2-8 steps and their state.

Follows the same path as the confirm (#9989), choice (#10059) and input (#10069)
cards: the shared card guide teaches the Progress shape, strict renderer
validation accepts only 2-8 steps with a known state and a one-line 40-character
label, and a card that carries any button is refused. The card is view-only: it
never sends a message. No model is called.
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
CONVERSATION_ID = "chat_" + "e" * 32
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
DRAW = """([messages, strict, labels, outcome]) => {
  const host = document.getElementById("host");
  host.replaceChildren();
  window.__actions = [];
  const result = PadiemA2ui.render(host, messages, {
    strict,
    copyText: () => true,
    labels,
    progressOutcome: outcome,
    onAction: (payload) => window.__actions.push(payload),
  });
  return {
    ok: result.ok,
    errors: result.errors.map((item) => item.code),
    text: host.textContent,
    steps: Array.from(host.querySelectorAll("[data-a2ui-progress-step]")).map((node) => ({
      state: node.getAttribute("data-a2ui-progress-step"),
      mark: node.querySelector("[data-a2ui-progress-mark]").textContent,
      name: node.querySelector(".a2ui-text:not(.a2ui-text--caption)").textContent,
      word: node.querySelector("[data-a2ui-progress-state]").textContent,
    })),
    buttons: host.querySelectorAll("button").length,
    b: host.querySelectorAll("b").length,
    img: host.querySelectorAll("img").length,
    script: host.querySelectorAll("script").length,
  };
}"""

DEFAULT_STEPS = (
    {"label": "자료 확인", "state": "done"},
    {"label": "초안 작성", "state": "active"},
    {"label": "검토", "state": "pending"},
    {"label": "발송 준비", "state": "pending"},
)


def progress_surface(steps=None, prompt="진행 상황입니다."):
    steps = list(DEFAULT_STEPS if steps is None else steps)
    components = [
        {"id": "root", "component": "Card", "child": "box"},
        {"id": "box", "component": "Column", "children": ["prompt", "progress"]},
        {"id": "prompt", "component": "Text", "text": {"@path": "/progress/prompt"}},
        {"id": "progress", "component": "Progress", "steps": steps},
    ]
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "progress_card",
            "catalogId": CATALOG,
            "components": components,
            "dataModel": {"progress": {"prompt": prompt}},
        },
    }]


def progress_with_button(steps=None):
    steps = list(DEFAULT_STEPS if steps is None else steps)
    components = [
        {"id": "root", "component": "Card", "child": "box"},
        {"id": "box", "component": "Column", "children": ["progress", "actions"]},
        {"id": "progress", "component": "Progress", "steps": steps},
        {"id": "actions", "component": "Row", "children": ["go_button"], "justify": "end"},
        {"id": "go_label", "component": "Text", "text": "계속"},
        {"id": "go_button", "component": "Button", "child": "go_label",
         "action": {"event": {"name": "go", "userMessage": "계속"}}},
    ]
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "progress_card",
            "catalogId": CATALOG,
            "components": components,
            "dataModel": {},
        },
    }]


def fence(payload) -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
    return f"진행 상황입니다.\n\n```a2ui\n{body}\n```\n\n계속 지켜보겠습니다."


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


def _draw(page, messages, strict=True, labels=None, outcome=None):
    return page.evaluate(DRAW, [messages, strict, labels, outcome])


# ---- guide + strict validation -------------------------------------------------


def test_progress_guide_is_in_the_shared_card_guide_and_keeps_existing_blocks():
    from padiem_ai_core.dispatch_preinstruction import (
        CHOICE_CARD_GUIDE,
        CONFIRM_CARD_GUIDE,
        INPUT_CARD_GUIDE,
        MAIL_CARD_GUIDE,
        PROGRESS_CARD_GUIDE,
    )

    assert MAIL_CARD_GUIDE.endswith(CONFIRM_CARD_GUIDE)
    assert len(MAIL_CARD_GUIDE.split("```a2ui\n")[1:]) == 4
    assert CHOICE_CARD_GUIDE in MAIL_CARD_GUIDE
    assert INPUT_CARD_GUIDE in MAIL_CARD_GUIDE
    assert PROGRESS_CARD_GUIDE in MAIL_CARD_GUIDE
    assert "```a2ui" not in PROGRESS_CARD_GUIDE
    for phrase in (
        "진행 상황 카드 안내",
        "2개 이상 8개 이하",
        "한 줄에 40자 이하",
        "HTML 태그를 넣지 마세요",
        "pending",
        "active",
        "done",
        "failed",
        "보기 전용",
        "Button을 넣지 마세요",
        "삭제·발송·결제",
        "Card/Column/Text",
    ):
        assert phrase in PROGRESS_CARD_GUIDE, phrase


@requires_browser
def test_four_steps_render_with_state_word_and_shape(browser, base):
    page = _blank(browser, base)
    result = _draw(page, progress_surface(), strict=True)
    assert result["ok"] is True and result["errors"] == []
    assert [step["name"] for step in result["steps"]] == [
        "자료 확인", "초안 작성", "검토", "발송 준비",
    ]
    assert [step["state"] for step in result["steps"]] == [
        "done", "active", "pending", "pending",
    ]
    # A state is told by its word and its shape, never by colour alone.
    assert [step["mark"] for step in result["steps"]] == ["✓", "◐", "○", "○"]
    assert [step["word"] for step in result["steps"]] == ["완료", "진행 중", "대기", "대기"]
    assert result["buttons"] == 0
    assert "진행 상황입니다." in result["text"]
    assert page.errors == []


@requires_browser
def test_completed_answer_settles_remaining_steps_to_done_without_changing_steps(browser, base):
    page = _blank(browser, base)
    messages = progress_surface()
    before = json.dumps(messages, ensure_ascii=False, sort_keys=True)
    result = _draw(page, messages, strict=True, outcome="completed")
    assert result["ok"] is True and result["errors"] == []
    assert [step["state"] for step in result["steps"]] == ["done", "done", "done", "done"]
    assert [step["mark"] for step in result["steps"]] == ["✓", "✓", "✓", "✓"]
    assert [step["word"] for step in result["steps"]] == ["완료", "완료", "완료", "완료"]
    assert json.dumps(messages, ensure_ascii=False, sort_keys=True) == before
    raw = _draw(page, messages, strict=True)
    assert [step["state"] for step in raw["steps"]] == ["done", "active", "pending", "pending"]
    assert [step["word"] for step in raw["steps"]] == ["완료", "진행 중", "대기", "대기"]
    assert page.errors == []


@requires_browser
def test_stopped_answer_marks_remaining_steps_stopped_and_keeps_failed(browser, base):
    page = _blank(browser, base)
    steps = [
        {"label": "자료 확인", "state": "done"},
        {"label": "초안 작성", "state": "active"},
        {"label": "검토", "state": "pending"},
        {"label": "발송 준비", "state": "failed"},
    ]
    messages = progress_surface(steps)
    result = _draw(page, messages, strict=True, outcome="stopped")
    assert result["ok"] is True and result["errors"] == []
    assert [step["state"] for step in result["steps"]] == ["done", "stopped", "stopped", "failed"]
    assert [step["mark"] for step in result["steps"]] == ["✓", "■", "■", "✕"]
    assert [step["word"] for step in result["steps"]] == ["완료", "멈춤", "멈춤", "실패"]
    raw = _draw(page, messages, strict=True)
    assert [step["state"] for step in raw["steps"]] == ["done", "active", "pending", "failed"]
    assert page.errors == []


@requires_browser
def test_completed_answer_keeps_a_model_failed_step_failed(browser, base):
    page = _blank(browser, base)
    steps = [
        {"label": "자료 확인", "state": "done"},
        {"label": "초안 작성", "state": "active"},
        {"label": "검토", "state": "pending"},
        {"label": "발송 준비", "state": "failed"},
    ]
    result = _draw(page, progress_surface(steps), strict=True, outcome="completed")
    assert result["ok"] is True and result["errors"] == []
    assert [step["state"] for step in result["steps"]] == ["done", "done", "done", "failed"]
    assert [step["mark"] for step in result["steps"]] == ["✓", "✓", "✓", "✕"]
    assert [step["word"] for step in result["steps"]] == ["완료", "완료", "완료", "실패"]
    assert page.errors == []


@requires_browser
def test_english_locale_words_are_used_when_passed(browser, base):
    page = _blank(browser, base)
    labels = {"progress": {"pending": "Pending", "active": "In progress",
                           "done": "Done", "failed": "Failed"}}
    result = _draw(page, progress_surface(), strict=True, labels=labels)
    assert result["ok"] is True and result["errors"] == []
    assert [step["word"] for step in result["steps"]] == [
        "Done", "In progress", "Pending", "Pending",
    ]
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("count", [1, 9])
def test_one_or_nine_steps_are_not_drawn(browser, base, count):
    page = _blank(browser, base)
    steps = [{"label": f"단계 {i}", "state": "pending"} for i in range(count)]
    result = _draw(page, progress_surface(steps), strict=True)
    assert result["ok"] is False
    assert "INVALID_PROGRESS_COUNT" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("state", ["running", "waiting", "ok", "", None, 3])
def test_unknown_state_is_not_drawn(browser, base, state):
    page = _blank(browser, base)
    steps = [dict(DEFAULT_STEPS[0]), {**DEFAULT_STEPS[1], "state": state}]
    result = _draw(page, progress_surface(steps), strict=True)
    assert result["ok"] is False
    assert "INVALID_PROGRESS_STATE" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_two_active_steps_are_not_drawn(browser, base):
    page = _blank(browser, base)
    steps = [
        {"label": "자료 확인", "state": "active"},
        {"label": "초안 작성", "state": "active"},
        {"label": "검토", "state": "pending"},
    ]
    result = _draw(page, progress_surface(steps), strict=True)
    assert result["ok"] is False
    assert "INVALID_PROGRESS_ACTIVE" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("length,ok", [(40, True), (41, False)])
def test_step_label_limit_is_one_line_40_chars(browser, base, length, ok):
    page = _blank(browser, base)
    steps = [dict(DEFAULT_STEPS[0]), {**DEFAULT_STEPS[1], "label": "가" * length}]
    result = _draw(page, progress_surface(steps), strict=True)
    assert result["ok"] is ok
    if not ok:
        assert "INVALID_PROGRESS_LABEL" in result["errors"]
        assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_label_with_newline_is_not_drawn(browser, base):
    page = _blank(browser, base)
    steps = [dict(DEFAULT_STEPS[0]), {**DEFAULT_STEPS[1], "label": "초안\n작성"}]
    result = _draw(page, progress_surface(steps), strict=True)
    assert result["ok"] is False
    assert "INVALID_PROGRESS_LABEL" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_a_progress_card_with_a_button_is_refused(browser, base):
    page = _blank(browser, base)
    result = _draw(page, progress_with_button(), strict=True)
    assert result["ok"] is False
    assert "PROGRESS_HAS_BUTTON" in result["errors"]
    assert page.locator("#host .a2ui-surface").count() == 0
    assert page.errors == []


@requires_browser
def test_progress_html_stays_literal_text(browser, base):
    page = _blank(browser, base)
    hostile = "<b>초안</b><img src=x>"
    steps = [dict(DEFAULT_STEPS[0]), {**DEFAULT_STEPS[1], "label": hostile}]
    result = _draw(page, progress_surface(steps), strict=True)
    assert result["ok"] is True and result["errors"] == []
    assert result["b"] == 0 and result["img"] == 0 and result["script"] == 0
    assert hostile in result["text"]
    assert result["steps"][1]["name"] == hostile
    assert page.locator("#host b, #host img, #host script").count() == 0
    assert page.errors == []


# ---- real Chat screen: view-only, no message is sent ---------------------------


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


@requires_browser
def test_progress_card_is_drawn_view_only_and_sends_nothing(browser, base):
    page, sent = _app(browser, base, answers=[fence(progress_surface()), "알겠습니다."])
    page.locator("#messageInput").fill("진행 상황을 보여 주세요.")
    page.locator("#sendButton").click()
    page.wait_for_selector('.assistant-message[data-rich-response="true"] .a2ui-surface')
    page.wait_for_function("() => !document.getElementById('messageInput').disabled")
    card = page.locator(".assistant-content .rich-response .a2ui-surface")
    assert card.count() == 1
    assert card.locator("[data-a2ui-progress-step]").count() == 4
    assert [card.locator("[data-a2ui-progress-step]").nth(i).get_attribute(
        "data-a2ui-progress-step") for i in range(4)] == ["done", "done", "done", "done"]
    assert [card.locator("[data-a2ui-progress-state]").nth(i).text_content() for i in range(4)] == [
        "완료", "완료", "완료", "완료",
    ]
    assert card.locator("button").count() == 0
    assert card.locator("input").count() == 0
    page.wait_for_timeout(300)
    # Only the question was sent; the card itself sends nothing.
    assert len(sent) == 1
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("lifecycle", ["failed", "cancelled", "timed_out"])
def test_error_or_aborted_answer_draws_remaining_steps_stopped(browser, base, lifecycle):
    page, sent = _app(browser, base, answers=["알겠습니다."])
    page.locator("#messageInput").fill("먼저 한 번 물어봅니다.")
    page.locator("#sendButton").click()
    page.wait_for_selector('.assistant-message[data-rich-response="true"]')
    page.wait_for_function("() => !document.getElementById('messageInput').disabled")
    sent_before = len(sent)
    steps = [
        {"label": "자료 확인", "state": "done"},
        {"label": "초안 작성", "state": "active"},
        {"label": "검토", "state": "pending"},
        {"label": "발송 준비", "state": "failed"},
    ]
    markdown = "```a2ui\n" + json.dumps(progress_surface(steps), ensure_ascii=False) + "\n```"
    page.evaluate(
        """([markdown, lifecycle]) => {
          const fragment = document.getElementById("assistantMessageTemplate").content.cloneNode(true);
          const article = fragment.querySelector(".assistant-message");
          const content = article.querySelector(".assistant-content");
          const rich = document.createElement("div");
          rich.className = "rich-response";
          window.PadiemRichResponse.render(rich, markdown);
          content.appendChild(rich);
          document.getElementById("messageList").appendChild(fragment);
          window.PadiemChatLifecycle.set(article, lifecycle);
        }""",
        [markdown, lifecycle],
    )
    page.wait_for_selector(".assistant-message .a2ui-surface")
    card = page.locator(".assistant-message .a2ui-surface")
    assert [card.locator("[data-a2ui-progress-step]").nth(i).get_attribute(
        "data-a2ui-progress-step") for i in range(4)] == ["done", "stopped", "stopped", "failed"]
    assert [card.locator("[data-a2ui-progress-state]").nth(i).text_content() for i in range(4)] == [
        "완료", "멈춤", "멈춤", "실패",
    ]
    assert card.locator("button").count() == 0
    assert len(sent) == sent_before
    assert page.errors == []


@requires_browser
def test_reopened_conversation_shows_the_progress_card_settled(browser, base):
    question = "진행 상황을 보여 주세요."
    answer = fence(progress_surface())
    detail = {
        "id": CONVERSATION_ID, "title": question, "project_id": None,
        "messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
        ],
    }
    page, sent = _app(
        browser, base, answers=["알겠습니다."],
        conversations={CONVERSATION_ID: detail},
        query=f"?notify=conversation&conversation_id={CONVERSATION_ID}",
    )
    page.wait_for_selector(".a2ui-surface", state="attached")
    card = page.locator(".a2ui-surface")
    assert card.locator("[data-a2ui-progress-step]").count() == 4
    assert [card.locator("[data-a2ui-progress-step]").nth(i).get_attribute(
        "data-a2ui-progress-step") for i in range(4)] == ["done", "done", "done", "done"]
    assert [card.locator("[data-a2ui-progress-state]").nth(i).text_content() for i in range(4)] == [
        "완료", "완료", "완료", "완료",
    ]
    assert card.locator("button").count() == 0
    assert sent == []
    assert page.locator('.assistant-content code[data-language="a2ui"]').count() == 0
    assert page.errors == []
