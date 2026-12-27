"""모델은 카드의 내용만 적고, 단추·이름표·배치는 화면이 채운다. 일곱 카드가 예전 모양과 똑같이 그려진다.

예전 안내대로 적힌 카드는 저장된 지난 대화에 있으므로 그대로 그려야 한다. 화면이 답을 카드로 바꾸는
실제 코드를 브라우저에서 돌린다. 모델은 부르지 않는다.
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

from _support.a2ui_card_routes_261224 import chat_route_systems, run_in_thread
from _support.card_guide_examples import CARDS, full_card, guide_card
from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

requires_browser = pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed in this environment")
SITE = Path(__file__).resolve().parent.parent / "static"
PAGE = (
    '<!doctype html><html lang="ko"><head><meta charset="utf-8"></head><body><main id="messageList"></main>'
    '<form id="composerForm"><textarea id="messageInput"></textarea></form>'
    '<script src="./a2ui-renderer.js"></script><script src="./a2ui-fallback.js"></script>'
    '<script src="./a2ui-chat-mount.js"></script></body></html>'
)
# 끝난 답 하나를 화면에 놓고, 답이 끝났다는 신호를 보낸다. 카드가 그려진 모양을 돌려준다.
SHOW = """(source) => {
  const list = document.getElementById("messageList");
  list.innerHTML = '<article class="assistant-message"><div class="assistant-content"><div class="rich-response">'
    + '<div class="rich-code-block"><code data-language="a2ui"></code></div></div></div></article>';
  list.querySelector("code").textContent = source;
  window.__sent = [];
  document.getElementById("composerForm").onsubmit = (event) => {
    event.preventDefault();
    window.__sent.push(document.getElementById("messageInput").value);
  };
  list.firstElementChild.dispatchEvent(new CustomEvent("padiem:message-lifecycle", { bubbles: true, detail: { state: "completed" } }));
  const card = list.querySelector(".a2ui-host");
  return { card: card && card.innerHTML, text: list.textContent, plain: PadiemA2ui.plainText(source) };
}"""


@pytest.fixture(scope="module")
def page():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(SITE), **kwargs)

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as web, sync_playwright() as play:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        browser = play.chromium.launch(headless=True)
        opened = browser.new_page()
        opened.route("**/cards.html", lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=PAGE))
        opened.goto(f"http://127.0.0.1:{web.server_address[1]}/cards.html")
        yield opened
        browser.close()
        web.shutdown()


def show(page, card):
    return page.evaluate(SHOW, card if isinstance(card, str) else json.dumps(card, ensure_ascii=False, indent=2))


@requires_browser
@pytest.mark.parametrize("name", CARDS)
def test_a_card_with_only_its_content_looks_the_same_as_the_full_one(page, name):
    short, full = show(page, guide_card(name)), show(page, full_card(name))
    assert full["card"]
    assert short == full


@requires_browser
def test_a_pressed_answer_and_typed_values_are_sent_as_the_next_message(page):
    show(page, guide_card("confirm"))
    page.get_by_role("button", name="아니오").click()
    assert page.evaluate("window.__sent") == ["아니오"]
    show(page, {"card": "confirm", "text": "보낼까요?", "yes": "네, 보내 주세요", "no": "그만둘게요"})
    page.get_by_role("button", name="네, 보내 주세요").click()
    assert page.evaluate("window.__sent") == ["네, 보내 주세요"]
    show(page, guide_card("choice"))
    page.get_by_role("button", name="B").click()
    assert page.evaluate("window.__sent") == ["B"]
    show(page, guide_card("input"))
    page.locator("input").first.fill("김하나")
    page.get_by_role("button", name="보내기").click()
    assert page.evaluate("window.__sent") == ["이름: 김하나"]


@requires_browser
def test_a_mail_without_a_recipient_or_subject_still_shows_what_it_has(page):
    shown = show(page, {"card": "mail", "to": "", "subject": "회의 안내", "body": "내일 뵙겠습니다."})
    assert "제목" in shown["text"] and "내일 뵙겠습니다." in shown["text"] and "받는 사람" not in shown["text"]
    assert page.locator(".a2ui-host a").count() == 0
    shown = show(page, {"card": "mail", "to": "a@example.com", "body": "본문만"})
    assert page.locator(".a2ui-host a").get_attribute("href").startswith("mailto:a%40example.com?body=")


@requires_browser
def test_words_in_a_card_are_never_markup(page):
    show(page, {"card": "table", "columns": ["<b>가</b>"], "rows": [["<script>window.__bad = 1</script>"]]})
    assert page.locator(".a2ui-host b, .a2ui-host script").count() == 0
    assert "<script>" in page.locator(".a2ui-host td").inner_text()
    assert page.evaluate("window.__bad") is None


@requires_browser
@pytest.mark.parametrize(("card", "kept"), [
    ({"card": "table", "columns": ["항목", "값"], "rows": [["사과", "3"], ["배"]]}, "사과 | 3"),
    ({"card": "choice", "text": "어느 것?", "options": ["하나뿐"]}, "하나뿐"),
    ({"card": "progress", "text": "진행", "steps": [{"label": "준비", "state": "모름"}]}, "준비"),
    ({"card": "input", "text": "로그인 값", "fields": [
        {"label": "비밀번호", "type": "text"}, {"label": "이름", "type": "text"}]}, "로그인 값"),
    ({"card": "poem", "text": "모르는 카드"}, "모르는 카드"),
])
def test_a_card_that_breaks_a_rule_is_shown_as_text_and_never_as_json(page, card, kept):
    shown = show(page, card)
    assert shown["card"] is None and shown["plain"] is None
    assert kept in shown["text"]
    assert '"card"' not in shown["text"] and "비밀번호" not in shown["text"]


@requires_browser
def test_a_card_with_nothing_to_show_says_so(page):
    assert "카드를 보여 주지 못했어요" in show(page, {"card": "mail"})["text"]


def test_the_guide_is_short_and_shows_every_card_once():
    assert all(guide_card(name) for name in CARDS)
    assert '"component"' not in MAIL_CARD_GUIDE and "createSurface" not in MAIL_CARD_GUIDE
    assert "그 밖의 질문에는 a2ui 블록을 쓰지 마세요" in MAIL_CARD_GUIDE


@requires_browser
def test_this_screen_says_it_draws_the_short_form_on_both_ways_of_asking(page):
    page.add_script_tag(url="./chat-transport.js")
    sent = page.evaluate("""async () => {
      const sent = [];
      window.fetch = async (url, options) => {
        sent.push([url, options.headers["X-Padiem-Card-Form"], JSON.parse(options.body).a2ui_cards]);
        return new Response(JSON.stringify({ answer: "답" }), { status: 200, headers: { "content-type": "application/json" } });
      };
      const payload = { messages: [{ role: "user", content: "안녕" }] };
      await PadiemChatTransport.requestCompleted(payload);
      await PadiemChatTransport.requestStreaming(payload).catch(() => null);
      return sent;
    }""")
    assert sent == [["/api/chat", "content", True], ["/api/chat/stream", "content", True]]


@pytest.mark.parametrize("stream", [False, True])
def test_a_page_opened_before_the_short_form_gets_a_text_answer(monkeypatch, stream):
    def systems(form):
        return run_in_thread(lambda: chat_route_systems(monkeypatch, declared=True, stream=stream, form=form))

    assert all(text.count(MAIL_CARD_GUIDE) == 1 for text in systems("content"))
    assert all("카드 안내" not in text for text in systems(None))
