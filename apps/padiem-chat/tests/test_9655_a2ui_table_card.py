"""#9655 table card: Table 요소가 렌더러·두 경로에서 표로 그려진다.

표 카드(Table)를 메일 카드와 같은 방식으로 확인한다. 렌더러가 머리줄·행을
그리고 칸 안 HTML·링크·스크립트를 글자로만 보여 주는지, 행·열·칸 길이 상한을
넘으면 카드를 그리지 않고 글 답만 남는지, chat_routes와 orchestration_routes
두 경로 모두 MAIL_CARD_GUIDE(표 안내 포함)를 싣는지, 다섯 테마 1440·390에서
문서가 넘치지 않는지를 본다. 모델은 부르지 않는다.
"""
from __future__ import annotations

import copy
import http.server
import json
import threading
from pathlib import Path

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

HERE = Path(__file__).resolve().parent
SITE = HERE.parent / "static"
WAIT_MS = 10000
THEMES = ["padiem-glass", "light", "dark", "cinematic", "padiem-home"]


def table_surface(columns, rows, data=None):
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "table_card",
            "catalogId": "padiem-chat-v1",
            "components": [
                {"id": "root", "component": "Card", "child": "box"},
                {"id": "box", "component": "Column", "children": ["cmp_table", "actions"]},
                {"id": "cmp_table", "component": "Table", "columns": columns, "rows": rows},
                {"id": "actions", "component": "Row", "children": ["copy_button"], "justify": "end"},
                {"id": "copy_label", "component": "Text", "text": "복사"},
                {"id": "copy_button", "component": "Button", "child": "copy_label",
                 "action": {"functionCall": {"@call": "copyText", "args": {"target": "cmp_table"}}}},
            ],
            "dataModel": data or {},
        },
    }]


def sample_table():
    return table_surface(
        ["항목", "1월", "2월"],
        [["음악 스트리밍", "10,900", "10,900"],
         ["동영상 구독", "13,900", "13,900"],
         ["최종합계", "74,400", "74,400"]],
    )


BLANK_PAGE = (
    '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
    '<link rel="stylesheet" href="./a2ui-surface.css"></head>'
    '<body><div id="host"></div><script src="./a2ui-renderer.js"></script></body></html>'
)
DRAW = """([messages, strict]) => {
  const host = document.getElementById("host");
  host.replaceChildren();
  window.__copied = [];
  window.__downloaded = [];
  const result = PadiemA2ui.render(host, messages, {
    strict,
    copyText: (text) => { window.__copied.push(text); return true; },
    downloadCsv: (rows, index) => { window.__downloaded.push({ rows, index }); },
  });
  return {
    ok: result.ok,
    surfaces: result.surfaces,
    errors: result.errors.map((item) => item.code),
    text: host.textContent,
    tableText: (host.querySelector(".a2ui-table") || {}).textContent || "",
    buttons: Array.from(host.querySelectorAll("button")).map((node) => node.textContent),
    links: host.querySelectorAll("a").length,
    scripts: host.querySelectorAll("script").length,
  };
}"""


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def base():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{web.server_address[1]}"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


@pytest.fixture(autouse=True)
def _close_contexts_after_each_test(browser):
    yield
    for context in list(browser.contexts):
        context.close()


def _open(browser, base, width=1440, height=900):
    context = browser.new_context(viewport={"width": width, "height": height})
    context.set_default_timeout(WAIT_MS)
    context.route("**/a2ui-blank.html", lambda route: route.fulfill(
        status=200, content_type="text/html; charset=utf-8", body=BLANK_PAGE))
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base}/a2ui-blank.html")
    page.wait_for_function("window.PadiemA2ui !== undefined")
    page.errors = errors
    return page


def _draw(page, messages, strict=False):
    return page.evaluate(DRAW, [messages, strict])


# ---- 렌더러: Table 허용·그리기 ---------------------------------------------


@requires_browser
def test_table_draws_header_and_rows(browser, base):
    page = _open(browser, base)
    result = _draw(page, sample_table())
    assert result["ok"] is True and result["errors"] == []
    assert result["surfaces"] == ["table_card"]
    for value in ("항목", "1월", "음악 스트리밍", "10,900", "최종합계", "74,400"):
        assert value in result["tableText"]
    assert page.locator("#host th").count() == 3
    assert page.locator("#host tbody tr").count() == 3
    assert result["buttons"] == ["CSV 다운로드", "복사"]
    assert page.locator("#host .rich-table-download").inner_text() == "CSV 다운로드"
    assert page.locator("#host .rich-table-actions").count() == 1
    assert page.locator("#host .a2ui-button").inner_text() == "복사"
    assert page.errors == []


