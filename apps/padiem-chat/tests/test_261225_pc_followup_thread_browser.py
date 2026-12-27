"""PC 일을 한 대화에서 이어 묻고, 닫았다 열고, 다시 물어도 질문과 답이 모두 화면에 있다.

시작 주소가 모든 질문을 채팅 길로 넘긴 뒤로, PC 일이 있는 대화를 이어 묻기부터 다시 열기까지
밟는 화면 시험이 없었다. 실제 서버 코드(시작 주소의 넘김, 채팅 길, PC 일 기록, 대화 저장과 읽기)와
실제 브라우저로 밟는다. 모델과 엔진, PC로 나가는 마지막 한 걸음만 대역이다.

둘째 시험은 고친 것이다. PC 일이 아직 도는 대화를 다시 열어 다른 것을 묻는 사이에 PC 결과가
오면, 그 결과가 화면에 나오지 않았다(저장은 되어 다시 열면 보였다).
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("playwright.sync_api")
import uvicorn
from playwright.sync_api import expect, sync_playwright

from _support.pc_tool_lanes import ASK, HANG, PcLanes, event, tool_call
from _support.turn_save import OWNER, chat_app
from app import conversation_routes, work_lane_handover
from app.orchestration_routes import install_orchestration_routes

SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "검증 사용자", "email": "verify@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
#: 엔진이 PC의 원문을 읽고 늦게 만든 답. 화면에는 원문이 아니라 이 답만 나온다.
RESULT = "드라이브는 둘입니다.\n- C\n- D"
STEW = ("김치찌개 끓이는 법을 세 줄로 알려줘", "1. 김치를 볶습니다.\n2. 물을 붓습니다.\n3. 끓입니다.", "김치를 볶습니다.")
NOODLE = ("그럼 거기에 라면 사리를 넣으려면 언제 넣어?", "거의 다 끓었을 때 넣으세요.", "거의 다 끓었을 때 넣으세요.")
RICE = ("밥은 몇 인분이 어울려?", "밥은 **한 사람에 한 공기**가 알맞습니다.\n\n줄여도 됩니다.",
        "밥은 한 사람에 한 공기가 알맞습니다.")
ANSWERS = {question: answer for question, answer, _first_line in (STEW, NOODLE, RICE)}
#: 붙잡아 둔 답이 먼저 내보내는 글.
FIRST_WORDS = "잠깐만요. "
#: 답을 만들어 달라고 두드리는 두 주소.
# 보내기가 채팅 스트림 직행으로 바뀌어 답을 만드는 주소는 하나만 남았다.
ANSWER_DOORS = ("/api/chat/stream",)

#: 화면의 대화를 위에서부터 (누구, 첫 줄, 보이는가)로 읽는다.
THREAD = """() => [...document.querySelectorAll('#messageList > article')].map((node) => [
  node.classList.contains('user-message') ? '나' : '답',
  (node.querySelector('.message-bubble, .assistant-content')?.innerText || '').trim().split('\\n')[0],
  !node.hidden && node.getBoundingClientRect().height > 0 && getComputedStyle(node).visibility === 'visible',
])"""


class Model:
    """PC 일을 시키는 질문에만 PC 도구를 부르고, 나머지는 글로 답한다.

    ``hold``에 적은 질문은 첫 글만 내보내고, 시험이 풀어 줄 때까지 답을 붙잡아 둔다.
    """

    def __init__(self):
        self.loop = None
        self.hold = None
        self.held = None

    async def stream_text_auto(self, messages, *, tools=(), **_options):
        self.loop = asyncio.get_running_loop()
        asked = messages[-1]["content"]
        if tools and asked == ASK:
            yield tool_call()
            return
        if asked == self.hold:
            yield event(delta_content=FIRST_WORDS)
            self.held = asyncio.Event()
            await self.held.wait()
        yield event(delta_content=ANSWERS[asked])
        yield event(done=True)

    def release(self):
        if self.held is not None:
            self.loop.call_soon_threadsafe(self.held.set)


@pytest.fixture
def live(monkeypatch):
    lanes = PcLanes(monkeypatch, script=HANG, wait=0.05)  # 명령은 나갔고, 답은 화면이 기다리는 시간보다 늦게 온다
    lanes.model = Model()
    for module in (conversation_routes, work_lane_handover):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    app = chat_app(lanes.store, lanes.model)
    install_orchestration_routes(app, lanes.bridge)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert time.monotonic() < deadline, "app server did not start"
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield SimpleNamespace(lanes=lanes, base=f"http://127.0.0.1:{port}")
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def _route(route):
    path = route.request.url.split("?")[0]
    if path.endswith("/api/auth/status"):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
    elif "/api/projects" in path:
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "projects": [], "has_more": False}))
    else:
        route.continue_()


class Screen:
    def __init__(self, playwright, live):
        self.live = live
        self.browser = playwright.chromium.launch()
        context = self.browser.new_context(viewport={"width": 1316, "height": 1116})
        context.route("**/*", _route)
        self.page = context.new_page()
        self.errors, self.posted = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("response", lambda answer: answer.url.endswith(ANSWER_DOORS) and self.posted.append(
            (answer.url.split("/api/")[-1], answer.status)))
        self.page.goto(live.base + "/")
        self.signed_in()
        self.articles = self.page.locator("#messageList > article")
        self.last_answer = self.page.locator("#messageList > article.assistant-message").last

    def signed_in(self):
        """화면이 로그인한 회원으로 준비를 마쳤다."""
        expect(self.page.locator("#accountName")).to_have_text(SIGNED_IN["user"]["name"], timeout=15000)
        self.page.evaluate("async () => { await window.PadiemTierSelection?.ready?.(); }")

    def send(self, text):
        """묻는다. 답의 첫 글이 나오면 돌아온다."""
        asked = self.articles.count()
        self.page.locator("#messageInput").fill(text)
        self.page.locator("#sendButton").click()
        expect(self.articles).to_have_count(asked + 2, timeout=15000)
        expect(self.last_answer).to_have_attribute("data-answer-started", "true", timeout=15000)

    def ask(self, text):
        """묻고, 그 답이 끝날 때까지 기다린다."""
        self.send(text)
        self.answer_ends()

    def answer_ends(self):
        expect(self.last_answer).to_have_attribute("data-lifecycle", "completed", timeout=15000)

    def pc_answers(self):
        """PC의 결과가 늦게 오고, 엔진이 그것을 읽어 답을 마친다."""
        lanes = self.live.lanes
        run_id = lanes.db.execute("SELECT run_id FROM claw_run_history").fetchone()["run_id"]

        async def late():
            await lanes.finish_late(run_id)
            lanes.bridge.late = (RESULT, {})
            lanes.bridge.released.set()

        asyncio.run_coroutine_threadsafe(late(), lanes.model.loop).result(10)

    def close_and_open_again(self, *, shows):
        """새로 연 화면에서 최근 대화의 그 대화를 누른다. ``shows``는 보일 말풍선의 수다."""
        self.page.reload()
        self.signed_in()
        self.page.locator("#historyList .history-item").first.click(timeout=15000)
        expect(self.articles).to_have_count(shows, timeout=15000)

    def thread(self):
        return [(who, text) for who, text, seen in self.page.evaluate(THREAD) if seen]


def test_every_question_and_answer_stays_on_screen_after_a_pc_turn(live):
    first = [("나", ASK), ("답", "드라이브는 둘입니다.")]
    second = [("나", STEW[0]), ("답", STEW[2])]
    third = [("나", NOODLE[0]), ("답", NOODLE[2])]
    fourth = [("나", RICE[0]), ("답", RICE[2])]
    with sync_playwright() as playwright:
        screen = Screen(playwright, live)
        try:
            screen.send(ASK)
            expect(screen.last_answer).to_have_attribute("data-lifecycle", "streaming")  # 아직 일하는 중
            screen.pc_answers()
            screen.answer_ends()  # 화면이 그 결과를 스스로 물어 와 보인다
            assert screen.thread() == first

            screen.ask(STEW[0])
            assert screen.thread() == first + second
            screen.ask(NOODLE[0])  # 같은 대화에서 이어 묻기
            assert screen.thread() == first + second + third

            screen.close_and_open_again(shows=6)
            assert screen.thread() == first + second + third

            screen.ask(RICE[0])  # 다시 연 대화에서 또 묻기
            assert screen.thread() == first + second + third + fourth
            screen.page.wait_for_timeout(2500)  # 뒤늦은 읽기가 대화를 다시 그려 빼지 않는다
            assert screen.thread() == first + second + third + fourth

            screen.close_and_open_again(shows=8)
            assert screen.thread() == first + second + third + fourth
            # 질문마다 닫힌 작업 길에 묻지 않고 채팅 스트림이 바로 답했다(200).
            assert screen.posted == [("chat/stream", 200)] * 4
            assert screen.errors == []
        finally:
            screen.browser.close()
    assert [turn[:2] for turn in live.lanes.saved()[0]] == [
        ("user", ASK), ("assistant", RESULT),
        ("user", STEW[0]), ("assistant", STEW[1]),
        ("user", NOODLE[0]), ("assistant", NOODLE[1]),
        ("user", RICE[0]), ("assistant", RICE[1]),
    ]


def test_a_pc_result_that_lands_during_another_answer_shows_under_its_question(live):
    """PC 일이 도는 대화를 다시 열어 다른 것을 묻는 사이에 PC 결과가 온다."""
    model = live.lanes.model
    model.hold = NOODLE[0]
    asked, result, again = ("나", ASK), ("답", "드라이브는 둘입니다."), ("나", NOODLE[0])
    with sync_playwright() as playwright:
        screen = Screen(playwright, live)
        try:
            screen.send(ASK)
            screen.close_and_open_again(shows=1)  # 아직 답이 없는 질문만 있다
            assert screen.thread() == [asked]

            screen.send(NOODLE[0])
            screen.pc_answers()
            expect(screen.articles).to_have_count(4, timeout=20000)
            # 다른 답이 아직 나오는 중에도 PC 결과가 제 질문 아래에 나온다.
            assert screen.thread() == [asked, result, again, ("답", FIRST_WORDS.strip())]

            model.release()
            screen.answer_ends()
            whole = [asked, result, again, ("답", FIRST_WORDS + NOODLE[2])]
            assert screen.thread() == whole
            screen.close_and_open_again(shows=4)
            assert screen.thread() == whole
            assert screen.errors == []
        finally:
            model.release()
            screen.browser.close()
