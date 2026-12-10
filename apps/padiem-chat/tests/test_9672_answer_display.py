"""#9672 — 답변 표시 정리: 한 칸 표, 글머리표 이어보기, 출처 접기와 표 카드 색.

실제 렌더러 모듈(rich-response·search/claw 출처)을 실제 브라우저에서 돌려
가짜 답변 픽스처의 렌더링 구조를 고정한다. 소스 파일을 글자로 뒤지지 않고
그려진 DOM 구조·계산 스타일만 본다.
"""

from __future__ import annotations

import http.server
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"

FIXTURE = (
    "가격은 어제보다 \u2192 올랐고, 다음 단계로 \u2192 이동합니다. 근거 [1][2]를 보세요.\n\n"
    "| 항목 |\n| --- |\n| 첫째 값 |\n| 둘째 값 |\n\n"
    "| 이름 | 값 |\n| --- | --- |\n| 가 | 1 |\n\n"
    "- 첫째 항목 설명입니다\n"
    "  이어지는 설명 문단입니다\n"
    "- 둘째 항목입니다"
)

EVIDENCE = [
    {"url": "https://example.com/a", "title": "첫 번째 출처",
     "retrieved_at": "2026-12-09T00:00:00Z"},
    {"url": "https://example.org/b", "title": "두 번째 출처",
     "retrieved_at": "2026-12-09T00:00:00Z"},
    {"url": "https://example.net/c", "title": "세 번째 출처",
     "retrieved_at": "2026-12-09T00:00:00Z"},
]
CLAW_SOURCES = [
    {"url": "https://example.com/a", "title": "첫 번째 출처",
     "retrieved_at": "2026-12-09T00:00:00Z"},
    {"url": "https://example.org/b", "title": "두 번째 출처",
     "retrieved_at": "2026-12-09T00:00:00Z"},
]

BUILD_JS = r"""
({fixture, evidence, clawSources, theme}) => {
  if (theme) document.documentElement.setAttribute('data-theme', theme);
  const mk = () => {
    const article = document.createElement('article');
    const content = document.createElement('div');
    content.className = 'assistant-content';
    article.appendChild(content);
    document.getElementById('messageList').appendChild(article);
    return {article, content};
  };
  const chat = mk();
  window.PadiemRichResponse.render(chat.content, fixture);
  if (evidence) window.PadiemSearchSources.render(chat.article, evidence);
  let claw = null;
  if (clawSources) {
    claw = mk();
    window.PadiemRichResponse.render(claw.content, fixture);
    window.PadiemClawAnswerSources.render(claw.article, clawSources);
  }
  return {chat: !!chat, claw: !!claw};
}
"""


class _StaticServer:
    def __init__(self):
        outer = STATIC

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(outer), **kwargs)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.web.server_address[1]}"

    def shutdown(self):
        self.web.shutdown()


