"""#9615 보정: the turn-status footer is machine-readable only.

The [turn-status: …] line the model writes at the end of an answer never
reaches the rendered surface — not while streaming, not on reopen of a
stored conversation. The browser proves the shipped modules behave this
way; the parser contract is pinned in test_9615_harness_tool_rules.py.
"""
from __future__ import annotations

import http.server
import threading
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"


class _StaticHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC.parent), **kwargs)

    def log_message(self, *args):
        pass


HARNESS = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"></head>
<body>
<div id="messageList"></div>
<template id="assistantMessageTemplate">
  <article class="assistant-message">
    <div class="assistant-body">
      <span data-assistant-product>Padiem Chat</span>
      <span data-runtime-label></span>
      <div class="assistant-content"></div>
    </div>
  </article>
</template>
<script src="/static/message-lifecycle.js"></script>
</body></html>
"""


@pytest.fixture(scope="module")
def page_url(tmp_path_factory):
    harness_path = STATIC / "_9615_turn_status_hiding_harness.html"
    harness_path.write_text(HARNESS, encoding="utf-8", newline="\n")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/static/_9615_turn_status_hiding_harness.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        harness_path.unlink(missing_ok=True)


@pytest.fixture(scope="module")
def browser_page(page_url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(page_url)
        yield page
        browser.close()


def _add_article(page) -> None:
    page.evaluate("""() => {
      const template = document.getElementById('assistantMessageTemplate');
      const article = template.content.cloneNode(true).querySelector('.assistant-message');
      document.getElementById('messageList').appendChild(article);
    }""")


def test_streamed_answer_never_shows_the_turn_status_line(browser_page) -> None:
    """(a) streaming: the footer never lands in the visible answer."""

    page = browser_page
    _add_article(page)
    result = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      if (!lifecycle || !lifecycle.showStreamText || !lifecycle.appendStreamDelta) {
        return { skipped: true };
      }
      const content = document.querySelector('.assistant-message .assistant-content');
      content.replaceChildren();
      const paragraph = document.createElement('p');
      const textNode = document.createTextNode('');
      paragraph.appendChild(textNode);
      content.appendChild(paragraph);
      // The model streams the answer body and then the footer line.
      const chunks = ['한 것: 수정\\n', '확인 결과: 다시 읽음\\n', '남은 일: 없음\\n', '[turn-status: complete]'];
      let full = '';
      for (const chunk of chunks) {
        full += chunk;
        lifecycle.appendStreamDelta(textNode, chunk);
        lifecycle.showStreamText(textNode, full);
      }
      const visibleText = document.querySelector('.assistant-message .assistant-content').textContent;
      return { skipped: false, visibleText, shownLen: textNode.data.length };
    }""")
    assert result["skipped"] is False, result
    # The footer never appears in the visible surface, even mid-stream.
    assert "[turn-status:" not in result["visibleText"], result
    assert "[턴상태:" not in result["visibleText"], result
    assert "남은 일: 없음" in result["visibleText"], result
    # The view is authoritative for display: it carries no footer at all.
    assert result["visibleText"] == "한 것: 수정\n확인 결과: 다시 읽음\n남은 일: 없음", result


def test_stored_answer_reopen_never_shows_the_turn_status_line(browser_page) -> None:
    """(a) reopen: a stored answer never shows the footer line."""

    page = browser_page
    _add_article(page)
    result = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      if (!lifecycle || !lifecycle.stripTurnStatusFooter) return { skipped: true };
      const stored = '한 것: 수정\\n확인 결과: 다시 읽음\\n남은 일: 없음\\n[turn-status: in-progress] next: 출력 확인';
      const stripped = lifecycle.stripTurnStatusFooter(stored);
      const content = document.querySelector('.assistant-message .assistant-content');
      content.replaceChildren();
      const paragraph = document.createElement('p');
      paragraph.textContent = stripped;
      content.appendChild(paragraph);
      const visibleText = document.querySelector('.assistant-message .assistant-content').textContent;
      return { skipped: false, stripped, visibleText };
    }""")
    assert result["skipped"] is False, result
    assert "[turn-status:" not in result["stripped"], result
    assert "[turn-status:" not in result["visibleText"], result
    assert "남은 일: 없음" in result["visibleText"], result


def test_server_side_stripping_is_pinned_in_the_shipped_route() -> None:
    """The stored conversation body keeps the footer off the user-visible side."""

    route_source = (ROOT / "app" / "chat_routes.py").read_text(encoding="utf-8")
    assert "strip_turn_status_footer" in route_source
    # The store write uses the stripped answer, not the raw stream text.
    assert 'answer = strip_turn_status_footer("".join(answer_parts))' in route_source
    # The lifecycle module owns the hiding helpers the browser tests use.
    lifecycle = (ROOT / "static" / "message-lifecycle.js").read_text(encoding="utf-8")
    assert "stripTurnStatusFooter" in lifecycle
    assert "showStreamText" in lifecycle
    # The done frame keeps the state as its own fields (no visible copy).
    assert "turn_status_fields" in route_source
