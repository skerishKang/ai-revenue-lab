"""긴 문서 안내가 도구 설명에 있고, 같은 글이 반복된 구간 읽기도 모두 남는지 본다."""
from __future__ import annotations

import json
from pathlib import Path

from app.pc_context_compaction import PCContextCompactor
from padiem_ai_core.compaction import CompactionStore


def test_tool_guide_names_document_offsets_xlsx_sheet_range_and_preview_next_step():
    source = (Path(__file__).resolve().parents[1] / "app" / "claw_pc_query_step_driver.py").read_text(
        encoding="utf-8")
    assert "For DOCX, PDF and HWPX, offsets and length are characters of the extracted text." in source
    assert "sheet" in source and "range" in source and "xlsx_list" in source
    assert "head/tail preview with its whole size and next read step" in source


def test_compaction_keeps_equal_range_bodies_at_distinct_offsets(tmp_path):
    compactor = PCContextCompactor(store=CompactionStore(tmp_path / "dedupe.sqlite"))
    text = "같은 글이 반복됩니다"

    def page(offset):
        return {
            "tool_id": "claw.pc.read_file_chunk", "arguments": {"path": "D:/same.txt"},
            "output": {"output": json.dumps({
                "ok": True, "unit": "bytes", "offset": offset, "next_offset": offset + 5,
                "size_bytes": 10, "eof": offset == 5, "text": text,
            }, ensure_ascii=False)},
        }

    observation, later = page(0), page(5)
    compactor._sources(input_text="문서를 끝까지 읽어 줘", observations=(observation, later))
    rows = [m for m in compactor._messages if m.get("role") == "tool_result"]
    assert len(rows) == 2
    assert {json.loads(row["content"])["output"]["output"] for row in rows} == {
        observation["output"]["output"], later["output"]["output"]}
