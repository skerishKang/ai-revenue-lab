"""#10681 — answers whose table is an a2ui card get the Excel button too.

The phone answer of 2027-01-02 showed a bordered table with a CSV button but
no "엑셀로 받기": the button was attached only to markdown tables
(.rich-table-block). This check builds the a2ui table block the card renderer
makes (.a2ui-table-block) and asserts the button lands beside CSV, in the same
actions row, and asks for that table number.
"""
from __future__ import annotations

import http.server
import threading
from pathlib import Path

import pytest

try:  # pragma: no cover - a runner without the browser harness skips this file
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

pytestmark = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

STATIC = Path(__file__).resolve().parents[1] / "static"
CID = "chat_" + "a" * 32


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


A2UI_BLOCK = """
  const article = document.createElement('article');
  article.className = 'assistant-message';
  article.dataset.lifecycle = 'completed';
  const content = document.createElement('div');
  content.className = 'assistant-content';
  article.appendChild(content);
  document.getElementById('messageList').appendChild(article);

  // One markdown table first (the card answers can carry both), then the card.
  window.PadiemRichResponse.render(content, '| A | B |\\n|---|---|\\n| x | y |');

  const block = document.createElement('div');
  block.className = 'a2ui-table-block';
  const actions = document.createElement('div');
  actions.className = 'rich-table-actions';
  const label = document.createElement('span');
  label.className = 'a2ui-table-label';
  label.textContent = '표';
  const csv = document.createElement('button');
  csv.type = 'button';
  csv.className = 'rich-table-download';
  csv.textContent = 'CSV 다운로드';
  actions.append(label, csv);
  const table = document.createElement('table');
  table.className = 'a2ui-table';
  const head = document.createElement('thead');
  const hr = document.createElement('tr');
  ['품목', '수량', '단가', '금액'].forEach((text) => {
    const th = document.createElement('th');
    th.className = 'a2ui-table-cell';
    th.textContent = text;
    hr.appendChild(th);
  });
  head.appendChild(hr);
  const body = document.createElement('tbody');
  [['연필', '3자루', '약 166.67원', '500원'],
   ['공책', '2권', '750원', '1,500원'],
   ['지우개', '5개', '60원', '300원']].forEach((cells) => {
    const tr = document.createElement('tr');
    cells.forEach((text) => {
      const td = document.createElement('td');
      td.className = 'a2ui-table-cell';
      td.textContent = text;
      tr.appendChild(td);
    });
    body.appendChild(tr);
  });
  table.append(head, body);
  block.append(actions, table);
  content.appendChild(block);
  return article;
"""


def test_a2ui_table_card_gets_the_excel_button_beside_csv():
    server = _StaticServer()
    requests: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/api/conversations/**/xlsx", lambda route: (
                requests.append(route.request.url),
                route.fulfill(status=200, body=b"PK",
                              headers={"Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                       "Content-Disposition": "attachment; filename*=UTF-8''t.xlsx"})))
            page.goto(server.base + "/index.html?noapp=1", wait_until="domcontentloaded")
            page.evaluate("""() => {
              document.documentElement.lang = 'ko';
              document.body.innerHTML = '<main id="messageList"></main>';
              window.PadiemChatConversationState = {getConversationId: () => window.__cid || ''};
              window.PadiemChatLifecycle = {states: {COMPLETED: 'completed'}, isCompleted: (a) => a.dataset.lifecycle === 'completed'};
            }""")
            for name in ("padiem-tokens.css", "rich-response.css", "padiem-rich.css"):
                page.add_style_tag(url=f"{server.base}/{name}")
            page.add_script_tag(url=f"{server.base}/rich-response.js")
            page.add_script_tag(url=f"{server.base}/answer-table-xlsx.js")
            page.evaluate("() => { window.__cid = '%s'; }" % CID)
            page.evaluate("() => {" + A2UI_BLOCK + "}")
            page.evaluate("() => window.PadiemAnswerTableXlsx.attach(document.querySelector('.assistant-message'))")

            buttons = page.locator(".a2ui-table-block .rich-table-xlsx-download")
            assert buttons.count() == 1
            actions = page.locator(".a2ui-table-block .rich-table-actions").first
            assert actions.locator(".rich-table-download").count() == 1  # CSV stays
            assert buttons.first.inner_text().strip() == "엑셀로 받기"
            assert actions.locator(".rich-table-xlsx-download").count() == 1
            buttons.first.click()
            page.wait_for_timeout(500)
            # Markdown table is 1, the a2ui card's table is 2 — the same order the
            # server reads the stored answer.
            assert requests == [f"{server.base}/api/conversations/{CID}/messages/1/tables/2/xlsx"]
            browser.close()
    finally:
        server.shutdown()
