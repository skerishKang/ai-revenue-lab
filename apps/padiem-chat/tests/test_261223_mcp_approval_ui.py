"""#10306: approval entry opens Connected AI on the exact item with easy states."""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "static"
APPROVAL_ID = "mcpa_" + "a" * 32
LINK = {"link_id": "pclink_" + "b" * 32, "mesh_node_id": "node/test/pc-one",
        "label": "작업 PC", "state": "active"}
APPROVAL = {
    "id": APPROVAL_ID, "token_id": "mcp_" + "c" * 32, "token_name": "내 도구",
    "device_id": LINK["mesh_node_id"], "tool_name": "pc_write",
    "arguments": {"path": "C:/업무/초안.txt", "content": "첫 줄\n둘째 줄"},
    "request_digest": "d" * 64, "created_at": "2026-12-23T09:00:00Z",
    "expires_at": "2099-12-24T09:00:00Z", "status": "pending",
}
SIGNED = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "검증 사용자", "email": "verify@example.local"},
    "member_grade": "free", "history_ready": True, "project_files_ready": True,
    "shared_login_enabled": True, "shared_session_present": True,
    "session_state": "signed_in",
}


class _State:
    def __init__(self, *, approvals=None, detail=None, mutation=None,
                 pending_count=0, pending_id=None, tool_rows=None, has_tool=False):
        self.approvals = list(approvals if approvals is not None else [APPROVAL])
        self.detail = detail
        self.mutation = mutation
        self.pending_count = pending_count
        self.pending_id = pending_id
        self.tool_rows = list(tool_rows or [])
        self.has_tool = has_tool
        self.posts = []
        self.requests = []


class _Handler(SimpleHTTPRequestHandler):
    state = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass

    def _send(self, body, status=200):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        st = self.server.state
        parsed = urlparse(self.path)
        path = parsed.path
        st.requests.append(("GET", path))
        if path == "/api/auth/status":
            return self._send(SIGNED)
        if path == "/api/account/mcp/tokens":
            return self._send({"ok": True, "tokens": [], "recommended_endpoint": ""})
        if path == "/api/account/mcp/approvals":
            return self._send({"ok": True, "approvals": st.approvals})
        if path.startswith("/api/account/mcp/approvals/"):
            if st.detail is not None:
                return self._send(st.detail[1], st.detail[0])
            return self._send({"ok": True, "approval": {**APPROVAL, "status": "denied"},
                               "state": "finished"}, 409)
        if path == "/api/account/mcp/oauth/clients":
            return self._send({"ok": True, "clients": []})
        if path == "/api/pc/pairings":
            return self._send({"ok": True, "links": [LINK]})
        if path == "/api/conversations":
            query = urlparse(self.path).query
            tool = "kind=tool" in query
            return self._send({
                "conversations": st.tool_rows if tool else [],
                "next_cursor": None, "has_tool": st.has_tool,
                "pending_approvals": st.pending_count,
                "pending_approval_id": st.pending_id,
            })
        if path in ("/api/projects",):
            return self._send({"ok": True, "projects": [], "next_cursor": None})
        if path == "/api/claw/runs":
            return self._send({"ok": True, "runs": []})
        if path == "/api/account/model-selection":
            return self._send({"ok": True, "selection": {"tier": "free"}, "restorable_tier": "free"})
        if path == "/api/chat/custom/credential":
            return self._send({"ok": True, "providers": [], "credentials": []})
        if path == "/api/b66/runtime-config":
            return self._send({"ok": True, "runtime": {}})
        if path == "/api/admin/session":
            return self._send({"ok": True, "authenticated": True, "role": None,
                               "site_feedback_sites": [], "capabilities": {
                                   "chat_admin": False, "site_feedback_admin": False}})
        if path == "/api/b66/admin/me":
            return self._send({"ok": True, "state": "not_admin"})
        if path == "/health":
            return self._send({"ok": True, "projects": True, "history": True})
        if path.startswith("/api/"):
            return self._send({"ok": True, "list": [], "items": [], "news": [], "unread": 0})
        return super().do_GET()

    def do_POST(self):
        st = self.server.state
        parsed = urlparse(self.path)
        st.requests.append(("POST", parsed.path))
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        if parsed.path.startswith("/api/account/mcp/approvals/"):
            st.posts.append(payload)
            if st.mutation is not None:
                return self._send(st.mutation[0], st.mutation[1])
            approval = {**APPROVAL, "status": "approved" if payload.get("decision") == "approve" else "denied"}
            return self._send({"ok": True, "approval": approval})
        return self._send({"ok": True})


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.state = _State()
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield httpd
    finally:
        httpd.shutdown()


