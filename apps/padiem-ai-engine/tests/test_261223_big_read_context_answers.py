"""Large PC reads: fall back to range reading and keep context bounded."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from app import claw_pc_query_step_driver as driver_module
from app import pc_file_handler, pc_file_result
from app.claw_pc_query_step_driver import (
    PC_READ_FILE_TOOL_ID, _PC_QUERY_OWNER, _make_pc_file_handler,
    build_live_pc_query_driver,
)
from app.pc_context_compaction import PCContextCompactor
from app.pc_context_continuation import checkpoint_answer, plain_user_answer
from app.pc_read_coverage import SHORTENED_NOTE
from app.pc_tools_turn import CatalogToolCapabilities
from padiem_ai_core.agent_runtime import AgentStepContext
from padiem_ai_core.compaction import CompactionStore, HEADINGS
from padiem_ai_core.contracts import RunStatus, ToolEvent
from padiem_ai_core.tool_runtime import ToolExecutionResult, ToolHandlerError

OWNER = ("owner-a", "session-a", "padiem-chat", "device-a")
BIG_SIZE = 603_534
WINDOW_BUDGET = 600_000


def chunk_observation(offset: int, *, text: str) -> dict:
    end = min(BIG_SIZE, offset + 65_536)
    projection = {
        "ok": True, "unit": "bytes", "size_bytes": BIG_SIZE,
        "offset": offset, "next_offset": end, "eof": end >= BIG_SIZE,
        "text": text,
    }
    return {
        "tool_id": "claw.pc.read_file_chunk",
        "event": {"status": "completed"},
        "output": {
            "output": json.dumps(projection, ensure_ascii=False),
            "size_bytes": BIG_SIZE, "next_offset": end, "eof": end >= BIG_SIZE,
            "unit": "bytes",
        },
    }


def chunk_result(offset: int, *, text: str) -> ToolExecutionResult:
    return ToolExecutionResult(
        "claw.pc.read_file_chunk", chunk_observation(offset, text=text)["output"],
        ToolEvent("claw.pc.read_file_chunk", RunStatus.COMPLETED),
    )


def context(results, *, step: int, text: str = "큰 파일을 확인해 주세요."):
    return AgentStepContext.with_results(
        run_id="big-read-run", step_index=step, input_text=text, results=tuple(results))


class GrowthModel:
    """Tool-call steps with a summarizer that keeps the first chunk's fact."""

    def __init__(self):
        self.requests = []
        self.summary_calls = 0
        self.tool_steps = 0
        self.normal_prompt_sizes = []

    async def execute(self, request):
        self.requests.append(request)
        if len(request.messages) == 2:
            self.summary_calls += 1
            sources = json.loads(request.messages[-1]["content"])
            items = []
            for index, heading in enumerate(HEADINGS):
                text = "요약 " + str(index)
                for source in sources:
                    if "FACT-ALPHA-9421" in str(source.get("content", "")):
                        text = "첫 조각 사실 FACT-ALPHA-9421"
                items.append({
                    "section": heading, "text": text,
                    "source_ids": [sources[0]["id"]],
                })
            answer = {"items": items}
        else:
            self.normal_prompt_sizes.append(len(request.messages[0]["content"]))
            if self.tool_steps < 10:
                offset = self.tool_steps * 65_536
                self.tool_steps += 1
                answer = {
                    "action": "tool", "tool_id": "claw.pc.read_file_chunk",
                    "arguments": {"path": "big.txt", "offset": offset, "length": 65_536},
                }
            else:
                answer = {"action": "complete", "answer": "큰 파일 끝까지 확인했습니다."}
        return SimpleNamespace(answer=json.dumps(answer, ensure_ascii=False),
                               usage=SimpleNamespace(input_tokens=11))


def _run_ten_chunks(*, resolver, store=None):
    model = GrowthModel()
    kwargs = {"compaction_budget_resolver": resolver}
    if store is not None:
        kwargs["compaction_store"] = store
    pc_driver = build_live_pc_query_driver(
        b14_client=model, model_id="existing-model",
        model_policy={"product_tier": "free", "max_retries": 0}, **kwargs,
    )
    results = []
    for step in range(10):
        offset = step * 65_536
        body = ("FACT-ALPHA-9421 " + "OLDFIRST" * 2_500) if step == 0 else ("LATEST " + "y" * 20_000)
        results.append(chunk_result(offset, text=body))
        asyncio.run(pc_driver.next_step(context(results, step=step + 1), None))
    final = asyncio.run(pc_driver.next_step(context(results, step=11), None))
    return model, pc_driver, final