def _open(page, base, **build_kw):
    page.set_content(
        "<!doctype html><html lang='ko'><head><meta charset='utf-8'></head>"
        "<body><main id='messageList'></main></body></html>"
    )
    for css in ("padiem-tokens.css", "styles.css", "padiem-themes.css",
                "padiem-glass.css", "padiem-cinematic-chat.css",
                "rich-response.css", "search-sources.css"):
        page.add_style_tag(url=f"{base}/{css}")
    for js in ("rich-response.js", "search-sources.js", "claw-answer-sources.js"):
        page.add_script_tag(url=f"{base}/{js}")
    page.evaluate(BUILD_JS, build_kw)
    page.wait_for_timeout(250)


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_single_column_table_and_list_continuation_render_structurally():
    server = _StaticServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            _open(page, server.base, fixture=FIXTURE, evidence=None, clawSources=None)
            probe = page.evaluate(r"""
            () => {
              const content = document.querySelector('.assistant-content');
              const tables = content.querySelectorAll('.rich-table-block table');
              const first = tables[0];
              const cont = content.querySelector('.rich-response-list li .rich-response-list-text');
              const list = content.querySelector('.rich-response-list');
              const firstPara = content.querySelector('p');
              return {
                tableCount: tables.length,
                firstHeaderCells: first ? first.querySelectorAll('thead th').length : 0,
                firstHeaderText: first ? first.querySelector('thead th').textContent : null,
                literalPipeLeft: content.textContent.includes('| 항목 |'),
                listItems: content.querySelectorAll('.rich-response-list li').length,
                continuationText: cont ? cont.textContent : null,
                continuationIndented: cont && list
                  ? cont.getBoundingClientRect().left > list.getBoundingClientRect().left : false,
                arrowKept: firstPara ? firstPara.textContent.includes('\u2192') : false,
              };
            }
            """)
            browser.close()
    finally:
        server.shutdown()
    assert probe["tableCount"] == 2
    assert probe["firstHeaderCells"] == 1
    assert probe["firstHeaderText"] == "항목"
    assert probe["literalPipeLeft"] is False
    assert probe["listItems"] == 2
    assert probe["continuationText"] == "이어지는 설명 문단입니다"
    assert probe["continuationIndented"] is True
    assert probe["arrowKept"] is True


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_sources_start_collapsed_and_toggle_open():
    server = _StaticServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            _open(page, server.base, fixture=FIXTURE, evidence=EVIDENCE,
                  clawSources=CLAW_SOURCES)
            outcomes = page.evaluate(r"""
            () => {
              const probe = (article) => {
                const details = article.querySelector('details.answer-sources');
                const summary = article.querySelector('.answer-sources-toggle');
                const list = article.querySelector('.answer-sources-list');
                if (!details || !summary || !list) return null;
                const snap = () => ({
                  label: summary.textContent, open: details.open,
                  listVisible: list.checkVisibility(),
                });
                const before = snap();
                summary.click();
                const opened = snap();
                summary.click();
                const closed = snap();
                return {before, opened, closed};
              };
              const articles = document.querySelectorAll('#messageList article');
              return {chat: probe(articles[0]), claw: probe(articles[1])};
            }
            """)
            browser.close()
    finally:
        server.shutdown()
    for surface in ("chat", "claw"):
        got = outcomes[surface]
        assert got is not None, surface
        assert got["before"]["label"].startswith("출처"), surface
        assert got["before"]["open"] is False, surface
        assert got["before"]["listVisible"] is False, surface
        assert got["opened"]["open"] is True, surface
        assert got["opened"]["listVisible"] is True, surface
        assert got["closed"]["open"] is False, surface
        assert got["closed"]["listVisible"] is False, surface


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_table_card_color_follows_theme_brightness():
    server = _StaticServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            results = {}
            for theme in (None, "dark"):
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = ctx.new_page()
                _open(page, server.base, fixture=FIXTURE, evidence=None,
                      clawSources=None, theme=theme)
                results[theme or "light"] = page.evaluate(r"""
                () => {
                  const probeBg = (value) => {
                    const el = document.createElement('div');
                    el.style.background = value;
                    document.body.appendChild(el);
                    const bg = getComputedStyle(el).backgroundColor;
                    el.remove();
                    return bg;
                  };
                  const block = document.querySelector('.rich-table-block');
                  const th = block.querySelector('th');
                  return {
                    blockBg: getComputedStyle(block).backgroundColor,
                    panelBg: probeBg('var(--panel)'),
                    thBg: getComputedStyle(th).backgroundColor,
                    pageBgToken: probeBg('var(--bg)'),
                  };
                }
                """)
                ctx.close()
            browser.close()
    finally:
        server.shutdown()
    for theme, got in results.items():
        assert got["blockBg"] == got["panelBg"], (theme, got)
        assert got["thBg"] == got["pageBgToken"], (theme, got)
    assert results["light"]["blockBg"] != results["dark"]["blockBg"]
