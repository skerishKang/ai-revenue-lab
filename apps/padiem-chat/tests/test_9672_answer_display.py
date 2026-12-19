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
                "rich-response.css", "padiem-rich.css", "search-sources.css"):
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
              const cont = content.querySelector('.rich-response-list li p');
              const list = content.querySelector('.rich-response-list');
              const firstPara = content.querySelector('p');
              const firstList = content.querySelector('.rich-response-list');
              return {
                tableCount: tables.length,
                firstHeaderCells: first ? first.querySelectorAll('thead th').length : 0,
                firstHeaderText: first ? first.querySelector('thead th').textContent : null,
                literalPipeLeft: content.textContent.includes('| 항목 |'),
                headerParagraph: [...content.querySelectorAll('.rich-response-paragraph')]
                  .some(p => p.textContent.trim() === '항목'),
                firstListTexts: firstList
                  ? [...firstList.querySelectorAll(':scope > li')].map(li => li.textContent.trim())
                  : [],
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
    # #9647: 한 칸(1열) 표는 표 카드가 아니라 목록으로 바뀐다; 두 칸 표만 표로 남는다.
    assert probe["tableCount"] == 1
    assert probe["firstHeaderCells"] == 2
    assert probe["firstHeaderText"] == "이름"
    assert probe["literalPipeLeft"] is False
    assert probe["headerParagraph"] is True
    assert probe["firstListTexts"] == ["첫째 값", "둘째 값"]
    assert probe["listItems"] == 4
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
            async () => {
              const probe = async (article) => {
                const details = article.querySelector('details.answer-sources');
                const summary = article.querySelector('.answer-sources-toggle');
                const list = article.querySelector('.answer-sources-list');
                if (!details || !summary || !list) return null;
                const snap = () => ({
                  label: summary.textContent, open: details.open,
                  ariaExpanded: summary.getAttribute('aria-expanded'),
                  listVisible: list.checkVisibility(),
                });
                const nextToggle = () => new Promise((resolve) =>
                  details.addEventListener('toggle', resolve, {once: true}));
                const before = snap();
                summary.click();
                await nextToggle();
                const opened = snap();
                summary.click();
                await nextToggle();
                const closed = snap();
                return {before, opened, closed};
              };
              const articles = document.querySelectorAll('#messageList article');
              return {chat: await probe(articles[0]), claw: await probe(articles[1])};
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
        assert got["before"]["ariaExpanded"] == "false", surface
        assert got["before"]["listVisible"] is False, surface
        assert got["opened"]["open"] is True, surface
        assert got["opened"]["ariaExpanded"] == "true", surface
        assert got["opened"]["listVisible"] is True, surface
        assert got["closed"]["open"] is False, surface
        assert got["closed"]["ariaExpanded"] == "false", surface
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


ONE_CELL_FIXTURE = "한 칸 표입니다.\n\n| 항목 |\n| --- |\n"
THREE_COL_FIXTURE = "| 이름 | 값 | 비고 |\n| --- | --- | --- |\n| 가 | 1 | 첫 행 |\n| 나 | 2 | 둘째 행 |\n"


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_one_row_one_column_table_becomes_paragraph():
    server = _StaticServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            _open(page, server.base, fixture=ONE_CELL_FIXTURE, evidence=None, clawSources=None)
            probe = page.evaluate(r"""
            () => {
              const content = document.querySelector('.assistant-content');
              return {
                tableCount: content.querySelectorAll('.rich-table-block').length,
                paragraphs: [...content.querySelectorAll('.rich-response-paragraph')]
                  .map(p => p.textContent.trim()),
                literalPipeLeft: content.textContent.includes('| 항목 |'),
              };
            }
            """)
            browser.close()
    finally:
        server.shutdown()
    assert probe["tableCount"] == 0
    assert "항목" in probe["paragraphs"]
    assert probe["literalPipeLeft"] is False


CONTRAST_JS = r"""
() => {
  // 투명 패널 아래의 실제 페이지 배경(--bg)을 깔고 재는 생산 화면과 맞춥니다.
  const pageBg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
  if (pageBg) document.body.style.backgroundColor = pageBg;
  const parseC = (s) => { const m = (s || '').match(/[\d.]+/g).map(Number); return [m[0], m[1], m[2], m.length > 3 ? m[3] : 1]; };
  const lum = (c) => {
    const m = c.slice(0, 3).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
    return 0.2126 * m[0] + 0.7152 * m[1] + 0.0722 * m[2];
  };
  const over = (fg, bg) => [0, 1, 2].map(i => Math.round(fg[i] * fg[3] + bg[i] * (1 - fg[3])));
  const effBg = (el) => {
    const layers = []; let node = el;
    while (node && node !== document.documentElement) {
      const bg = parseC(getComputedStyle(node).backgroundColor);
      if (bg[3] > 0) layers.push(bg);
      node = node.parentElement;
    }
    let base = [255, 255, 255];
    for (let i = layers.length - 1; i >= 0; i--) base = over(layers[i], base.concat(1));
    return base;
  };
  const ratio = (fgStr, el) => {
    const fg = parseC(fgStr); const bg = effBg(el);
    const fgc = fg[3] < 1 ? over(fg, bg.concat(1)) : fg.slice(0, 3);
    const x = lum(fgc.concat(1)), y = lum(bg.concat(1));
    return Math.round(((Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)) * 100) / 100;
  };
  const block = document.querySelector('.rich-table-block');
  const th = block.querySelector('th');
  const td = block.querySelector('td');
  const label = block.querySelector('.rich-table-actions span');
  const download = block.querySelector('.rich-table-download');
  return {
    th: ratio(getComputedStyle(th).color, th),
    td: ratio(getComputedStyle(td).color, td),
    label: ratio(getComputedStyle(label).color, label),
    download: ratio(getComputedStyle(download).color, download),
  };
}
"""


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
@pytest.mark.parametrize("theme", ["light", "dark", "padiem-glass", "cinematic", "padiem-home"])
@pytest.mark.parametrize("width", [1440, 390])
def test_table_card_text_contrast_in_every_theme(theme, width):
    server = _StaticServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": width, "height": 950})
            page = ctx.new_page()
            _open(page, server.base, fixture=THREE_COL_FIXTURE, evidence=None,
                  clawSources=None, theme=theme)
            got = page.evaluate(CONTRAST_JS)
            browser.close()
    finally:
        server.shutdown()
    for part, value in got.items():
        assert value >= 4.5, (theme, width, part, value)