def test_ten_chunks_with_a_million_window_do_not_grow_every_prompt(tmp_path):
    store = CompactionStore(tmp_path / "archive.sqlite")
    try:
        model = GrowthModel()
        pc_driver = build_live_pc_query_driver(
            b14_client=model, model_id="existing-model",
            model_policy={"product_tier": "free", "max_retries": 0},
            compaction_store=store, compaction_token_budget=WINDOW_BUDGET,
        )
        token = _PC_QUERY_OWNER.set(OWNER)
        try:
            results = []
            for step in range(10):
                offset = step * 65_536
                body = ("FACT-ALPHA-9421 " + "OLDFIRST" * 2_500) if step == 0 else ("LATEST " + "y" * 20_000)
                results.append(chunk_result(offset, text=body))
                asyncio.run(pc_driver.next_step(context(results, step=step + 1), None))
            final = asyncio.run(pc_driver.next_step(context(results, step=11), None))
            summary_handle = next(
                message["archive_handle"]
                for message in pc_driver.get_compaction_context()._messages
                if message.get("archive_handle")
            )
            recalled = asyncio.run(pc_driver.recall_context({"handle": summary_handle}))
        finally:
            _PC_QUERY_OWNER.reset(token)
        assert model.summary_calls > 0
        assert final.answer == "큰 파일 끝까지 확인했습니다."
        assert max(model.normal_prompt_sizes) < sum(model.normal_prompt_sizes) / 2
        last_prompt = model.requests[-1].messages[0]["content"]
        assert "FACT-ALPHA-9421" in last_prompt
        assert "OLDFIRST" * 100 not in last_prompt
        assert recalled["sources"]
    finally:
        store.close()


def test_unknown_budget_still_bounds_ten_chunks(tmp_path):
    store = CompactionStore(tmp_path / "archive.sqlite")

    async def no_budget(_model):
        return None

    token = _PC_QUERY_OWNER.set(OWNER)
    try:
        model, _pc_driver, final = _run_ten_chunks(resolver=no_budget, store=store)
    finally:
        _PC_QUERY_OWNER.reset(token)
        store.close()
    assert final.answer == "큰 파일 끝까지 확인했습니다."
    assert max(model.normal_prompt_sizes) < sum(model.normal_prompt_sizes) / 2
    assert model.summary_calls > 0


def test_unknown_budget_without_archive_shrinks_instead_of_growing(monkeypatch):
    monkeypatch.delenv("PADIEM_ENGINE_LOCAL_DB", raising=False)

    async def no_budget(_model):
        return None

    token = _PC_QUERY_OWNER.set(OWNER)
    try:
        model, _pc_driver, final = _run_ten_chunks(resolver=no_budget)
    finally:
        _PC_QUERY_OWNER.reset(token)
    # Nothing could summarize what left the context, so the answer says that some of it may be missing.
    assert final.answer == "큰 파일 끝까지 확인했습니다.\n\n" + SHORTENED_NOTE
    assert max(model.normal_prompt_sizes) < sum(model.normal_prompt_sizes) / 2


def test_small_results_stay_unchanged_under_a_wide_window(tmp_path):
    store = CompactionStore(tmp_path / "archive.sqlite")
    try:
        helper = PCContextCompactor(store=store)
        called = False

        async def summarize(_messages):
            nonlocal called
            called = True
            return json.dumps({"items": []})

        def render(messages):
            return json.dumps(messages, ensure_ascii=False)

        result = asyncio.run(helper.prepare(
            input_text="작은 파일",
            observations=[{"tool_id": "claw.pc.list_files",
                           "output": {"entries": ["a.txt"]}}],
            owner_scope=OWNER, token_budget=WINDOW_BUDGET,
            render=render, summarize=summarize,
        ))
        assert result["status"] == "unchanged"
        assert not called
    finally:
        store.close()


