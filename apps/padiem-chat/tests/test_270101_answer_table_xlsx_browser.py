from __future__ import annotations

import base64
import http.server
import io
import threading
from pathlib import Path
import sys

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
SHOT_DIR = Path("E:/chat-qa/full-check-270101/shots")
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from _support.voice_answer_page_261223 import serve, voice_page  # noqa: E402
from _support.boot_request_stub_261223 import CONVERSATION_ID  # noqa: E402
CID = "chat_" + "a" * 32
TABLES = (
    "| Item | Amount | Phone | Code | Date | Unit | Formula |\n|---|---:|---|---|---|---|---|"
    "\n| Widget | 1,250,000 | 010-1234-5678 | 007 | 2027-01-01 | 5개 | =1+1 |"
    "\n| Loss | -3,000 | 010-1234-5678 | 007 | 2027-01-01 | 5개 | =1+1 |"
    "\n\n| Other | Count |\n|---|---:|\n| Second table | 3 |"
)


class _StaticServer:
    def __init__(self):
        root = STATIC

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(root), **kwargs)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.web.server_address[1]}"

    def shutdown(self):
        self.web.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_stored_answer_table_xlsx_download_and_mobile_layout():
    from openpyxl import load_workbook

    from app.markdown_xlsx import markdown_tables_to_xlsx
    xlsx_bytes = markdown_tables_to_xlsx(TABLES)
    check = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert list(check.worksheets[0].values) == [
        ("Item", "Amount", "Phone", "Code", "Date", "Unit", "Formula"),
        ("Widget", 1250000, "010-1234-5678", "007", "2027-01-01", "5개", "=1+1"),
        ("Loss", -3000, "010-1234-5678", "007", "2027-01-01", "5개", "=1+1"),
    ]
    assert check.active["B2"].data_type == "n" and check.active["G2"].data_type == "s"
    assert check.active["B3"].value == -3000
    check.close()

    server = _StaticServer()
    requests = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 390, "height": 844}, accept_downloads=True)
            page = context.new_page()

            def route_handler(route):
                requests.append(route.request.url)
                route.fulfill(status=200, body=xlsx_bytes, headers={
                    "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "Content-Disposition": "attachment; filename*=UTF-8''answer.xlsx",
                })

            page.route("**/api/conversations/**/xlsx", route_handler)

            def setup():
                page.goto(server.base + "/")
                page.evaluate("document.documentElement.lang = 'ko'; document.body.innerHTML = '<main id=\"messageList\"></main>'; window.PadiemChatConversationState = {getConversationId: () => window.__cid || ''}; window.PadiemChatLifecycle = {states: {COMPLETED: 'completed'}, isCompleted: (article) => article.dataset.lifecycle === 'completed'}")
                for name in ("styles.css", "padiem-tokens.css", "rich-response.css", "padiem-rich.css", "padiem-themes.css", "padiem-editorial.css"):
                    page.add_style_tag(url=f"{server.base}/{name}")
                page.add_script_tag(url=f"{server.base}/rich-response.js")

            def load(mode="stored"):
                page.evaluate("""({mode, tables}) => {
                  window.__cid = mode === 'stored' ? '""" + CID + """' : '';
                      const list = document.getElementById('messageList');
                      list.innerHTML = '';
                  const add = (content) => {
                    const a = document.createElement('article'); a.className = 'assistant-message';
                    const c = document.createElement('div'); c.className = 'assistant-content'; a.appendChild(c); list.appendChild(a);
                    a.dataset.lifecycle = 'completed';
                    window.PadiemRichResponse.render(c, content);
                    a.dispatchEvent(new CustomEvent('padiem:message-lifecycle', {bubbles: true, detail: {state: 'completed'}}));
                  };
                  if (mode === 'stored') { add(tables); return; }
                  add('| A | B |\\n|---|---|\\n| x | y |');
                  if (mode === 'progress') list.insertAdjacentHTML('beforeend', '<article class="assistant-message"><div class="assistant-content">Working…</div></article>');
                }""", {"mode": mode, "tables": TABLES})

            setup()
            load()
            buttons = page.locator(".rich-table-xlsx-download")
            assert buttons.count() == 2
            assert page.locator(".rich-table-download").count() == 2  # CSV remains available
            with page.expect_download() as pending:
                buttons.nth(1).click()
            download = pending.value
            assert download.suggested_filename == "answer.xlsx"
            assert requests == [f"{server.base}/api/conversations/{CID}/messages/1/tables/2/xlsx"]
            check2 = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
            assert list(check2.active.values)[1][1:] == (1250000, "010-1234-5678", "007", "2027-01-01", "5개", "=1+1")
            check2.close()
            with page.expect_download():
                page.locator(".rich-table-download").first.click()

            setup()
            assert page.locator(".rich-table-xlsx-download").count() == 0
            load()
            assert page.locator(".rich-table-xlsx-download").count() == 2
            load("missing")
            assert page.locator(".rich-table-xlsx-download").count() == 0
            load("progress")
            assert page.locator(".rich-table-xlsx-download").count() == 0
            load()
            page.route("**/api/conversations/**/xlsx", lambda route: route.fulfill(status=503, body="no"))
            page.locator(".rich-table-xlsx-download").first.click()
            page.wait_for_function("document.querySelector('.rich-table-xlsx-download').textContent.includes('못했습니다')")
            assert "엑셀 파일을 만들지 못했습니다" in page.locator(".rich-table-xlsx-download").first.inner_text()
            page.unroute("**/api/conversations/**/xlsx")
            load()
            SHOT_DIR.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(SHOT_DIR / "answer-table-xlsx-mobile-390.png"), full_page=True)
            overflow = page.evaluate("""() => ({width: innerWidth, scroll: document.documentElement.scrollWidth,
              clipped: [...document.querySelectorAll('.rich-table-xlsx-download, .rich-table-download')]
                .some(e => { const r=e.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth; })})""")
            assert overflow["scroll"] <= overflow["width"] + 1, overflow
            assert not overflow["clipped"], overflow
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_real_chat_page_mobile_table_buttons_are_reachable():
    with serve() as site:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            with voice_page(browser, site, width=390, height=844) as chat:
                chat.type_and_send("표로 정리해줘")
                chat.wait_turn(1)
                chat.answer(TABLES, conversation_id=CONVERSATION_ID)
                page = chat.page
                page.wait_for_function("document.querySelectorAll('.rich-table-xlsx-download').length === 2")
                button = page.locator(".rich-table-xlsx-download").first
                button.scroll_into_view_if_needed()
                metrics = button.evaluate("""b => { const r=b.getBoundingClientRect(); const x=r.left+r.width/2,y=r.top+r.height/2;
                  const hit=document.elementFromPoint(x,y); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,
                  viewport:innerWidth, hitTag:hit?.tagName, hitClass:hit?.className,
                  hitIsButton:hit===b || b.contains(hit)}; }""")
                assert metrics["left"] >= 0 and metrics["right"] <= metrics["viewport"], metrics
                assert metrics["hitIsButton"], metrics
                button.click()
                SHOT_DIR.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(SHOT_DIR / "answer-table-xlsx-mobile-390.png"), full_page=True)
                print("REAL_MOBILE_METRICS", metrics)
            browser.close()