@requires_browser
def test_table_copy_button_copies_the_table_text(browser, base):
    page = _open(browser, base)
    _draw(page, sample_table())
    page.locator("#host .a2ui-button").click()
    page.wait_for_function("window.__copied.length === 1")
    copied = page.evaluate("window.__copied[0]")
    assert "항목 | 1월 | 2월" in copied
    assert "음악 스트리밍 | 10,900 | 10,900" in copied
    assert "최종합계 | 74,400 | 74,400" in copied
    assert page.locator("#host .a2ui-button").inner_text() == "복사됨"
    page.wait_for_function("document.querySelector('#host .a2ui-button').textContent === '복사'")


@requires_browser
def test_table_csv_button_hands_the_same_rows_to_the_downloader(browser, base):
    page = _open(browser, base)
    result = _draw(page, sample_table())
    assert result["ok"] is True and result["errors"] == []
    page.locator("#host .rich-table-download").click()
    downloaded = page.evaluate("window.__downloaded")
    assert downloaded == [{
        "rows": [
            ["항목", "1월", "2월"],
            ["음악 스트리밍", "10,900", "10,900"],
            ["동영상 구독", "13,900", "13,900"],
            ["최종합계", "74,400", "74,400"],
        ],
        "index": 0,
    }]


@requires_browser
def test_table_cells_with_numbers_and_paths(browser, base):
    messages = table_surface(
        ["항목", "값"],
        [["수량", 3], ["가격", {"@path": "/price"}], ["켜짐", True]],
        data={"price": "12,000"},
    )
    page = _open(browser, base)
    result = _draw(page, messages)
    assert result["ok"] is True and result["errors"] == []
    for value in ("3", "12,000", "true"):
        assert value in result["tableText"]


# ---- 거르기: 칸은 글자만 ----------------------------------------------------


@requires_browser
def test_table_cell_html_is_text_only(browser, base):
    messages = sample_table()
    messages[0]["createSurface"]["components"][2]["rows"][0][0] = "<b>굵게</b><script>alert(1)</script>"
    messages[0]["createSurface"]["components"][2]["rows"][0][1] = '<a href="https://evil.example">링크</a>'
    page = _open(browser, base)
    result = _draw(page, messages, strict=True)
    assert result["ok"] is True
    assert result["links"] == 0 and result["scripts"] == 0
    assert "<b>굵게</b>" in result["tableText"]
    assert "<script>" in result["tableText"]
    assert "evil.example" in result["tableText"]
    assert page.locator("#host b").count() == 0
    assert page.errors == []


@requires_browser
def test_table_cell_object_is_rejected(browser, base):
    messages = sample_table()
    messages[0]["createSurface"]["components"][2]["rows"][0][0] = {"html": "<b>x</b>"}
    page = _open(browser, base)
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert "TABLE_CELL" in result["errors"]


# ---- 상한 -------------------------------------------------------------------


@requires_browser
@pytest.mark.parametrize("columns,rows,path,code", [
    (["a"] * 9, [["1"] * 9], None, "TABLE_COLS"),
    (["a", "b"], [["1", "2"]] * 51, None, "TABLE_ROWS"),
    (["a", "b"], [["1"]], None, "TABLE_ROW_WIDTH"),
    (["a", "b"], [["1", "2", "3"]], None, "TABLE_ROW_WIDTH"),
    (["a", "b"], [], None, "TABLE_ROWS"),
    ([], [], None, "TABLE_COLS"),
    (["a"], [["x" * 2001]], None, "TABLE_CELL_TOO_LONG"),
    (["x" * 2001], [["1"]], None, "TABLE_CELL_TOO_LONG"),
])
def test_table_limits_reject_the_card(browser, base, columns, rows, path, code):
    page = _open(browser, base)
    result = _draw(page, table_surface(columns, rows), strict=True)
    assert result["ok"] is False
    assert code in result["errors"]
    assert page.locator("#host .a2ui-table").count() == 0


