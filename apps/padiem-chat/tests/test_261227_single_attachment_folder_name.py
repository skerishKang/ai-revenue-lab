"""한 첨부 저장에서 폴더와 새 이름을 함께 적은 경우의 경로.

경로는 지어낸 값만 쓴다. 기록 저장소와 결과 경로는 실제 코드이고 PC만 대역이다.
"""
from __future__ import annotations

import asyncio

import pytest

from app import oracle_mesh_read_return_routes as routes
from app.chat_attachment_pc_paths import (
    NEED_PATH, _pick_attachment_path, plan_attachment_paths, plan_question,
)

from _support.pc_attachment_save import PcSave, attached

ROOT = [{"label": "job", "path": "C:/work/job"}]
QUOTED_ROOT = [{"label": "job에", "path": "C:/work/job에"}]
FOLDER = r"C:\work\job"


def _pc(monkeypatch, *, confirm_writes, roots=ROOT):
    pc = PcSave(monkeypatch, confirm_writes=confirm_writes)

    async def folders(request, *, selected_device_id, **_kwargs):
        return {"authorized": True, "roots": [dict(root) for root in roots],
                "target": {"node_ref": "node//test", "device_id": selected_device_id}}, None

    monkeypatch.setattr(routes, "_engine_pc_files_target", folders)
    return pc


@pytest.mark.parametrize("text,expected", [
    (f"이 파일을 내 PC {FOLDER}에 첨부사본.txt로 저장해 줘", "C:\\work\\job\\첨부사본.txt"),
    (f"이 파일을 내 PC {FOLDER}에 저장해 줘", "C:\\work\\job\\첨부.txt"),
    (f"이 파일을 {FOLDER}\\첨부사본.txt로 저장해 줘", "C:\\work\\job\\첨부사본.txt"),
    (f"이 파일을 {FOLDER}\\첨부사본.txt에 저장해 줘", "C:\\work\\job\\첨부사본.txt"),
    ("문서 폴더에 첨부사본.txt로 저장해 줘", "문서/첨부사본.txt"),
])
def test_single_attachment_path_uses_folder_and_new_name(text, expected):
    roots = [*ROOT, {"label": "문서", "path": "D:/문서"}]
    assert plan_attachment_paths(roots, text, ["첨부.txt"]) == ([expected], None)


def test_quoted_path_with_particle_ending_keeps_the_literal_folder():
    roots = QUOTED_ROOT
    text = "'C:\\work\\job에\\첨부.txt'에 저장해 줘"
    assert _pick_attachment_path(roots, text, "원본.txt") == "C:\\work\\job에\\첨부.txt"
    assert plan_attachment_paths(roots, "'C:\\work\\job에'에 첨부사본.txt로 저장해 줘",
                                 ["첨부.txt"]) == (["C:\\work\\job에\\첨부사본.txt"], None)


def test_ambiguous_folder_particle_asks_instead_of_saving():
    roots = ROOT
    text = "C:\\work\\job\\하위에 첨부사본.txt로 저장해 줘"
    assert _pick_attachment_path(roots, text, "첨부.txt") is None
    assert plan_attachment_paths(roots, text, ["첨부.txt"]) == ([], NEED_PATH)
    assert "저장할 경로" in plan_question(NEED_PATH)


@pytest.mark.parametrize("confirm_writes", [True, False])
def test_question_shows_the_exact_destination_that_yes_saves(monkeypatch, confirm_writes):
    pc = _pc(monkeypatch, confirm_writes=confirm_writes)
    text = f"이 파일을 내 PC {FOLDER}에 첨부사본.txt로 저장해 줘"

    async def turn():
        asked = await pc.ask(text, attached("첨부.txt"))
        return asked, (await pc.reply() if asked["turn_status"] == "needs_confirmation" else None)

    asked, done = asyncio.run(turn())
    expected = "C:/work/job/첨부사본.txt"
    assert expected in asked["answer"].replace("\\", "/")
    assert "에에" not in asked["answer"]
    if confirm_writes:
        assert asked["turn_status"] == "needs_confirmation"
        assert done["turn_status"] == "complete"
        assert pc.saved_paths() == ["첨부사본.txt"]
        assert expected in done["answer"]
    else:
        assert asked["turn_status"] == "complete"
        assert pc.saved_paths() == ["첨부사본.txt"]
        assert expected in asked["answer"]


def test_several_attachments_keep_the_existing_path_rule():
    roots = [{"label": "문서", "path": "D:/문서"}]
    assert plan_attachment_paths(roots, "첨부를 문서 폴더에 저장해줘",
                                 ["a.txt", "b.txt"]) == (["문서/a.txt", "문서/b.txt"], None)
