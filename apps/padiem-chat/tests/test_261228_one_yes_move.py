"""라: 옮길 파일을 못 정한 채 도구 없이 끝난 차례가 실패 문구가 되지 않는다."""
from __future__ import annotations

from _support.pc_change_rig import Changing, DONE


def test_unsettled_move_asks_what_is_needed(monkeypatch, tmp_path):
    """옮길 파일을 못 정했으면 '저장하지 못했어요'가 아니라 필요한 경로를 묻는다."""
    steps = [{"action": "complete", "answer": "어떤 견적서 파일을 옮길까요?"}, DONE]
    pc = Changing(monkeypatch, tmp_path, "move", steps)

    async def scene():
        async with pc.running():
            return await pc.ask("견적서를 그 폴더로 옮겨 줘")

    import asyncio
    said, last = asyncio.run(asyncio.wait_for(scene(), 60))
    assert "저장하지 못했어요" not in said, (said, last)
    assert "했습니다" not in said, (said, last)
    assert last["turn_status"] in ("needs_info", "needs_confirmation")