@requires_browser
def test_table_at_the_limit_still_draws(browser, base):
    page = _open(browser, base)
    messages = table_surface(["c"] * 8, [["v" * 2000] + ["x"] * 7])
    result = _draw(page, messages)
    assert result["ok"] is True and result["errors"] == []


# ---- 형식 틀림 시 카드 없음(글 답만) ---------------------------------------


@requires_browser
def test_table_bad_shape_draws_nothing(browser, base):
    messages = sample_table()
    table = messages[0]["createSurface"]["components"][2]
    del table["rows"]
    page = _open(browser, base)
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert "TABLE_SHAPE" in result["errors"]
    assert page.locator("#host .a2ui-card").count() == 0


# ---- 너비: 1440·390, 다섯 테마 ----------------------------------------------


@requires_browser
@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("theme", THEMES)
def test_table_card_fits_without_document_overflow(browser, base, width, theme):
    page = _open(browser, base, width=width)
    # 테마는 Chat 셸의 data-theme 속성이 정한다. 표면 CSS는 토큰만 읽으므로
    # 여기서도 같은 속성을 달아 다섯 테마 모두에서 넘치지 않는지 본다.
    page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
    assert _draw(page, sample_table())["ok"] is True
    box = page.locator("#host .a2ui-card").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.errors == []


@requires_browser
@pytest.mark.parametrize("width", [1440, 390])
def test_wide_table_scrolls_inside_the_card_only(browser, base, width):
    messages = table_surface(
        ["항목", "열1", "열2", "열3", "열4", "열5", "열6", "열7"],
        [["긴 항목 이름입니다 이 표는 카드 안에서만 가로로 밀립니다", "aaaaaaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbbbbbb", "cccccccccccccccccccc", "dddddddddddddddddddd", "eeeeeeeeeeeeeeeeeeee", "ffffffffffffffffffff", "gggggggggggggggggggg"]],
    )
    page = _open(browser, base, width=width)
    assert _draw(page, messages)["ok"] is True
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    box = page.locator("#host .a2ui-card").bounding_box()
    assert box["x"] + box["width"] <= width


# ---- 모델 지시문: 표 안내가 메일 안내와 함께 있다 ----------------------------


def test_guide_includes_the_table_card_in_the_same_shape_rule():
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    assert "비교·표 질문" in MAIL_CARD_GUIDE
    assert '"component": "Table"' in MAIL_CARD_GUIDE
    assert "Table 카드 블록을 하나만 내세요" in MAIL_CARD_GUIDE
    blocks = MAIL_CARD_GUIDE.split("```a2ui\n")[1:]
    assert len(blocks) == 4


def test_guide_table_example_parses_and_draws():
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    block = MAIL_CARD_GUIDE.split("```a2ui\n")[2].rsplit("\n```", 1)[0]
    message = json.loads(block)
    surface = message["createSurface"]
    assert message["version"] == "1.0"
    by_id = {c["id"]: c for c in surface["components"]}
    assert by_id["cmp_table"]["component"] == "Table"
    assert by_id["cmp_table"]["columns"] == ["항목", "값"]
    assert by_id["copy_button"]["action"]["functionCall"]["args"] == {"target": "cmp_table"}


# ---- 두 경로: chat_routes · orchestration_routes (동작 확인) -------------------
# 소스를 읽는 대신 두 경로를 실제로 구동해 합쳐진 시스템 문맥을 본다.
# chat 경로는 인메모리 전송으로, orchestration 경로는 기록용 브리지로 확인한다.