def _visit(pw, server, query):
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.route("https://**/*", lambda route: route.abort())
    page.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html{query}",
              wait_until="load", timeout=45000)
    page.wait_for_selector("#advancedSettingsView:not([hidden])", timeout=15000)
    page.wait_for_function(
        "() => document.querySelector('[data-advanced-block=\"ai\"]').hidden === false",
        timeout=5000)
    return browser, page


def test_entry_address_opens_connected_ai_item_without_deciding(server):
    with sync_playwright() as pw:
        browser, page = _visit(pw, server, "?approval_id=" + APPROVAL_ID)
        page.wait_for_selector("#mcpGatewayApprovals .mcp-settings-approval", timeout=10000)
        card = page.locator("#mcpGatewayApprovals .mcp-settings-approval").first
        assert APPROVAL["arguments"]["path"] in card.inner_text()
        assert APPROVAL["arguments"]["content"] in card.inner_text()
        assert "approval_id" not in page.url
        assert server.state.posts == []
        browser.close()


def test_entry_address_explains_expired_other_account_and_finished(server):
    cases = [
        ((410, {"error": {"code": "mcp_approval_expired", "message": "x"}}), [], "승인 시간이 지났"),
        ((404, {"error": {"code": "mcp_approval_not_found", "message": "x"}}), [], "계정의 작업이 아니거나"),
        ((409, {"error": {"code": "mcp_approval_finished", "message": "x"}}), [], "이미 끝난 승인"),
    ]
    with sync_playwright() as pw:
        for detail, approvals, expected in cases:
            server.state = _State(approvals=approvals, detail=detail)
            browser, page = _visit(pw, server, "?approval_id=" + APPROVAL_ID)
            try:
                page.wait_for_function(
                    "(text) => (document.getElementById('mcpGatewayApprovalMessage')?.textContent || '').includes(text)",
                    arg=expected, timeout=10000)
                assert server.state.posts == []
            finally:
                browser.close()


def test_approval_card_shows_save_facts_first_and_approved_retry_message(server):
    with sync_playwright() as pw:
        browser, page = _visit(pw, server, "?approval_id=" + APPROVAL_ID)
        page.wait_for_selector("#mcpGatewayApprovals .mcp-settings-approval", timeout=10000)
        card = page.locator("#mcpGatewayApprovals .mcp-settings-approval").first
        text = card.inner_text()
        for value in ("초안.txt", "C:/업무", "새로 만들거나 덮어쓰기", "B", "남음", "승인", "거절"):
            assert value in text, (value, text)
        fields = page.locator("#mcpGatewayApprovals .mcp-settings-approval .mcp-settings-field")
        first = [fields.nth(i).inner_text() for i in range(5)]
        assert "초안.txt" in first[0]
        assert "C:/업무" in first[1]
        assert "새로 만들거나 덮어쓰기" in first[2]
        assert "B" in first[3]
        assert "남음" in first[4]
        approve = page.locator("#mcpGatewayApprovals .mcp-settings-approval button").filter(has_text="승인").first
        approve.click()
        page.wait_for_function(
            "() => (document.getElementById('mcpGatewayApprovals')?.textContent || '').includes('외부 AI에 같은 작업을 다시 요청해 주세요. 한 번 실행됩니다')",
            timeout=10000)
        assert server.state.posts == [{"decision": "approve", "request_digest": "d" * 64}]
        browser.close()


def test_pending_notice_rides_the_existing_read_and_opens_then_disappears(server):
    server.state = _State(pending_count=2, pending_id=APPROVAL_ID)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.route("https://**/*", lambda route: route.abort())
        page.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html",
                  wait_until="load", timeout=45000)
        page.wait_for_selector("#mcpApprovalNotice:not([hidden])", timeout=15000)
        assert "PC 작업 승인 대기 2건" in page.locator("#mcpApprovalNotice").inner_text()
        approval_reads = [item for item in server.state.requests
                          if item == ("GET", "/api/account/mcp/approvals")]
        assert approval_reads == []
        page.locator("#mcpApprovalNoticeOpen").click()
        page.wait_for_selector("#advancedSettingsView:not([hidden])", timeout=15000)
        page.wait_for_selector("#mcpGatewayApprovals .mcp-settings-approval", timeout=10000)
        approve = page.locator("#mcpGatewayApprovals .mcp-settings-approval button").filter(has_text="승인").first
        approve.click()
        page.wait_for_selector("#mcpApprovalNotice", state="hidden", timeout=10000)
        browser.close()


