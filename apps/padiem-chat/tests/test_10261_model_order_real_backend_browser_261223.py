"""#10261 Browser: the admin order screen opened on the real model server's answers.

The screen is served from the shipped static files, and every model-order and
registry call it makes is answered by the real Chat admin relay talking to the
real model server app on a temporary local port (temporary synthetic registry,
synthetic proof secret). No hand-written order JSON is served to the page.

Flow: the page shows the stored order the server answered; a "잠시 끄기" save
persists on the real server; a second window's save makes the stale page's next
save fail with the real 409, and its reload shows the newer version.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import pytest

from _support import model_order_browser as browser
from _support.model_order_real_backend import (
    ALPHA,
    BETA,
    GAMMA,
    ChatAdminApp,
    PlatformServer,
    expect_status,
)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")

ORDER_API = "/api/admin/model-admin/model-order"
REVERT_API = ORDER_API + "/revert"
REGISTRY_API = "/api/admin/model-admin/registry"


def _grade(order, disabled=(), image_order=()):
    return {"order": list(order), "disabled": list(disabled), "image_order": list(image_order)}


class RealOrderRelay:
    """Forward the order and registry calls to the real Chat app; keep the rest."""

    def __init__(self, chat: ChatAdminApp, fixture: browser.Fixture):
        self.chat = chat
        self.fixture = fixture
        self.order_get_count = 0
        self.order_posts: list[dict] = []
        self.registry_get_count = 0

    def __call__(self, route):
        path = urlsplit(route.request.url).path
        method = route.request.method
        real = path == REGISTRY_API or path == ORDER_API or path.startswith(ORDER_API + "/")
        if not real:
            return self.fixture.handle(route)
        raw = route.request.post_data_buffer
        body = json.loads(raw.decode("utf-8")) if raw else None
        response = self.chat.call(method, path, body)
        if path == ORDER_API and method == "GET":
            self.order_get_count += 1
        if path == ORDER_API and method == "POST":
            self.order_posts.append(body)
        if path == REGISTRY_API and method == "GET":
            self.registry_get_count += 1
        route.fulfill(status=response.status_code, content_type="application/json", body=response.content)


@pytest.fixture(scope="module")
def model_backend(tmp_path_factory):
    work = tmp_path_factory.mktemp("model-order-real-browser")
    server = PlatformServer(work).start()
    try:
        yield server, ChatAdminApp(server.base)
    finally:
        server.stop()


@pytest.fixture(scope="module", autouse=True)
def _static_site():
    browser.start_server()
    yield
    browser.stop_server()


def test_order_screen_reads_saves_and_sees_the_real_conflict(model_backend):
    server, chat = model_backend
    seeded = chat.call("POST", ORDER_API, {
        "expected_version": 0,
        "grades": {"free": _grade([BETA, ALPHA], image_order=[GAMMA])},
    })
    expect_status(seeded, 200, server, what="Chat admin POST model-order (seed)")
    assert seeded.json()["version"] == 1

    fixture = browser.Fixture()
    relay = RealOrderRelay(chat, fixture)
    with sync_playwright() as pw:
        pw_browser = pw.chromium.launch(headless=True)
        try:
            ctx = pw_browser.new_context(viewport={"width": 1280, "height": 1000},
                                         locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            page.add_init_script("window.confirm = () => true;")
            page.route(re.compile(r".*/api/.*$"), relay)
            page.goto(browser._SERVER.base + "/admin-models.html", wait_until="domcontentloaded")
            page.locator(".model-order-grade").first.wait_for(state="visible", timeout=15000)

            # the screen shows what the real server answered (version and order)
            assert relay.order_get_count >= 1
            assert relay.registry_get_count >= 1
            assert browser._order_codes(page, "free") == [BETA, ALPHA]
            assert "버전 1" in page.locator("#modelOrderStatus").inner_text()
            assert "불러오지 못했습니다" not in page.locator("#modelOrderNotice").inner_text()

            # save through the screen: temporarily disable beta
            browser._item(page, "free", BETA).get_by_role("button", name="모델 베타 잠시 끄기").click()
            browser._click_and_confirm(page, "#modelOrderSaveBtn")
            page.wait_for_timeout(400)
            assert "저장했습니다. 다음 질문부터 바로 적용됩니다" in page.locator("#modelOrderNotice").inner_text()
            stored = chat.call("GET", ORDER_API).json()
            assert stored["version"] == 2
            assert stored["effective"]["free"]["order"] == [ALPHA]
            assert stored["stored"]["free"]["disabled"] == [BETA]
            assert relay.order_posts[-1]["expected_version"] == 1
            assert relay.order_posts[-1]["grades"]["free"]["disabled"] == [BETA]

            # another window saves first; this stale page's save gets the real 409
            other = chat.call("POST", ORDER_API, {
                "expected_version": 2,
                "grades": {"free": _grade([BETA, ALPHA], image_order=[GAMMA])},
            })
            expect_status(other, 200, server, what="Chat admin POST model-order (another window)")
            assert other.json()["version"] == 3
            browser._item(page, "free", BETA).get_by_role("button", name="모델 베타 켜기").click()
            browser._click_and_confirm(page, "#modelOrderSaveBtn")
            page.wait_for_timeout(400)
            notice = page.locator("#modelOrderNotice").inner_text()
            assert "그사이 순서가 바뀌었습니다. 새로 불러온 뒤 다시 바꿔 주세요" in notice
            assert chat.call("GET", ORDER_API).json()["version"] == 3

            # reload shows the newer real version and its order
            page.locator('#modelOrderNotice button[data-action="reload"]').click()
            page.wait_for_timeout(600)
            assert "버전 3" in page.locator("#modelOrderStatus").inner_text()
            assert browser._order_codes(page, "free") == [BETA, ALPHA]
            ctx.close()
        finally:
            pw_browser.close()