def _run_in_thread(factory):
    import asyncio as _asyncio
    import threading

    outcome: dict = {}

    def target():
        try:
            outcome["value"] = _asyncio.run(factory())
        except BaseException as exc:  # noqa: BLE001 - re-raised on the test thread
            outcome["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    thread.join(timeout=120)
    assert not thread.is_alive()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


async def _chat_route_systems(monkeypatch, *, declared):
    import httpx
    from app import chat_routes
    from app.auto_grounding import AutoGroundingService
    from app.config import Settings
    from app.evidence import Evidence
    from app.grounding import GroundedChatService
    from app.main import create_app
    import app.model_policy as model_policy_module
    from app.model_policy import DEFAULT_B14_MODEL_ID

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)
    monkeypatch.setattr(
        model_policy_module, "EXECUTABLE_B14_MODEL_IDS",
        frozenset({DEFAULT_B14_MODEL_ID}))
    monkeypatch.delenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", raising=False)

    class _Provider:
        async def search(self, query: str, limit: int = 5):
            return [
                Evidence(
                    id=f"auto_{index}", title=f"Verified source {index}",
                    url=f"https://example.com/source/{index}",
                    snippet=f"Verified current fact {index}",
                    retrieved_at="2026-09-01T00:00:00Z", provider="test",
                    source_type="search",
                )
                for index in range(1, limit + 1)
            ]

        async def fetch(self, url: str):
            raise AssertionError("an automatic simple search must not fetch pages")

    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "답변입니다."}}],
            "business14": {
                "request_id": "b14req_table_guide",
                "route_mode": "manual",
                "selected_model": DEFAULT_B14_MODEL_ID,
                "selected_provider": "Poolside",
            },
        })

    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example",
                 web_provider="mock"),
        transport=httpx.MockTransport(b14_handler),
    )
    app.state.grounded_chat = GroundedChatService(app.state.b14_client, _Provider())
    app.state.auto_grounding = AutoGroundingService(_Provider())
    payload = {"messages": [{"role": "user", "content": "표로 비교해줘"}]}
    if declared:
        payload["a2ui_cards"] = True

    async def run():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test") as client:
            response = await client.post("/api/chat", json=payload)
        assert response.status_code == 200, response.text
        systems = []
        for item in seen:
            systems += [m["content"] for m in item["messages"]
                        if m.get("role") == "system"]
        return systems

    return await run()


def test_chat_route_carries_the_guide_when_declared(monkeypatch):
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    on = _run_in_thread(lambda: _chat_route_systems(monkeypatch, declared=True))
    assert on and all(system.count(MAIL_CARD_GUIDE) == 1 for system in on)
    off = _run_in_thread(lambda: _chat_route_systems(monkeypatch, declared=False))
    assert off and all(MAIL_CARD_GUIDE not in system for system in off)


async def _orchestration_route_systems(monkeypatch, *, declared):
    from types import SimpleNamespace

    from starlette.requests import Request

    from app import orchestration_routes as routes
    import app.chat_pc_drive as drive

    class _Bridge:
        ready = True

        def __init__(self):
            self.started = []

        async def start(self, **kwargs):
            self.started.append(kwargs)
            return SimpleNamespace(
                answer="오케스트레이션 답변",
                orchestration={"events": [], "answer": "오케스트레이션 답변"},
                decision_status=None,
                conversation_id="chat_" + "1" * 32,
                user_text=kwargs.get("user_text"),
            )

    bridge = _Bridge()
    monkeypatch.setattr(
        routes, "_bridge", lambda request: request.app.state.orchestration_bridge)
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        routes, "current_user_id", lambda request: "usr_" + "7" * 32)

    async def _no_pc_context(request, *, uid, requested_device_id=None, user_text=None):
        return None

    monkeypatch.setattr(drive, "resolve_chat_pc_stream_context", _no_pc_context)
    monkeypatch.delenv("PADIEM_CHAT_A2UI_CARDS_ENABLED", raising=False)
    body = {"messages": [{"role": "user", "content": "표로 비교해줘"}],
            "tier": "free"}
    if declared:
        body["a2ui_cards"] = True
    request = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration",
        "headers": [(b"content-type", b"application/json")],
    })
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=bridge,
        orchestration_stream_enabled=False,
        orchestration_stream_users=frozenset(),
        model_first_enabled=False,
        history_store=None,
        usage_gate_enforced=False,
        settings=SimpleNamespace(runtime_mode="mock"),
    ))
    request._body = json.dumps(body).encode("utf-8")
    response = await routes.api_orchestration(request)
    assert response.status_code == 200
    assert bridge.started, "the direct orchestration lane must reach the bridge"
    context = bridge.started[0].get("additional_system_context") or ""
    return [context]


def test_orchestration_route_carries_the_guide_when_declared(monkeypatch):
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    on = _run_in_thread(lambda: _orchestration_route_systems(monkeypatch, declared=True))
    assert on and all(system.count(MAIL_CARD_GUIDE) == 1 for system in on)
    off = _run_in_thread(lambda: _orchestration_route_systems(monkeypatch, declared=False))
    assert off and all(MAIL_CARD_GUIDE not in system for system in off)
