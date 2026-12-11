"""#9672 남은 화면 표시 2건 — 문장 속 화살표(#9654)·글머리표 아래 문단 들여쓰기(#9650).

실제 렌더러(rich-response)와 실제 글꼴 스택(padiem-tokens·padiem-foundation)을
실제 브라우저에서 돌려 다음을 고정한다.

* 화살표: DOM 텍스트에 U+2192가 그대로 남고, 계산된 글꼴 스택에서 화살표 전용
  얼굴이 SUIT보다 앞에 온다(SUIT의 →는 갈매기표 모양이라 >로 보인다).
* 들여쓰기: 빈 줄 없이 이어지는 문단과 빈 줄 뒤 들여쓴 문단이 모두 항목 안에
  들어가고, 글머리표 글자 시작선과 같은 x좌표(차이 1px 이하)에 온다.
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

ARROW_TEXT = "A \u2192 B \u2192 C \uc21c\uc11c\ub85c \uc774\ub3d9\ud569\ub2c8\ub2e4. \u2192 \uc62c\ubbc0\ub2c5\ub2c8\ub2e4."

LIST_FIXTURE = (
    "- \uccab\uc9f8 \ud56d\ubaa9 \uc124\uba85\uc785\ub2c8\ub2e4\n"
    "\uc774\uc5b4\uc9c0\ub294 \uc124\uba85 \ubb38\ub2e8\uc785\ub2c8\ub2e4\n\n"
    "- \ub458\uc9f8 \ud56d\ubaa9\uc785\ub2c8\ub2e4\n\n"
    "  \ube48 \uc904 \ub4a4 \uc124\uba85 \ubb38\ub2e8\uc785\ub2c8\ub2e4\n"
    "- \uc14b\uc9f8 \ud56d\ubaa9\uc785\ub2c8\ub2e4"
)

THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")

# static/index.html의 관련 순서(styles→tokens→rich→foundation→rich 스킨→테마).
CSS = ("styles.css", "padiem-tokens.css", "rich-response.css",
       "padiem-foundation.css", "padiem-rich.css", "padiem-themes.css",
       "padiem-glass.css", "padiem-cinematic-chat.css", "search-sources.css")

BUILD_JS = r"""
({fixture, theme}) => {
  if (theme) document.documentElement.setAttribute('data-theme', theme);
  const article = document.createElement('article');
  const content = document.createElement('div');
  content.className = 'assistant-content';
  article.appendChild(content);
  document.getElementById('messageList').appendChild(article);
  window.PadiemRichResponse.render(content, fixture);
  return true;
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


def _open(page, base, fixture, theme):
    page.set_content(
        "<!doctype html><html lang='ko'><head><meta charset='utf-8'></head>"
        "<body><main id='messageList'></main></body></html>"
    )
    for css in CSS:
        page.add_style_tag(url=f"{base}/{css}")
    page.add_script_tag(url=f"{base}/rich-response.js")
    page.evaluate(BUILD_JS, {"fixture": fixture, "theme": theme})
    page.wait_for_timeout(250)


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_arrow_character_is_preserved_and_arrow_face_precedes_suit():
    server = _StaticServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            results = {}
            for theme in THEMES:
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = ctx.new_page()
                _open(page, server.base, ARROW_TEXT, theme)
                results[theme] = page.evaluate(r"""
                () => {
                  const para = document.querySelector('.assistant-content p');
                  const text = para ? para.textContent : '';
                  return {
                    arrowCount: [...text].filter((ch) => ch === '\u2192').length,
                    hasGreaterThan: text.includes('>'),
                    fontFamily: para ? getComputedStyle(para).fontFamily : '',
                  };
                }
                """)
                ctx.close()
            browser.close()
    finally:
        server.shutdown()
    for theme, got in results.items():
        assert got["arrowCount"] == 3, (theme, got)
        assert got["hasGreaterThan"] is False, (theme, got)
    # light는 토큰 스택(Pretendard→Noto Sans KR)이 이미 화살표를 그린다.
    # 나머지 테마는 foundation 스택(SUIT가 첫 글꼴)이므로 화살표 얼굴이 앞에 와야 한다.
    for theme in ("dark", "cinematic", "padiem-home", "padiem-glass"):
        family = results[theme]["fontFamily"]
        assert "Padiem Arrow" in family, (theme, family)
        assert family.index("Padiem Arrow") < family.index("SUIT Variable"), (theme, family)


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_bullet_continuation_paragraphs_align_with_bullet_text_start():
    server = _StaticServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            results = {}
            for theme in THEMES:
                for width in (1440, 390):
                    ctx = browser.new_context(viewport={"width": width, "height": 900})
                    page = ctx.new_page()
                    _open(page, server.base, LIST_FIXTURE, theme)
                    results[(theme, width)] = page.evaluate(r"""
                    () => {
                      const content = document.querySelector('.assistant-content');
                      const textStart = (li) => {
                        for (const node of li.childNodes) {
                          if (node.nodeType === 3 && node.textContent.trim()) {
                            const range = document.createRange();
                            range.selectNodeContents(node);
                            const rects = range.getClientRects();
                            if (rects.length) return rects[0].left;
                          }
                        }
                        return null;
                      };
                      const items = [...content.querySelectorAll('.rich-response-list li')].map((li) => ({
                        start: textStart(li),
                        paragraphs: [...li.querySelectorAll('p')].map((p) => ({
                          text: p.textContent,
                          left: p.getBoundingClientRect().left,
                        })),
                      }));
                      return items;
                    }
                    """)
                    ctx.close()
            browser.close()
    finally:
        server.shutdown()
    for (theme, width), items in results.items():
        assert len(items) == 3, (theme, width, items)
        first, second = items[0], items[1]
        assert [p["text"] for p in first["paragraphs"]] == ["이어지는 설명 문단입니다"], (theme, width, first)
        assert [p["text"] for p in second["paragraphs"]] == ["빈 줄 뒤 설명 문단입니다"], (theme, width, second)
        for item in (first, second):
            left = item["paragraphs"][0]["left"]
            assert abs(left - item["start"]) <= 1, (theme, width, item)
