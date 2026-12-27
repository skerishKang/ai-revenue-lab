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
from padiem_ai_core.pc_chunk_result import pc_chunk_projection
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


def part(offset, raw=RAW, length=PART):
    """PC가 돌려준 구간 하나를 실제 검사에 통과시켜, 엔진이 모델에게 주는 모양으로 만든다."""
    end = min(len(raw), offset + length)
    while end < len(raw) and raw[end] & 0xC0 == 0x80:
        end += 1
    page = {"ok": True, "unit": "bytes", "size_bytes": len(raw), "offset": offset, "next_offset": end,
            "eof": end >= len(raw), "text": raw[offset:end].decode()}
    page = pc_chunk_projection(json.dumps(page, ensure_ascii=False), offset=offset, length=length)
    return ran("read_file_chunk", {
        "output": json.dumps(page, ensure_ascii=False, separators=(",", ":")), "next_offset": end, "eof": page["eof"]})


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


class Script:
    """정한 차례대로 부르고 끝낸다. 부른 횟수를 센다."""

    def __init__(self, *reads):
        self.reads, self.calls, self.told = list(reads), 0, 0

    async def execute(self, request):
        self.calls += 1
        self.told += "pc_document_unfinished" in request.messages[-1]["content"]
        step = self.reads.pop(0) if self.reads else {"action": "complete", "answer": "읽었습니다."}
        return SimpleNamespace(answer=json.dumps(step, ensure_ascii=False), usage=None)


def asks(tool, path, **arguments):
    return {"action": "tool", "tool_id": "claw.pc." + tool, "arguments": {"path": path, **arguments}}


def one_by_one(files, *reads):
    """(모델 부름 횟수, 더 읽으라고 알린 횟수, 답). ``files``는 PC에 있는 파일이다."""
    model = Script(*reads)
    driver = build_live_pc_query_driver(
        b14_client=model, model_id="m", model_policy={"product_tier": "free", "max_retries": 0},
        tool_arguments={"files": {}})

    def result(invocation):
        raw, given = files[invocation.arguments["path"]], invocation.arguments
        if invocation.tool_id.endswith("read_file_chunk"):
            return part(given["offset"], raw, given.get("length", PART))
        text = raw.decode()
        if len(text) <= 4096:  # 이보다 길면 앞뒤만 보인다
            return ran("read_file", {"output": text, "content": text, "content_bytes": len(raw)})
        ref = {"handle": "b" * 64, "size": len(raw), "head": text[:1600], "tail": text[-2400:], "truncated": True}
        return ran("read_file", {"output": ref["head"] + "\n...\n" + ref["tail"], "output_ref": ref,
                                 "content_bytes": len(raw)})

    async def go():
        results = []
        for step in range(1, 30):
            decision = await driver.next_step(AgentStepContext.with_results(
                run_id="r", step_index=step, input_text=ASK, results=tuple(results)), None)
            if decision.invocation is None:
                return decision.answer
            results.append(result(decision.invocation))

    token = _PC_QUERY_OWNER.set(OWNER)
    try:
        answer = asyncio.run(go())
    finally:
        _PC_QUERY_OWNER.reset(token)
    return model.calls, model.told, answer


SHORT, EVEN, LONG = "짧은 메모입니다.\r\n".encode(), b"a" * PART, b"b" * (PART * 2 + 10)
FILES = {"a.txt": SHORT, "b.txt": SHORT * 3, "c.txt": SHORT * 2, "빈.txt": b"", "딱.txt": EVEN, "두배.txt": EVEN * 2,
         "긴.txt": LONG, "다른긴.txt": b"c" * len(LONG)}
ALL_OF = {name: [asks("read_file_chunk", name, offset=at) for at in (0, PART, PART * 2)] for name in ("긴.txt", "다른긴.txt")}


@pytest.mark.parametrize("reads", [
    pytest.param([asks("read_file", "a.txt")], id="one-short-file"),
    pytest.param([asks("read_file", name) for name in ("a.txt", "b.txt", "c.txt")], id="three-short-files"),
    pytest.param([asks("read_file_chunk", name, offset=0) for name in ("a.txt", "b.txt", "c.txt")], id="three-in-ranges"),
    pytest.param([asks("read_file", "빈.txt")], id="empty-file"),
    pytest.param([asks("read_file_chunk", "빈.txt", offset=0)], id="empty-file-in-ranges"),
    pytest.param([asks("read_file_chunk", "딱.txt", offset=0)], id="exactly-one-range"),
    pytest.param([asks("read_file", "두배.txt"), *(
        asks("read_file_chunk", "두배.txt", offset=at) for at in (0, PART))], id="exactly-two-ranges"),
    pytest.param([asks("read_file", "긴.txt"), *ALL_OF["긴.txt"]], id="long-file-to-its-end"),
    pytest.param([*ALL_OF["긴.txt"], *ALL_OF["다른긴.txt"]], id="two-long-files-one-by-one"),
])
def test_what_was_read_to_its_end_costs_no_extra_model_call(reads):
    assert one_by_one(FILES, *reads) == (len(reads) + 1, 0, "읽었습니다.")


@pytest.mark.parametrize("reads", [
    [asks("read_file_chunk", "긴.txt", offset=0, length=2048)],
    [asks("read_file_chunk", "긴.txt", offset=5000, length=2048)],
    [asks("read_file", "긴.txt"), asks("read_file_chunk", "긴.txt", offset=0, length=2048)],
], ids=["from-the-start", "from-the-middle", "after-a-look"])
def test_a_range_that_was_chosen_is_not_asked_about_again(reads):
    calls, told, answer = one_by_one(FILES, *reads)
    assert (calls, told) == (len(reads) + 1, 0)
    assert "2,048바이트" in answer and "끝부분" not in answer


@pytest.mark.parametrize("reads", [
    [asks("read_file", "긴.txt")], [asks("read_file_chunk", "긴.txt", offset=0)],
    [*ALL_OF["긴.txt"], asks("read_file_chunk", "다른긴.txt", offset=0)],
], ids=["only-looked", "first-range", "second-file-of-the-same-size"])
def test_a_member_who_asked_about_the_beginning_costs_one_more_call(reads):
    """회원이 앞부분만 물었다. 한 번만 더 묻고 끝나며, 어디까지 읽었는지는 답에 있다."""
    calls, told, answer = one_by_one(FILES, *reads)
    assert (calls, told) == (len(reads) + 2, 1)
    assert answer.startswith("읽었습니다.") and f"{len(LONG):,}바이트 문서" in answer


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
