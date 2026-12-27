"""긴 문서는 끝까지 읽고, 다 읽지 못했으면 어디까지 읽었는지를 답에 적는다.

단계를 고르는 코드, 글을 줄이는 코드, 답을 마무리하는 코드는 실제 것이다. 모델과 PC만 대역이다.
"""
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from app.claw_pc_query_step_driver import _PC_QUERY_OWNER, _summary_text, build_live_pc_query_driver
from app.pc_read_coverage import SHORTENED_NOTE, coverage_note, unread
from padiem_ai_core.agent_runtime import AgentStepContext
from padiem_ai_core.compaction import CompactionStore, HEADINGS
from padiem_ai_core.contracts import RunStatus, ToolEvent
from padiem_ai_core.tool_runtime import ToolExecutionResult

OWNER = ("owner-a", "session-a", "padiem-chat", "device-a")
ASK = "긴문서.txt 끝까지 읽고 정해진 일만 정리해 줘"
MEMO = "번째 회의 메모. 부서마다 진행 상황을 점검하고 다음 달 준비 사항을 논의했다. 거래처 방문 일정과 행사 준비를 확인했다.\r\n"
LINES = [f"{at}{MEMO}" for at in range(4000)]
LINES[0], LINES[2000], LINES[-1] = (f"결정 {at}: 할 일 {at}\r\n" for at in (1, 2, 3))
RAW = "".join(LINES).encode()
SIZE, PART = len(RAW), 65_536


def ran(tool, output):
    return ToolExecutionResult("claw.pc." + tool, {"execution_confirmed": True, **output},
                               ToolEvent("claw.pc." + tool, RunStatus.COMPLETED))


def whole(size=SIZE):
    text = RAW.decode()
    ref = {"handle": "a" * 64, "size": size, "head": text[:1600], "tail": text[-2400:], "truncated": True}
    return ran("read_file", {"output": ref["head"] + "\n...\n" + ref["tail"], "output_ref": ref, "content_bytes": size})


def part(offset):
    end = min(SIZE, offset + PART)
    while end < SIZE and RAW[end] & 0xC0 == 0x80:
        end += 1
    page = {"ok": True, "unit": "bytes", "size_bytes": SIZE, "offset": offset, "next_offset": end,
            "eof": end >= SIZE, "text": RAW[offset:end].decode()}
    return ran("read_file_chunk", {"output": json.dumps(page, ensure_ascii=False), "next_offset": end})


class Reader:
    """``tires``번 읽으면 끝내려 한다. 남은 곳을 알려 주면 ``goes_on``일 때 이어 읽는다."""

    def __init__(self, *, tires=99, goes_on=True, fence=False, breaks=False):
        self.tires, self.goes_on, self.fence, self.breaks = tires, goes_on, fence, breaks
        self.next, self.reads, self.steps, self.summaries = 0, 0, 0, 0

    async def execute(self, request):
        text = request.messages[-1]["content"]
        if len(request.messages) == 2:
            self.summaries += 1
            if self.breaks:
                return SimpleNamespace(answer="요약하지 못했습니다.", usage=None)
            seen = "; ".join(sorted(set(re.findall(r"결정 \d: 할 일 \d", text)))) or "없음"
            source = json.loads(text)[0]["id"]
            answer = json.dumps({"items": [
                {"section": heading, "text": seen, "source_ids": [source]} for heading in HEADINGS]}, ensure_ascii=False)
            return SimpleNamespace(answer=f"```json\n{answer}\n```" if self.fence else answer, usage=None)
        self.steps += 1
        told = "pc_document_unfinished" in text and self.goes_on
        if self.next < SIZE and (self.reads < self.tires or told):
            self.reads += 1
            step = {"action": "tool", "tool_id": "claw.pc.read_file_chunk",
                    "arguments": {"path": "D:/긴문서.txt", "offset": self.next}}
        else:
            seen = sorted(set(re.findall(r"결정 (\d): 할 일", text.split("Verified tool observations")[-1])))
            step = {"action": "complete", "answer": "정해진 일: " + ", ".join(seen)}
        return SimpleNamespace(answer=json.dumps(step, ensure_ascii=False), usage=None)


