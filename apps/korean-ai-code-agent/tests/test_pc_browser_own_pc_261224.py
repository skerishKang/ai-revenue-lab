"""The PC browser opens, reads and clicks pages this PC serves, and public pages never lead there."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

from kagent import pc_browser_child
from kagent.pc_browser_tools import (
    BROWSER_ACT_TOOL_ID, BROWSER_OPEN_TOOL_ID, BROWSER_READ_TOOL_ID, BROWSER_SCREENSHOT_TOOL_ID,
    PcBrowserError, PcBrowserSession, _mcp_command, validate_arguments,
)

OWN = "http://127.0.0.1:9082/docs"
PUBLIC = "https://example.com/"


@pytest.fixture(autouse=True)
def private_folders(tmp_path, monkeypatch):
    """Never the browser folders of a connector installed on this machine."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


class Browser:
    """A browser whose page has one link and which lands where the test says."""

    def __init__(self, *, link="/next", lands=None):
        self.link, self.lands = link, dict(lands or {})
        self.url, self.calls = "", []

    def call_tool(self, name, arguments=None):
        self.calls.append(name)
        if name == "browser_navigate":
            self.url = self.lands.get("open", arguments["url"])
        elif name == "browser_click":
            self.url = self.lands["click"]
        return {"content": [{"type": "text", "text":
            f'- Page URL: {self.url}\n- Page Title: Docs\n- link "Next" [ref=e2]:\n  - /url: {self.link}\n'}]}

    def close(self):
        pass


@pytest.mark.parametrize("url", [OWN, "http://localhost:3000/", "https://[::1]:8443/"])
def test_own_pc_page_opens_and_reads(url):
    assert validate_arguments(BROWSER_OPEN_TOOL_ID, {"url": url}) == {"url": url}
    session = PcBrowserSession(Browser())
    assert session.open(url)["url"] == url
    assert session.read()["url"] == url


@pytest.mark.parametrize("lands", ["http://127.0.0.1:9082/next", "http://localhost:3000/", PUBLIC])
def test_a_page_on_this_pc_may_lead_to_this_pc_or_a_public_page(lands):
    session = PcBrowserSession(Browser(link=lands, lands={"click": lands}))
    session.open(OWN)
    assert session.act(action="click", name="Next")["url"] == lands


@pytest.mark.parametrize("link", [OWN, "http://localhost/", "http://[::1]/", "http://127.1/", "//127.0.0.1:9082/"])
def test_a_public_page_link_into_this_pc_is_refused_before_the_click(link):
    browser = Browser(link=link, lands={"click": OWN})
    session = PcBrowserSession(browser)
    session.open(PUBLIC)
    with pytest.raises(PcBrowserError) as error:
        session.act(action="click", name="Next")
    assert error.value.code == "browser_url_rejected"
    assert "browser_click" not in browser.calls


def test_a_public_page_cannot_redirect_or_script_its_way_into_this_pc():
    session = PcBrowserSession(Browser(lands={"open": OWN}))
    with pytest.raises(PcBrowserError) as opened:
        session.open(PUBLIC)
    assert opened.value.code == "browser_url_rejected"
    with pytest.raises(PcBrowserError):  # The page it reached stays unreadable afterwards.
        session.read()
    scripted = PcBrowserSession(Browser(lands={"click": OWN}))
    scripted.open(PUBLIC)
    with pytest.raises(PcBrowserError):
        scripted.act(action="click", name="Next")
    with pytest.raises(PcBrowserError):
        scripted.read()


def test_leaving_this_pc_for_a_public_page_closes_the_way_back():
    browser = Browser(link=PUBLIC, lands={"click": PUBLIC})
    session = PcBrowserSession(browser)
    session.open(OWN)
    session.act(action="click", name="Next")
    browser.link = OWN
    with pytest.raises(PcBrowserError):
        session.act(action="click", name="Next")


@pytest.mark.parametrize("browser", [
    Browser(lands={"open": "http://192.168.0.1/"}), Browser(link="http://192.168.0.1/", lands={"click": OWN}),
    Browser(link="file:///C:/x.html", lands={"click": OWN}),
])
def test_a_page_on_this_pc_cannot_lead_to_another_computer(browser):
    # Its own code: ``browser_url_rejected`` here means "connector too old" to the server.
    answer = pc_browser_child.run({"tool_id": BROWSER_ACT_TOOL_ID, "url": OWN,
        "arguments": {"action": "click", "name": "Next"}}, session=PcBrowserSession(browser))
    assert answer["ok"] == "false" and answer["code"] == "browser_landing_rejected"
    assert "browser_click" not in browser.calls


# ------------------------------------------------------------- a real browser
class _Pages(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/second")
            self.end_headers()
            return
        body = {
            "/docs": "<title>내 문서</title><h1>내 PC 문서</h1><p>로컬 본문입니다.</p>"
                     "<a href='/second'>다음 장</a><button onclick=\"document.title='눌림'\">눌러 보기</button>",
            "/second": "<title>둘째 장</title><h1>둘째</h1><p>이어지는 본문</p>",
        }.get(self.path, "").encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_real_browser_opens_reads_captures_and_clicks_a_local_server():
    try:
        _mcp_command()
    except PcBrowserError as exc:
        pytest.skip(f"no real browser here: {exc.code}")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def step(tool_id, arguments=None, url=None):
        # One browser process per step, exactly as the PC runs them.
        request = {"tool_id": tool_id, "arguments": arguments or {}}
        answer = pc_browser_child.run({**request, **({"url": url} if url else {})})
        assert answer["ok"] == "true", answer
        return answer["result"]

    try:
        opened = step(BROWSER_OPEN_TOOL_ID, {"url": base + "/docs"})
        assert (opened["url"], opened["title"]) == (base + "/docs", "내 문서")
        read = step(BROWSER_READ_TOOL_ID, url=base + "/docs")
        assert "로컬 본문입니다." in read["text"]
        assert read["links"] == [{"name": "다음 장", "url": "/second"}]
        assert step(BROWSER_SCREENSHOT_TOOL_ID, url=base + "/docs")["capture"]["bytes"] > 0
        pressed = step(BROWSER_ACT_TOOL_ID, {"action": "click", "name": "눌러 보기"}, base + "/docs")
        assert pressed["title"] == "눌림"
        moved = step(BROWSER_ACT_TOOL_ID, {"action": "click", "name": "다음 장"}, base + "/docs")
        assert (moved["url"], moved["title"]) == (base + "/second", "둘째 장")
        assert step(BROWSER_OPEN_TOOL_ID, {"url": base + "/moved"})["url"] == base + "/second"
        assert step(BROWSER_OPEN_TOOL_ID, {"url": f"http://localhost:{server.server_port}/docs"})["title"] == "내 문서"
    finally:
        server.shutdown()
        server.server_close()