def test_waiting_history_row_is_marked_and_opens_the_approval(server):
    row = {"id": "chat_" + "e" * 32, "title": "외부 AI PC 작업: 외부 AI 도구 요청: 저장",
           "pinned": False, "created_at": "2026-12-23T09:00:00Z",
           "updated_at": "2026-12-23T09:00:00Z", "pending_approval_id": APPROVAL_ID}
    server.state = _State(pending_count=1, pending_id=APPROVAL_ID, tool_rows=[row], has_tool=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.route("https://**/*", lambda route: route.abort())
        page.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html",
                  wait_until="load", timeout=45000)
        page.wait_for_selector("#historyList details.history-tool-requests", timeout=15000)
        summary = page.locator("#historyList details.history-tool-requests > summary")
        assert "외부 AI 작업 기록" in summary.inner_text()
        summary.click()
        page.wait_for_selector("#historyList details.history-tool-requests .history-item", timeout=10000)
        item = page.locator("#historyList details.history-tool-requests .history-item").first
        badge = page.locator("#historyList details.history-tool-requests .history-approval-badge").first
        assert "승인 대기" in badge.inner_text()
        assert badge.evaluate("(node) => node.tagName") == "BUTTON"
        item.click()
        page.wait_for_timeout(600)
        assert page.locator("#advancedSettingsView").is_hidden()
        badge.click()
        page.wait_for_selector("#advancedSettingsView:not([hidden])", timeout=15000)
        page.wait_for_selector("#mcpGatewayApprovals .mcp-settings-approval", timeout=10000)
        browser.close()


CONTRAST_JS = r"""() => {
  const parse = (s) => {
    const m = String(s || "").match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[,\s\/]+/).filter(Boolean).map(Number);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  };
  const over = (top, bottom) => ({
    r: top.r * top.a + bottom.r * (1 - top.a),
    g: top.g * top.a + bottom.g * (1 - top.a),
    b: top.b * top.a + bottom.b * (1 - top.a), a: 1,
  });
  const background = (el) => {
    const layers = [];
    let node = el;
    while (node) {
      const c = parse(getComputedStyle(node).backgroundColor);
      if (c && c.a > 0) layers.push(c);
      node = node.parentElement;
    }
    let result = { r: 255, g: 255, b: 255, a: 1 };
    for (const layer of layers.reverse()) result = over(layer, result);
    return result;
  };
  const lum = (c) => {
    const f = (v) => { const x = v / 255; return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const badge = document.querySelector("#historyList details.history-tool-requests .history-approval-badge");
  if (!badge) return null;
  const fg = parse(getComputedStyle(badge).color);
  const bg = background(badge);
  const composed = fg.a < 1 ? over(fg, bg) : fg;
  const l1 = lum(composed), l2 = lum(bg);
  return { ratio: (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05),
    color: getComputedStyle(badge).color };
}"""


def test_pending_badge_keeps_aa_contrast_in_every_theme(server):
    row = {"id": "chat_" + "e" * 32, "title": "외부 AI PC 작업: 외부 AI 도구 요청: 저장",
           "pinned": False, "created_at": "2026-12-23T09:00:00Z",
           "updated_at": "2026-12-23T09:00:00Z", "pending_approval_id": APPROVAL_ID}
    server.state = _State(pending_count=1, pending_id=APPROVAL_ID, tool_rows=[row], has_tool=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for theme in ("light", "dark", "padiem-glass", "cinematic", "padiem-home"):
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.route("https://**/*", lambda route: route.abort())
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html?theme={theme}",
                      wait_until="load", timeout=45000)
            page.wait_for_selector("#historyList details.history-tool-requests", timeout=15000)
            page.locator("#historyList details.history-tool-requests > summary").click()
            page.wait_for_selector("#historyList .history-approval-badge", timeout=10000)
            measured = page.evaluate(CONTRAST_JS)
            assert measured and measured["ratio"] >= 4.5, (theme, measured)
            page.close()
        browser.close()