def read(tmp_path, model, *, budget=None, first=whole):
    store = CompactionStore(tmp_path / "archive.sqlite")

    async def resolve(_model):
        return budget

    driver = build_live_pc_query_driver(
        b14_client=model, model_id="m", model_policy={"product_tier": "free", "max_retries": 0},
        compaction_store=store, compaction_budget_resolver=resolve)

    async def go():
        results = [first()]
        for step in range(1, 60):
            decision = await driver.next_step(AgentStepContext.with_results(
                run_id="r", step_index=step, input_text=ASK, results=tuple(results)), None)
            if decision.invocation is None:
                return decision.answer
            results.append(part(decision.invocation.arguments["offset"]))
            model.next = results[-1].output_copy()["next_offset"]

    token = _PC_QUERY_OWNER.set(OWNER)
    try:
        return asyncio.run(go())
    finally:
        _PC_QUERY_OWNER.reset(token)
        store.close()


@pytest.mark.parametrize("fence", [False, True], ids=["plain", "fenced"])
@pytest.mark.parametrize("budget", [None, 76_800, 600_000])
def test_a_long_document_is_read_to_its_end_and_nothing_is_lost(tmp_path, budget, fence):
    model = Reader(fence=fence)
    assert read(tmp_path, model, budget=budget) == "정해진 일: 1, 2, 3"
    assert model.next == SIZE and model.summaries


def test_a_model_that_stops_early_is_told_and_goes_on(tmp_path):
    model = Reader(tires=3)
    assert read(tmp_path, model, budget=600_000) == "정해진 일: 1, 2, 3"
    assert model.next == SIZE


def test_the_first_look_at_a_long_document_is_not_the_document(tmp_path):
    model = Reader(tires=0)
    assert read(tmp_path, model, budget=600_000) == "정해진 일: 1, 2, 3"


@pytest.mark.parametrize("tires, words", [
    (0, f"{SIZE:,}바이트 문서의 앞부분과 끝부분만 읽었습니다."), (3, "까지 읽었습니다. 나머지는 읽지 않았습니다.")])
def test_a_document_that_was_not_finished_is_never_told_as_finished(tmp_path, tires, words):
    model = Reader(tires=tires, goes_on=False)
    answer = read(tmp_path, model, budget=600_000)
    assert answer.startswith("정해진 일:") and answer.endswith(words)
    assert model.steps == tires + 2, "한 번만 다시 묻는다"


def test_text_that_left_the_context_unsummarized_is_told(tmp_path):
    answer = read(tmp_path, Reader(breaks=True), budget=76_800)
    assert answer.endswith(SHORTENED_NOTE)


def observed(*results):
    return [{"tool_id": one.tool_id, "output": one.output_copy()} for one in results]


def test_reading_is_counted_from_what_the_pc_returned():
    first = part(0).output_copy()["next_offset"]
    later = part(part(first).output_copy()["next_offset"])
    assert unread(observed(part(0)))["read_to"] == first
    assert unread(observed(part(0), later))["read_to"] == first, "빈 곳을 건너뛰면 거기까지만 읽은 것이다"
    assert coverage_note(observed(ran("read_file", {"output": "짧은 글", "content_bytes": 10}))) == ""
    assert coverage_note(observed(ran("list_files", {"items": []}))) == ""
    paged = {"handle": "a" * 64, "offset": 0, "next_offset": SIZE, "eof": True, "content": "x"}
    assert unread(observed(whole(), ran("read_output", paged))) is None
    pages, at = [whole(SIZE + 3)], 0
    while at < SIZE:
        pages.append(part(at))
        at = pages[-1].output_copy()["next_offset"]
    assert unread(observed(*pages)) is None, "글자표 표시 때문에 크기가 달라도 끝까지 읽은 문서다"
    assert unread(observed(whole(), ran("search_output", {"handle": "a" * 64, "hits": []}))) is None
    chosen = {"output": json.dumps({"ok": True, "unit": "lines", "size_bytes": SIZE, "start_line": 1, "line_count": 5})}
    assert unread(observed(ran("read_file_chunk", chosen))) is None


def test_a_summary_is_only_unwrapped_never_made_up():
    assert json.loads(_summary_text('```json\n{"items": []}\n```')) == {"items": []}
    assert _summary_text("요약하지 못했습니다.") == "요약하지 못했습니다."
