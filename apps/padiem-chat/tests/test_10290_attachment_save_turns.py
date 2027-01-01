"""#10290 첨부 저장 — "네"가 답하는 질문, 겹치는 이름, 늦게 끝난 저장.

기록 저장소와 PC 결과 경로는 실제 코드이고 PC만 대역이다.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import chat_attachment_pc_confirm as confirm
from app.chat_attachment_pc_paths import NEED_NAMES, plan_attachment_paths
from app.claw_routes import claw_pending_result
from app.documents import DocumentAttachment, parse_document_item
from app.pc_command_confirmation import PENDING_PC_COMMAND_MAX_AGE_SECONDS

from _support.multi_tool_result_storage import _pending_request
from _support.pc_attachment_save import (
    CONVERSATION, FIRST_PC, OTHER_PC, OWNER, ROOTS, PcSave, attached,
)

SAVE = "첨부를 바탕화면에 저장해줘"


# ── 3. "네"는 바로 그 질문, 그 PC에만 ─────────────────────────────────────


def test_yes_saves_every_file_of_the_question(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)

    async def turn():
        asked = await pc.ask(SAVE, attached("a.txt"), attached("b.txt"))
        assert asked["turn_status"] == "needs_confirmation" and pc.sent == []
        return await pc.reply()

    done = asyncio.run(turn())
    assert done["turn_status"] == "complete"
    assert pc.saved_paths() == ["a.txt", "b.txt"]
    assert {part["device_id"] for part in pc.sent} == {FIRST_PC}
    assert "Desktop/a.txt" in done["answer"] and "Desktop/b.txt" in done["answer"]
    # 한 번 답한 질문은 다시 실행되지 않는다.
    assert asyncio.run(pc.reply()) is None
    assert len(pc.sent) == 2


def test_an_old_question_is_not_run_by_a_late_yes(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)
    asyncio.run(pc.ask(SAVE, attached("a.txt")))
    old = datetime.now(timezone.utc) - timedelta(seconds=PENDING_PC_COMMAND_MAX_AGE_SECONDS + 60)
    pc.connection.execute(
        "UPDATE claw_run_history SET created_at=?",
        (old.isoformat(timespec="milliseconds").replace("+00:00", "Z"),))
    pc.connection.commit()
    told = asyncio.run(pc.reply())
    assert pc.sent == []
    assert told["turn_status"] == "failed"
    assert told["answer"] == confirm.ATTACHMENT_SAVE_CARD_EXPIRED


def test_yes_after_another_question_saves_nothing(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)

    async def turn():
        await pc.ask(SAVE, attached("a.txt"))
        await pc.store.append_exchange(
            OWNER, CONVERSATION, "내일 회의 일정을 등록할까?", "일정을 등록할까요?",
            product_scope="b62-chat")
        return await pc.reply()

    assert asyncio.run(turn()) is None
    assert pc.sent == []


def test_yes_runs_only_the_newest_question(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)

    async def turn():
        await pc.ask(SAVE, attached("old.txt"))
        await asyncio.sleep(0.01)
        await pc.ask("이 첨부도 문서 폴더에 저장해줘", attached("new.txt"))
        return await pc.reply()

    assert asyncio.run(turn())["turn_status"] == "complete"
    assert pc.saved_paths() == ["new.txt"]


def test_a_question_about_names_also_ends_the_one_before_it(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)

    async def turn():
        await pc.ask(SAVE, attached("old.txt"))
        asked = await pc.ask("첨부를 문서 폴더에 저장해줘", attached("a.txt"), attached("a.txt", b"other"))
        assert asked["turn_status"] == "needs_confirmation"
        return await pc.reply()

    assert asyncio.run(turn()) is None
    assert pc.sent == []


def test_yes_saves_on_the_pc_the_question_was_about(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)

    async def turn():
        await pc.ask(SAVE, attached("a.txt"))
        pc.selected = OTHER_PC
        return await pc.reply()

    assert asyncio.run(turn())["turn_status"] == "complete"
    assert [part["device_id"] for part in pc.sent] == [FIRST_PC]


def test_a_disconnected_pc_is_told_and_never_replaced(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)

    async def turn():
        await pc.ask(SAVE, attached("a.txt"))
        pc.selected, pc.online = OTHER_PC, {OTHER_PC}
        return await pc.reply()

    told = asyncio.run(turn())
    assert pc.sent == []
    assert told["turn_status"] == "failed"
    assert told["answer"] == confirm.ATTACHMENT_SAVE_PC_OFFLINE
    assert pc.shown()[-1]["content"] == confirm.ATTACHMENT_SAVE_PC_OFFLINE


def test_a_file_without_a_number_is_refused_when_asking(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)
    told = asyncio.run(pc.ask(SAVE, attached("photo.png", numbered=False)))
    assert told["turn_status"] == "failed"
    assert confirm.NOT_KEPT_PREFIX + "photo.png" in told["answer"]
    assert pc.waiting_cards() == []

    async def mixed():
        asked = await pc.ask(SAVE, attached("a.txt"), attached("photo.png", numbered=False))
        return asked, await pc.reply()

    asked, done = asyncio.run(mixed())
    assert asked["turn_status"] == "needs_confirmation"
    assert confirm.NOT_KEPT_PREFIX + "photo.png" in asked["answer"]
    assert done["turn_status"] == "complete"
    assert pc.saved_paths() == ["a.txt"]


def test_a_name_written_for_a_refused_file_does_not_move_to_another(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=True)
    told = asyncio.run(pc.ask(
        "첨부를 one.png, two.txt 이름으로 바탕화면에 저장해줘",
        attached("photo.png", numbered=False), attached("a.txt")))
    assert told["turn_status"] == "failed"
    assert confirm.ATTACHMENT_SAVE_SEND_KEPT_ONLY in told["answer"]
    assert pc.waiting_cards() == []


@pytest.mark.parametrize("name,media_type", [
    ("report.pdf", "application/pdf"),
    ("report.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
])
def test_an_inline_document_without_original_bytes_is_not_saved(monkeypatch, name, media_type):
    pc = PcSave(monkeypatch, confirm_writes=False, inline=True)
    attachment = DocumentAttachment(
        name=name, media_type=media_type, text="문서에서 뽑은 글자",
        byte_size=len("문서에서 뽑은 글자".encode("utf-8")),
    )
    told = asyncio.run(pc.ask(SAVE, attachment))
    assert pc.sent == []
    assert told["turn_status"] == "failed"
    assert name in told["answer"]
    assert "원본을 읽을 수 없어 저장하지 못했" in told["answer"]
    assert "다시 첨부해" in told["answer"]
    assert told["failed_attachment_names"] == [name]


def test_an_inline_text_file_without_number_is_saved_as_it_is(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=False, inline=True)
    told = asyncio.run(pc.ask(
        SAVE, DocumentAttachment(name="notes.txt", media_type="text/plain", text="hello")))
    assert told["turn_status"] == "complete"
    assert pc.saved_paths() == ["notes.txt"]
    assert "Desktop/notes.txt (5바이트, SHA-256 일치)" in told["answer"]


def test_an_inline_text_file_keeps_its_original_line_endings_and_bom(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=False, inline=True)
    raw = "\ufefffirst\r\nsecond\r\n"
    attachment = parse_document_item({
        "type": "document", "name": "notes.txt", "media_type": "text/plain", "text": raw,
    })
    told = asyncio.run(pc.ask(SAVE, attachment))
    assert told["turn_status"] == "complete"
    assert pc.saved_paths() == ["notes.txt"]
    operation = pc.sent[0]["operation"]
    assert operation["expected_bytes"] == len(raw.encode("utf-8"))
    assert operation["expected_sha256"] == hashlib.sha256(raw.encode("utf-8")).hexdigest()


def test_a_changed_or_truncated_text_file_is_not_saved_as_original(monkeypatch):
    for attachment in (
        DocumentAttachment(name="notes.txt", media_type="text/plain", text="앞부분만", byte_size=999),
        DocumentAttachment(name="notes.txt", media_type="text/plain", text="broken\ufffdtext"),
    ):
        pc = PcSave(monkeypatch, confirm_writes=False, inline=True)
        told = asyncio.run(pc.ask(SAVE, attachment))
        assert pc.sent == []
        assert told["turn_status"] == "failed"
        assert "notes.txt" in told["answer"]
        assert "원본을 읽을 수 없어 저장하지 못했" in told["answer"]


def test_one_inline_document_without_original_does_not_stop_the_other_file(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=False, inline=True)
    pdf = DocumentAttachment(name="report.pdf", media_type="application/pdf", text="뽑은 글자")
    txt = DocumentAttachment(name="notes.txt", media_type="text/plain", text="hello")
    told = asyncio.run(pc.ask(SAVE, txt, pdf))
    assert pc.saved_paths() == ["notes.txt"]
    assert "Desktop/notes.txt (5바이트, SHA-256 일치)" in told["answer"]
    assert "report.pdf" in told["answer"]
    assert "원본을 읽을 수 없어 저장하지 못했" in told["answer"]
    assert told["failed_attachment_names"] == ["report.pdf"]


def test_a_longest_real_card_fits_the_stored_summary():
    summary = confirm._pending_summary({
        "attachment_id": "file_" + "a" * 32, "device_id": "node//" + "b" * 64,
        "question": "c" * 8, "count": 10, "index": 9, "path": "바탕화면/" + "가" * 200})
    assert confirm._parse_pending_summary(summary)["d"] == "node//" + "b" * 64


# ── 4. 첨부 여러 개의 경로 ─────────────────────────────────────────────────


@pytest.mark.parametrize("confirm_writes", [True, False])
@pytest.mark.parametrize("text,names", [
    ("첨부를 PC '문서/월간.txt'에 저장해줘", ("a.txt", "b.txt")),
    ("첨부 파일 두 개를 월간.txt 이름으로 문서 폴더에 저장해줘", ("a.txt", "b.txt")),
    ("첨부를 문서 폴더에 저장해줘", ("같은이름.txt", "같은이름.txt")),
    ("첨부를 문서 폴더에 저장해줘", ("Report.txt", "report.TXT")),
])
def test_files_that_would_share_one_path_are_asked_about(monkeypatch, confirm_writes, text, names):
    pc = PcSave(monkeypatch, confirm_writes=confirm_writes)
    asked = asyncio.run(pc.ask(
        text, attached(names[0], b"first"), attached(names[1], b"second one")))
    assert asked["turn_status"] == "needs_confirmation"
    assert "이름을 어떻게 할까요" in asked["answer"]
    assert pc.sent == [] and pc.waiting_cards() == []


def test_a_folder_alone_keeps_each_original_name(monkeypatch):
    pc = PcSave(monkeypatch, confirm_writes=False)
    done = asyncio.run(pc.ask("첨부를 문서 폴더에 저장해줘", attached("a.txt"), attached("b.txt")))
    assert done["turn_status"] == "complete"
    assert "D:/문서/a.txt" in done["answer"] and "D:/문서/b.txt" in done["answer"]


@pytest.mark.parametrize("text,expected", [
    ("'문서/보고/2026' 폴더에 저장해줘", ["문서/보고/2026/a.txt", "문서/보고/2026/b.txt"]),
    ("a.txt와 b.txt를 바탕화면에 저장해줘", ["바탕화면/a.txt", "바탕화면/b.txt"]),
    ("하나.txt, 둘.txt로 문서에 저장해줘", ["문서/하나.txt", "문서/둘.txt"]),
    ("D:\\문서\\하나.txt와 D:\\문서\\둘.txt로 저장해줘", ["D:\\문서\\하나.txt", "D:\\문서\\둘.txt"]),
])
def test_clear_names_are_used_in_order(text, expected):
    assert plan_attachment_paths(ROOTS, text, ["a.txt", "b.txt"]) == (expected, None)


def test_more_names_than_files_is_a_question():
    assert plan_attachment_paths(ROOTS, "하나.txt, 둘.txt, 셋.txt로 문서에 저장해줘",
                                 ["a.txt", "b.txt"]) == ([], NEED_NAMES)


# ── 5. 진행 중과 늦게 끝난 저장 ────────────────────────────────────────────


async def _pending_result(pc, run_id):
    response = await claw_pending_result(_pending_request(run_id, pc.store))
    return json.loads(response.body)["result"]


@pytest.fixture
def signed_in(monkeypatch):
    from app import claw_routes

    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)


def test_a_save_that_ends_late_lands_in_the_conversation_once(monkeypatch, signed_in):
    pc = PcSave(monkeypatch, confirm_writes=False, answers=lambda name: False)

    async def turn():
        waiting = await pc.ask(SAVE, attached("a.txt"))
        assert waiting["turn_status"] == "in_progress"
        assert waiting["pc_pending"] is True and waiting["decision_status"] is None
        assert waiting["orchestration"]["answer"] == waiting["answer"]
        run_id = waiting["run_id"]
        assert run_id == pc.late[0]["run_id"] and pc.run_status(run_id) == "running"
        # 기다리라는 안내는 답으로도 완료로도 기록되지 않는다.
        assert [row["role"] for row in pc.shown()] == ["user"]
        assert (await _pending_result(pc, run_id))["status"] == "running"
        assert await pc.report(pc.late[0]) == 200
        await pc.report(pc.late[0])
        return run_id, await _pending_result(pc, run_id)

    run_id, result = asyncio.run(turn())
    assert result["status"] == "completed" and result["answer_source"] == "pc_command_result"
    assert "Desktop/a.txt (5바이트, SHA-256 일치)" in result["answer"]
    assert "PADIEM_PC_ACCOUNT" not in result["answer"]
    told = [row for row in pc.shown() if row["role"] == "assistant"]
    assert [row["content"] for row in told] == [result["answer"]]


def test_a_save_that_fails_late_is_told_as_a_failure(monkeypatch, signed_in):
    pc = PcSave(monkeypatch, confirm_writes=False, answers=lambda name: False)

    async def turn():
        waiting = await pc.ask(SAVE, attached("a.txt"))
        await pc.report(pc.late[0], ok=False)
        return await _pending_result(pc, waiting["run_id"])

    result = asyncio.run(turn())
    assert result["status"] == "failed"
    assert "저장하지 못한 첨부: a.txt" in result["answer"]


def test_the_rest_is_told_while_one_file_is_still_on_its_way(monkeypatch, signed_in):
    pc = PcSave(monkeypatch, confirm_writes=False, answers=lambda name: "b.txt" not in name)

    async def turn():
        waiting = await pc.ask(SAVE, attached("a.txt"), attached("b.txt"), attached("c.txt"))
        assert waiting["turn_status"] == "in_progress" and waiting["pc_pending"] is True
        assert "a.txt" in waiting["pc_settled_answer"] and "c.txt" in waiting["pc_settled_answer"]
        assert [run["run_id"] for run in waiting["pc_pending_runs"]] == [pc.late[0]["run_id"]]
        assert waiting["run_id"] == pc.late[0]["run_id"]
        await pc.report(pc.late[0])
        return await _pending_result(pc, waiting["run_id"])

    assert "Desktop/b.txt" in asyncio.run(turn())["answer"]
    told = [row["content"] for row in pc.shown() if row["role"] == "assistant"]
    assert len(told) == 3
    assert all(sum(name in text for text in told) == 1 for name in ("a.txt", "b.txt", "c.txt"))


def test_a_save_the_pc_never_took_stops_waiting(monkeypatch, signed_in):
    pc = PcSave(monkeypatch, confirm_writes=False, answers=lambda name: False)

    async def turn():
        waiting = await pc.ask(SAVE, attached("a.txt"))
        pc.connection.execute(
            "UPDATE oracle_mesh_dispatch SET expires_at='2026-01-01T00:00:00Z' WHERE dispatch_id=?",
            (pc.late[0]["dispatch_id"],))
        pc.connection.commit()
        return await _pending_result(pc, waiting["run_id"])

    assert asyncio.run(turn())["status"] == "result_unconfirmed"


_GROUP = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const dir = process.argv[1];
const cid = "chat_" + "c".repeat(32);
const results = {
  one: [{ status: "running" }, { status: "completed", answer: "ONE SAVED", answer_source: "pc_command_result" }],
  two: [{ status: "result_unconfirmed" }],
};
const el = () => ({ textContent: "", replaceChildren() { this.textContent = ""; },
  appendChild(child) { this.textContent += child.textContent; return child; }, setAttribute() {} });
const content = el();
const states = [], saved = [];
const life = { set: (_a, state) => states.push(state), setTaskHint() {}, applyRuntimeLabel() {} };
const sandbox = {
  fetch: async (url) => {
    const id = url.split("/")[4];
    const next = results[id].length > 1 ? results[id].shift() : results[id][0];
    return { ok: true, status: 200, json: async () => ({ ok: true, result: { run_id: id, conversation_id: cid, ...next } }) };
  },
  document: { createElement: el, documentElement: { lang: "ko" } },
  window: { fetch() {}, setTimeout: (fn) => fn(), PadiemChatLifecycle: life },
  PadiemChatLifecycle: life, encodeURIComponent,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(dir, "chat-pc-run-module.js"), "utf8"), sandbox);
const mod = sandbox.window.PadiemChatPcRunModule.create({
  authState: { authenticated: true, user: "u" },
  conversationState: { getConversationId: () => cid, commitAssistant: (_m, text) => saved.push(text) },
  loadRecentConversations() {}, showPcRuntimeStatus() {},
  MESSAGE_LIFECYCLE: { FAILED: "failed", COMPLETED: "completed" }, uiT: (key) => key,
});
mod.waitForAcceptedPcRun({ isConnected: true, querySelector: () => content }, {
  run_id: "one", conversation_id: cid, pc_settled_answer: "ZERO SAVED",
  pc_pending_runs: [{ run_id: "one", no_result: "NO RESULT 1" }, { run_id: "two", no_result: "NO RESULT 2" }],
}, [], { aborted: false }, "chat").then(() => {
  assert.equal(content.textContent, "ZERO SAVED\nONE SAVED\nNO RESULT 2");
  assert.deepEqual(saved, ["ZERO SAVED\nONE SAVED\nNO RESULT 2"]);
  assert.deepEqual(states, ["failed"]);
  console.log("GROUP_OK");
}).catch((error) => { console.error(error); process.exit(1); });
"""


def test_the_screen_follows_every_file_to_its_end():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for the PC run module contract")
    static = Path(__file__).resolve().parents[1] / "static"
    result = subprocess.run([node, "-e", _GROUP, str(static)],
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert "GROUP_OK" in result.stdout, result.stdout + result.stderr
