"""화면이 기다리는 시간이 지나거나 화면이 닫혀도, PC 일의 답은 한 번 만들어져 그 대화에 남는다.

저장소, 엔진 사이의 다리, 엔진의 단계 규칙, 결과를 받는 길은 실제 것이다. 모델의 답과 PC만 대역이다.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import re
import uuid
from types import SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.routing import Route

from _support import queue_backed_command_store as stores
from _support.engine_over_loopback import CHOSEN, OWNER, Turn, _queue_outputs
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app import chat_pc_drive, claw_pc_browser_routes, claw_routes, conversation_routes
from app import oracle_mesh_result_routes as result_routes
from app import pc_file_exchange_routes as exchange
from app.chat_pc_tool_turn import pc_tool_turn
from app.history_pc_answer import (
    ANSWER_COMING, answer_coming, clear_answer_coming, is_pc_record, mark_answer_coming, unfinished_text,
)
from app.history_pc_run_state import settle_open_pc_run
from app.oracle_mesh_result_projection import _oracle_mesh_read_result_outcome
from app.pc_dispatch_wait_window import note_result_still_pending, reset_wait_reason
from app.task_modes import get_task_mode

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 200
PAGE = {"url": "https://www.naver.com/", "title": "NAVER"}
OPEN = "내 PC 브라우저로 https://www.naver.com 열어서 페이지 제목 알려 줘"
TITLE = "페이지 제목은 NAVER입니다."
READ = "D:/긴문서.txt 끝까지 읽고 정해진 일만 정리해 줘"
DECIDED = "정해진 일은 2월 20일 발표회입니다."
DOCUMENT = "결정 사항 1: 발표회는 2월 20일이다.\n" + "회의 메모입니다.\n" * 4000
RAW = ("출력 1/", "명령:", "종료 코드", base64.b64encode(PNG).decode()[:40], "회의 메모입니다.")


def receipt(op):
    state = {"browser_open": "opened", "browser_read": "read", "browser_screenshot": "captured"}[op]
    result = {"state": state, **PAGE}
    if op == "browser_screenshot":
        result["capture"] = {"mime_type": "image/png", "data": base64.b64encode(PNG).decode(),
                             "sha256": hashlib.sha256(PNG).hexdigest(), "bytes": len(PNG)}
    return json.dumps({"ok": "true", "result": result})


def tool(tool_id, plan=None, **arguments):
    return {**({"plan": plan} if plan else {}), "action": "tool", "tool_id": "claw.pc." + tool_id, "arguments": arguments}


def without_capture(text):
    """브라우저 답 끝에 서버가 붙이는 화면 그림의 번호를 뗀다."""
    return re.sub(r"\n\n\[pc-browser-capture:dsp_[0-9a-f]{32}\]$", "", text or "")


def complete(answer):
    return {"action": "complete", "answer": answer}


BROWSE = [tool("browser_open", "browser", url=PAGE["url"]), tool("browser_read"), tool("browser_screenshot"), complete(TITLE)]
FILE = [tool("read_file", "files", path="D:/긴문서.txt"), complete(DECIDED)]
CASES = pytest.mark.parametrize("text, tool_name, steps, answer", [
    (READ, "files", FILE, DECIDED), (OPEN, "browser", BROWSE, TITLE)], ids=["document", "browser"])


class LateTurn(Turn):
    """PC가 ``gate``가 열릴 때까지 답하지 않는 차례."""

    def __init__(self, monkeypatch, tmp_path, *, steps):
        super().__init__(monkeypatch, tmp_path, steps=steps)
        # 결과 저장소의 파일 이름은 길다. 짧은 폴더에 두어야 Windows에서도 저장된다.
        self.store._client.outputs = _queue_outputs(tmp_path.parent / uuid.uuid4().hex[:6], self.store._inner)
        self.gate = asyncio.Event()
        self.twice = False
        self.refuse = False
        self.before_result = None
        self.chat.router.routes.append(Route(
            "/internal/chat/engine-pc-browser", claw_pc_browser_routes.oracle_mesh_engine_chat_browser_call,
            methods=["POST"]))
        monkeypatch.setattr(claw_pc_browser_routes.mesh, "current_user_id", lambda _request: OWNER)
        for module in (claw_routes, conversation_routes):
            monkeypatch.setattr(module, "auth_ready", lambda _request: True)
            monkeypatch.setattr(module, "current_user_id", lambda _request: OWNER)

    async def _pc(self):
        await self.gate.wait()
        while True:
            row = self.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE state='pending' AND nonce_sha256 IS NULL").fetchone()
            if row is not None:
                await self._do(row)
            await asyncio.sleep(0.01)

    async def _do(self, row):
        ref = str(row["tool_request_ref"])
        op = ref.split(":")[1] if ref.startswith("pc_browser:") else row["kind"]
        self.commands.append(op)
        nonce = "nonce-" + row["dispatch_id"]
        assert await self.store.claim_oracle_mesh_dispatch(
            dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest())
        if self.before_result is not None:
            await self.before_result()
        raw = (receipt(op) if op.startswith("browser_") else DOCUMENT).encode()
        wire = {"dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"],
                "termination": "exited", "exit_code": 1 if self.refuse else 0, "content_utf8": raw.decode(),
                "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw)}
        for _time in range(2 if self.twice else 1):
            sent = await result_routes.oracle_mesh_read_result(
                stores.Request(wire, self.chat.state, secret=stores.SECRET))
            assert sent.status_code == 200, sent.body

    async def start(self, text, tool_name, *, wait=0.3, run="a"):
        request = SimpleNamespace(app=self.chat, state=SimpleNamespace(), headers={}, scope={})
        return await chat_pc_drive._execute_chat_pc_files_lane(
            request, store=self.store, uid=OWNER, subject_id=OWNER, workspace_id=stores.TENANT_WS, user_text=text,
            skill=get_task_mode("auto"), model_id="test-model", conversation_id=None, device_id=CHOSEN,
            additional_system_context="", run_id="chat_pcq_" + run * 32,
            agent_plan=chat_pc_drive.chat_pc_plan_for_tool(tool_name), result_wait_seconds=wait)

    def _request(self, **path):
        return Request({"type": "http", "method": "GET", "path": "/", "headers": [], "app": self.chat, "path_params": path})

    async def look_up(self, run="a"):
        response = await claw_routes.claw_pending_result(self._request(run_id="chat_pcq_" + run * 32))
        assert response.status_code == 200, response.body
        return json.loads(response.body)["result"]

    async def reopened(self):
        """대화를 닫았다가 다시 연 화면에 나오는 답의 글."""
        cid = self.db.execute("SELECT id FROM conversations").fetchone()["id"]
        response = await conversation_routes.api_conversation_detail(self._request(conversation_id=cid))
        assert response.status_code == 200, response.body
        return [without_capture(row["content"]) for row in json.loads(response.body)["conversation"]["messages"]
                if row["role"] == "assistant" and "확인합니다" not in row["content"] and "진행합니다" not in row["content"]]

    async def ended(self, run="a"):
        while (found := await self.look_up(run))["status"] in ("pending", "running"):
            await asyncio.sleep(0.02)
        return {**found, "answer": without_capture(found.get("answer"))}

    def turn_over(self):
        """이 차례가 기다리던 시간이 모두 지난 뒤로 만든다."""
        self.db.execute("UPDATE oracle_mesh_dispatch SET expires_at='2026-01-01T00:00:00.000Z' WHERE state!='pending'")

    def stored(self):
        return [row["content"] for row in self.db.execute("SELECT content FROM messages WHERE role='assistant'")]

    def summary(self):
        return self.db.execute("SELECT status, result_summary FROM claw_run_history").fetchone()


def play(turn, scene):
    async def go():
        async with turn.running():
            await scene()

    try:
        asyncio.run(asyncio.wait_for(go(), timeout=90))
    finally:
        print(getattr(turn, "engine_log", ""))


@CASES
@pytest.mark.no_model
def test_the_answer_lands_after_the_wait_is_over(monkeypatch, tmp_path, text, tool_name, steps, answer):
    turn = LateTurn(monkeypatch, tmp_path, steps=steps)

    async def scene():
        first = await turn.start(text, tool_name)
        assert (first.turn_status, first.pc_outcome) == ("in_progress", "in_progress")
        assert (await turn.look_up())["status"] in ("pending", "running")
        assert await turn.reopened() == []
        turn.gate.set()
        found = await turn.ended()
        assert (found["status"], found["answer"]) == ("completed", answer)
        assert await turn.reopened() == [answer]

    play(turn, scene)
    assert len(turn.commands) == len(steps) - 1 and len(turn.prompts) == len(steps)
    assert [without_capture(content) for content in turn.stored()].count(answer) == 1
    assert any(mark in content for content in turn.stored() for mark in RAW), "원문은 안쪽 기록에 남는다"
    assert turn.summary()["status"] == "completed" and ANSWER_COMING not in turn.summary()["result_summary"]


@CASES
@pytest.mark.no_model
def test_the_answer_lands_after_the_screen_is_closed(monkeypatch, tmp_path, text, tool_name, steps, answer):
    turn = LateTurn(monkeypatch, tmp_path, steps=steps)

    async def scene():
        asked = asyncio.ensure_future(turn.start(text, tool_name, wait=60))
        while not turn.db.execute("SELECT 1 FROM oracle_mesh_dispatch").fetchone():
            await asyncio.sleep(0.01)
        asked.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asked
        turn.gate.set()
        assert (await turn.ended())["answer"] == answer
        assert await turn.reopened() == [answer]

    play(turn, scene)
    assert len(turn.commands) == len(steps) - 1 and len(turn.prompts) == len(steps)


@pytest.mark.no_model
def test_the_same_result_twice_still_makes_one_answer(monkeypatch, tmp_path):
    turn = LateTurn(monkeypatch, tmp_path, steps=BROWSE)
    turn.twice = True

    async def scene():
        await turn.start(OPEN, "browser")
        turn.gate.set()
        assert (await turn.ended())["answer"] == TITLE
        assert await turn.reopened() == [TITLE]

    play(turn, scene)
    assert turn.commands == ["browser_open", "browser_read", "browser_screenshot"]
    assert len(turn.prompts) == len(BROWSE)


@pytest.mark.no_model
def test_work_between_two_commands_is_not_closed(monkeypatch, tmp_path):
    turn = LateTurn(monkeypatch, tmp_path, steps=BROWSE)

    async def between():
        turn.turn_over()
        assert (await turn.look_up())["status"] in ("pending", "running")

    turn.before_result = between

    async def scene():
        await turn.start(OPEN, "browser")
        turn.gate.set()
        assert (await turn.ended())["status"] == "completed"

    play(turn, scene)
    assert turn.commands == ["browser_open", "browser_read", "browser_screenshot"]


@pytest.mark.no_model
def test_a_failed_turn_says_so_without_the_raw_output(monkeypatch, tmp_path):
    turn = LateTurn(monkeypatch, tmp_path, steps=[*BROWSE[:1], complete(TITLE)])
    turn.refuse = True

    async def scene():
        await turn.start(OPEN, "browser")
        turn.gate.set()
        found = await turn.ended()
        assert found["status"] == "failed" and found["answer"]
        assert TITLE not in found["answer"] and not any(mark in found["answer"] for mark in RAW)
        assert await turn.reopened() == [found["answer"]]

    play(turn, scene)
    assert turn.commands == ["browser_open"]


@pytest.mark.no_model
def test_an_engine_that_breaks_late_tells_how_far_it_got(monkeypatch, tmp_path):
    turn = LateTurn(monkeypatch, tmp_path, steps=BROWSE[:2])  # 다음 단계를 물으면 모델 대역이 오류를 낸다

    async def scene():
        await turn.start(OPEN, "browser")
        turn.gate.set()
        found = await turn.ended()
        assert (found["status"], found["answer"]) == ("failed", unfinished_text("pc_browser_query", 2))
        assert await turn.reopened() == [found["answer"]]

    play(turn, scene)


@pytest.mark.no_model
def test_work_the_member_stopped_gets_no_answer(monkeypatch, tmp_path):
    turn = LateTurn(monkeypatch, tmp_path, steps=FILE)

    async def owner(_request):
        return SimpleNamespace(session_id="s"), OWNER, stores.TENANT_WS

    monkeypatch.setattr(exchange, "_owner", owner)

    async def scene():
        await turn.start(READ, "files")
        stopped = await exchange.pc_file_exchange_cancel(
            stores.Request({"run_id": "chat_pcq_" + "a" * 32}, turn.chat.state))
        assert json.loads(stopped.body)["state"] == "cancelled"
        turn.gate.set()
        while ANSWER_COMING in str(turn.summary()["result_summary"]):
            await asyncio.sleep(0.02)
        [notice] = await turn.reopened()
        assert notice.startswith("중지 요청을 받았습니다.")

    play(turn, scene)
    assert turn.summary()["status"] == "cancelled" and DECIDED not in turn.stored()


async def _staged(monkeypatch, tmp_path):
    """명령은 끝났고 엔진을 부르던 서버는 꺼진 일."""
    turn = LateTurn(monkeypatch, tmp_path, steps=[])
    run_id = "chat_pcq_" + "a" * 32
    await turn.store.record_chat_pc_drive_run(
        user_id=OWNER, run_id=run_id, workspace_id=stores.TENANT_WS, user_text=READ, conversation_id=None,
        action="pc_files_query", title_prefix="PC 파일 탐색: ")
    names = ("command_id", "tool_request_ref", "request_id", "revision_ref")
    await turn.store.create_oracle_mesh_dispatch(
        user_id=OWNER, run_id=run_id, **{name: name + "_1" for name in names}, evidence_ref=None,
        request_fingerprint="a" * 64, account_ref=stores.ACCOUNT, workspace_ref=stores.WORKSPACE, device_id=CHOSEN,
        binding_ref=None, node_ref=CHOSEN, root_ref="fixture", path_relative="a.txt", file_path="D:/a.txt",
        expires_at="2099-01-01T00:00:00.000Z", kind="command", command_text="Get-Content a.txt")
    await turn._do(turn.db.execute("SELECT * FROM oracle_mesh_dispatch").fetchone())
    turn.turn_over()
    return turn, run_id


@pytest.mark.no_model
async def test_a_server_that_went_away_is_told_when_its_mark_grows_old(monkeypatch, tmp_path):
    turn, run_id = await _staged(monkeypatch, tmp_path)
    await mark_answer_coming(turn.store, user_id=OWNER, run_id=run_id)
    await mark_answer_coming(turn.store, user_id=OWNER, run_id=run_id)
    assert turn.summary()["result_summary"].count(ANSWER_COMING) == 1
    assert turn.summary()["result_summary"].endswith("; exited/0")
    assert await settle_open_pc_run(turn.store, user_id=OWNER, run_id=run_id) is None
    assert await turn.reopened() == []
    # 표시가 새로워지지 않은 채 시간이 지났다.
    old = ANSWER_COMING + "2026-01-01T00:00:00.000Z; exited/0"
    turn.db.execute("UPDATE claw_run_history SET result_summary=?", (old,))
    found = await turn.ended()
    told = unfinished_text("pc_files_query", 1)
    assert (found["status"], found["answer"]) == ("failed", told)
    assert await turn.reopened() == [told]


@pytest.mark.no_model
async def test_the_mark_leaves_the_summary_as_it_was(monkeypatch, tmp_path):
    turn, run_id = await _staged(monkeypatch, tmp_path)
    touched = turn.db.execute("SELECT updated_at FROM claw_run_history").fetchone()[0]
    for before in (None, "exited/0", "exited/0; no_exit_code"):
        turn.db.execute("UPDATE claw_run_history SET result_summary=?", (before,))
        await mark_answer_coming(turn.store, user_id=OWNER, run_id=run_id)
        assert answer_coming(await turn.store.get_claw_run(OWNER, run_id))
        await clear_answer_coming(turn.store, user_id=OWNER, run_id=run_id)
        assert turn.summary()["result_summary"] == before
    assert turn.db.execute("SELECT updated_at FROM claw_run_history").fetchone()[0] == touched


@pytest.mark.no_model
async def test_an_old_conversation_no_longer_shows_the_raw_output(monkeypatch, tmp_path):
    turn, _run_id = await _staged(monkeypatch, tmp_path)
    turn.db.execute("UPDATE claw_run_history SET status='completed'")
    assert await turn.reopened() == [unfinished_text("pc_files_query", 1)]
    turn.db.execute("UPDATE claw_run_history SET title='외부 AI PC 작업: 읽기'")
    assert any("출력 1/" in content for content in await turn.reopened()), "밖에서 시킨 일의 기록은 그대로다"


@pytest.mark.no_model
async def test_an_answer_being_written_is_not_cut_when_the_wait_is_over():
    class Shown:
        shown = "정해진 일은"

        async def texts(self, call):
            self.result = await call
            yield self.shown

        def outcome(self):
            return self.result

        def begins(self, _answer):
            return False

    async def call():
        reset_wait_reason()
        note_result_still_pending("chat_pcq_" + "a" * 32)
        return chat_pc_drive._lane_outcome(
            "계속 진행 중", "chat_1", turn_status="in_progress", pc_outcome="in_progress")

    said = [frame async for frame in pc_tool_turn(
        call(), tool_name="files", progress=SimpleNamespace(frame=lambda *_a, **_k: None),
        answer_started=lambda: None, live=Shown())]
    kinds = [kind for kind, _value in said]
    assert "cut" not in kinds and "delta" not in kinds
    assert said[-1][1]["turn_status"] == "in_progress" and said[-1][1]["pending_run_id"].startswith("chat_pcq_")


@pytest.mark.parametrize("kind, termination, code", [
    ("command", "exited", 0), ("command", "exited", 1), ("command", "no_reply", None), ("command", "no_exit_code", None),
    ("read", "exited", 0), ("read", "exited", 1), ("read", "timed_out", None)])
@pytest.mark.parametrize("name", [None, "작업실 PC"])
async def test_what_the_result_route_writes_is_told_from_an_answer(kind, termination, code, name):
    raw = b"notes.txt"
    wire = {"termination": termination, "exit_code": code, "content_utf8": raw.decode(), "content_bytes": len(raw),
            "content_sha256": hashlib.sha256(raw).hexdigest()}
    dispatch = {"kind": kind, "command_text": "Get-ChildItem", "command_id": "c", "_pc_display_name": name}
    refused, made = await _oracle_mesh_read_result_outcome(dispatch, None, wire)
    assert refused is None
    message_id = "msg_ltr_" + "a" * 40
    assert is_pc_record(message_id, made["content"]), made["content"]
    assert is_pc_record(message_id + "_p3", made["content"])
    assert not is_pc_record(message_id, "바탕화면에는 notes.txt가 있습니다.")
    assert not is_pc_record("chat_pcq_" + "a" * 32 + "_final", made["content"])


def test_the_unfinished_words_name_only_what_happened():
    assert unfinished_text("pc_browser_query", 3) == (
        "PC 브라우저 작업 3개는 마쳤지만, 물어보신 것에 대한 답은 만들지 못했어요. 확인한 뒤 다시 물어봐 주세요.")
    assert "끝내지 못해" in unfinished_text("pc_files_query", 0)
    assert "3 PC browser step(s) finished" in unfinished_text("pc_browser_query", 3, language="en")