def test_whole_read_result_missing_falls_back_to_first_chunk(monkeypatch):
    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            return {"dispatch": {"run_id": "run-big", "kind": "read",
                                 "dispatch_id": "dsp-big"}}
        if mode == "command_status":
            return {"dispatch": {"dispatch_id": "dsp-big", "run_id": "run-big",
                                 "kind": "read", "state": "done",
                                 "termination": "exited", "exit_code": 0}}
        if mode == "result":
            raise ToolHandlerError("pc_files_output_missing", "no stored answer")
        raise AssertionError(mode)

    async def first_chunk(arguments):
        assert arguments == {"path": "big.txt", "offset": 0}
        return {"output": "first range", "size_bytes": BIG_SIZE,
                "next_offset": 65_536, "eof": False, "unit": "bytes"}

    monkeypatch.setattr(pc_file_handler, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    handler = _make_pc_file_handler(
        tool_id=PC_READ_FILE_TOOL_ID, op="read", service=object(),
        request_factory=lambda *a, **k: None, secret="s" * 40,
        first_chunk=first_chunk,
    )
    token = _PC_QUERY_OWNER.set(("sub_" + "a" * 32, "run-big", "padiem-chat", "device-a"))
    try:
        result = asyncio.run(handler({"path": "big.txt"}))
    finally:
        _PC_QUERY_OWNER.reset(token)
    assert result["continued"] is True
    assert result["why"] == "file_over_single_read_cap"
    assert result["next_offset"] == 65_536


def test_invalid_model_answer_after_chunks_gives_plain_progress():
    class ProseModel:
        async def execute(self, _request):
            return SimpleNamespace(answer=(
                '여기까지 첫 조각 사실 FACT-ALPHA-9421을 확인했습니다.'
            ))

    pc_driver = build_live_pc_query_driver(
        b14_client=ProseModel(), model_id="existing-model",
        compaction_token_budget=WINDOW_BUDGET,
    )
    result = chunk_result(0, text="FACT-ALPHA-9421 " + "y" * 20_000)
    token = _PC_QUERY_OWNER.set(OWNER)
    try:
        decision = asyncio.run(pc_driver.next_step(
            context([result], step=1, text="큰 파일을 읽어 주세요."), None))
    finally:
        _PC_QUERY_OWNER.reset(token)
    assert "FACT-ALPHA-9421" in decision.answer
    assert "603,534" in decision.answer and "65,536" in decision.answer
    for forbidden in ("claw.pc.", "tool_id", "output_ref", '{"'):
        assert forbidden not in decision.answer


def test_checkpoint_and_user_answer_are_plain_unless_code_is_requested():
    observation = {
        "tool_id": "claw.pc.read_file_chunk",
        "event": {"status": "completed"},
        "output": chunk_observation(65_536, text="x")["output"],
    }
    answer = checkpoint_answer([observation], reason="model_response_not_json")
    assert "여기까지 확인했습니다." in answer
    assert "131,072" in answer and "603,534" in answer
    assert "실패" not in answer
    for forbidden in ("claw.pc.", "tool_id", '{"'):
        assert forbidden not in answer
    raw_json = json.dumps({"ok": True, "unit": "bytes", "size_bytes": 10,
                           "offset": 0, "next_offset": 10, "eof": True,
                           "text": "print('hi')\n"}, ensure_ascii=False)
    assert plain_user_answer(raw_json, user_text="파일 내용을 보여줘").strip() == "print('hi')"
    link_line = "자세한 내용은 [package.json](https://example.invalid/package.json) 참고"
    assert plain_user_answer(link_line) == link_line
    file_json = json.dumps({"action": "build", "unit": "ms", "json": True,
                            "next_offset": 3, "items": [1, 2]}, ensure_ascii=False)
    assert plain_user_answer(file_json, user_text="파일 내용을 보여줘") == file_json
    code_answer = "def f():\n    return {'tool_id': 'sample'}"
    assert plain_user_answer(code_answer, user_text="코드를 그대로 보여줘") == code_answer
    assert plain_user_answer(code_answer, user_text="파일을 설명해줘") == code_answer


def test_catalog_budget_reads_the_proven_admin_rows_when_secret_exists():
    calls = []

    class Binding:
        async def fetch(self, request):
            calls.append(request)

            async def text():
                return json.dumps({"catalog": [{
                    "id": "selected/model", "context_window": 1_000_000,
                    "tags": ["tools"], "pilot_available": True,
                }]})
            return SimpleNamespace(status=200, text=text)

    def factory(url, **options):
        return SimpleNamespace(js_object=SimpleNamespace(url=url, **options))

    reader = CatalogToolCapabilities(Binding(), factory, proof_secret="p" * 40)
    assert asyncio.run(reader.context_budget("selected/model")) == 1_000_000
    assert calls[0].url == "https://b14.internal/api/pilot/admin/models"
    assert "X-Padiem-B14-Proof" in calls[0].headers
    assert "X-Padiem-B14-Time" in calls[0].headers