def test_approval_notice_keeps_layout_and_does_not_overlap_controls(server):
    def composer_top(page):
        return page.evaluate("() => document.getElementById('composerForm').getBoundingClientRect().top")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width, height in ((1440, 900), (390, 844)):
            server.state = _State(pending_count=0)
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route("https://**/*", lambda route: route.abort())
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html",
                      wait_until="load", timeout=45000)
            page.wait_for_selector("#composerForm", timeout=15000)
            without = composer_top(page)
            page.close()

            server.state = _State(pending_count=1, pending_id=APPROVAL_ID)
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route("https://**/*", lambda route: route.abort())
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html",
                      wait_until="load", timeout=45000)
            page.wait_for_selector("#mcpApprovalNotice:not([hidden])", timeout=15000)
            page.wait_for_selector("#composerForm", timeout=15000)
            with_notice = composer_top(page)
            assert with_notice == without, (width, without, with_notice)
            result = page.evaluate("""() => {
              const notice = document.getElementById('mcpApprovalNotice');
              const button = document.getElementById('mcpApprovalNoticeOpen');
              const rect = (id) => {
                const el = document.getElementById(id);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return { left: r.left, right: r.right, top: r.top, bottom: r.bottom,
                  width: r.width, height: r.height };
              };
              const overlap = (a, b) => Boolean(a && b && a.width > 0 && b.width > 0
                && a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top);
              const noticeRect = notice.getBoundingClientRect();
              const hits = {
                menu: overlap(noticeRect, rect('mobileMenu')),
                greeting: overlap(noticeRect, rect('emptyState') && document.querySelector('#emptyState h1').getBoundingClientRect()),
                composer: overlap(noticeRect, rect('composerForm')),
              };
              const style = getComputedStyle(button);
              return {
                hits, children: notice.children.length,
                noticeBackground: getComputedStyle(notice).backgroundColor,
                buttonBackground: style.backgroundColor, buttonBorder: style.borderTopWidth,
                scrollHeight: document.documentElement.scrollHeight, innerHeight: window.innerHeight,
                notice: rect('mcpApprovalNotice'),
              };
            }""")
            assert not any(result["hits"].values()), (width, result)
            assert result["children"] == 1, result
            assert result["buttonBackground"] in ("rgba(0, 0, 0, 0)", "transparent"), result
            assert result["buttonBorder"] == "0px", result
            assert result["scrollHeight"] <= result["innerHeight"] + 1, (width, result)

            feedback = page.evaluate("""() => {
              const feedback = document.getElementById('feedbackNotice');
              feedback.hidden = false;
              window.dispatchEvent(new Event('resize'));
              const notice = document.getElementById('mcpApprovalNotice');
              const a = notice.getBoundingClientRect(), b = feedback.getBoundingClientRect();
              return { noticeTop: a.top, feedbackBottom: b.bottom, overlap: a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top };
            }""")
            assert feedback["overlap"] is False, (width, feedback)
            assert feedback["noticeTop"] >= feedback["feedbackBottom"], (width, feedback)
            page.close()
        browser.close()


def test_approval_cards_cover_save_attachment_edit_move_and_unknown_tools(server):
    base = dict(APPROVAL)
    variants = [
        {**base, "id": "mcpa_" + "1" * 32, "tool_name": "pc_write_attachment",
         "arguments": {"path": "C:/업무/첨부.pdf", "chat_attachment_id": "file_" + "f" * 32},
         "attachment_size": 2048},
        {**base, "id": "mcpa_" + "2" * 32, "tool_name": "pc_move",
         "arguments": {"path": "C:/업무/원본.txt", "destination": "C:/업무/옮김.txt"}},
        {**base, "id": "mcpa_" + "3" * 32, "tool_name": "pc_edit",
         "arguments": {"path": "C:/업무/메모.txt", "old_text": "old", "new_text": "가나다"}},
        {**base, "id": "mcpa_" + "4" * 32, "tool_name": "pc_write",
         "arguments": {"path": "C:/업무/큰.txt", "content": "a" * 2048}},
        {**base, "id": "mcpa_" + "5" * 32, "tool_name": "pc_mystery",
         "arguments": {"path": "C:/업무/기타.txt"}},
    ]
    expected = {
        variants[0]["id"]: ("첨부 저장", "같은 이름이 있으면 백업하고 바꿉니다", "2.0KB", True, False),
        variants[1]["id"]: ("옮기기", "C:/업무/원본.txt", "C:/업무/옮김.txt", False, True),
        variants[2]["id"]: ("내용 고치기", "바꿀 글 크기", "9B", False, False),
        variants[3]["id"]: ("파일 저장", "새로 만들거나 덮어쓰기", "2.0KB", False, False),
        variants[4]["id"]: ("pc_mystery", "C:/업무/기타.txt", None, False, False),
    }
    server.state = _State(approvals=variants)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for approval in variants:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.route("https://**/*", lambda route: route.abort())
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html?approval_id={approval['id']}",
                      wait_until="load", timeout=45000)
            page.wait_for_selector("#mcpGatewayApprovals .mcp-settings-approval", timeout=15000)
            card = page.locator(f"#mcpGatewayApprovals .mcp-settings-approval[data-approval-id=\"{approval['id']}\"]")
            text = card.inner_text()
            tool_name, second, third, allowed_size, forbidden_size = expected[approval["id"]]
            assert tool_name in text, (approval["tool_name"], text)
            assert second in text, (approval["tool_name"], text)
            if third:
                assert third in text, (approval["tool_name"], text)
            if approval["tool_name"] == "pc_move":
                assert "저장 방식" not in text and "크기" not in text, text
                assert "bytes" not in text
            if forbidden_size:
                assert "4.0KB" not in text and "바이트" not in text
            if approval["tool_name"] == "pc_edit":
                assert "바꿀 글 크기" in text and "저장 방식" not in text
            if approval["tool_name"] == "pc_mystery":
                assert "파일 저장" not in text
            assert "bytes" not in text
            page.close()
        browser.close()
