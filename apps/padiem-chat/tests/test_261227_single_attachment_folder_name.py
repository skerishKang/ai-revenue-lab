"""한 첨부 저장에서 폴더와 새 이름을 함께 적은 경우의 경로.

경로는 지어낸 값만 쓴다. 기록 저장소와 결과 경로는 실제 코드이고 PC만 대역이다.
"""
from __future__ import annotations

import asyncio

import pytest

from app import oracle_mesh_read_return_routes as routes
from app.chat_attachment_pc_paths import (
    NEED_PATH, _pick_attachment_path, plan_attachment_paths, plan_question,
    single_attachment_needs_confirmation,
)

from _support.pc_attachment_save import PcSave, attached

WORK_ROOT = [{"label": "work", "path": "C:/work"}]
DRIVE_ROOT = [{"label": "C", "path": "C:/"}]
ROOTS = (WORK_ROOT, DRIVE_ROOT)


def _pc(monkeypatch, *, confirm_writes, roots):
    pc = PcSave(monkeypatch, confirm_writes=confirm_writes)

    async def folders(request, *, selected_device_id, **_kwargs):
        return {"authorized": True, "roots": [dict(root) for root in roots],
                "target": {"node_ref": "node//test", "device_id": selected_device_id}}, None

    monkeypatch.setattr(routes, "_engine_pc_files_target", folders)
    return pc


@pytest.mark.parametrize("roots", ROOTS, ids=["registered-folder", "whole-drive"])
@pytest.mark.parametrize("text,expected,ask", [
    ("이 파일을 내 PC C:\\work\\a\\job에 첨부사본.txt로 저장해 줘", "C:\\work\\a\\job\\첨부사본.txt", True),
    ("이 파일을 내 PC C:\\work\\a\\job에 저장해 줘", "C:\\work\\a\\job\\첨부.txt", True),
    ("이 파일을 내 PC C:\\work\\a\\자료에 저장해 줘", "C:\\work\\a\\자료\\첨부.txt", True),
    ("이 파일을 C:\\work\\a\\job\\첨부사본.txt로 저장해 줘", "C:\\work\\a\\job\\첨부사본.txt", False),
    ("이 파일을 C:\\work\\a\\job에다가 첨부사본.txt로 저장해 줘", "C:\\work\\a\\job\\첨부사본.txt", True),
    ("이 파일을 C:\\work\\a\\job에다 첨부사본.txt로 저장해 줘", "C:\\work\\a\\job\\첨부사본.txt", True),
    ("이 파일을 C:\\work\\a\\job으로 저장해 줘", "C:\\work\\a\\job\\첨부.txt", True),
    ("이 파일을 'C:\\work\\a\\job에'에 저장해 줘", "C:\\work\\a\\job에\\첨부.txt", False),
    ("이 파일을 'C:\\work\\a\\job에'에 첨부사본.txt로 저장해 줘", "C:\\work\\a\\job에\\첨부사본.txt", False),
])
def test_particle_rules_choose_the_whole_destination(roots, text, expected, ask):
    assert plan_attachment_paths(roots, text, ["첨부.txt"]) == ([expected], None)
    assert _pick_attachment_path(roots, text, "첨부.txt") == expected
    assert expected.rsplit("\\", 1)[-1] != "job에"
    assert single_attachment_needs_confirmation(roots, text, ["첨부.txt"]) is ask


@pytest.mark.parametrize("roots", ROOTS, ids=["registered-folder", "whole-drive"])
@pytest.mark.parametrize("text", [
    "이 파일을 C:\\work\\거래처 폴더에 저장해 줘",
    "이 파일을 C:\\work\\자료 안에 저장해 줘",
    "이 파일을 C:\\work\\a\\job에",
    "이 파일을 C:\\work\\a\\job에 하나.txt, 둘.txt로 저장해 줘",
])
def test_unclear_paths_ask(roots, text):
    assert plan_attachment_paths(roots, text, ["첨부.txt"]) == ([], NEED_PATH)
    assert _pick_attachment_path(roots, text, "첨부.txt") is None


@pytest.mark.parametrize("roots", ROOTS, ids=["registered-folder", "whole-drive"])
@pytest.mark.parametrize("confirm_writes", [True, False])
@pytest.mark.parametrize("text,expected,saved", [
    ("이 파일을 내 PC C:\\work\\a\\job에 첨부사본.txt로 저장해 줘",
     "C:/work/a/job/첨부사본.txt", "a/job/첨부사본.txt"),
    ("이 파일을 내 PC C:\\work\\a\\job에 저장해 줘",
     "C:/work/a/job/첨부.txt", "a/job/첨부.txt"),
    ("이 파일을 내 PC C:\\work\\a\\자료에 저장해 줘",
     "C:/work/a/자료/첨부.txt", "a/자료/첨부.txt"),
])
def test_deeper_particle_is_always_confirmed_and_matches_the_save(
    monkeypatch, roots, confirm_writes, text, expected, saved,
):
    pc = _pc(monkeypatch, confirm_writes=confirm_writes, roots=roots)

    async def turn():
        asked = await pc.ask(text, attached("첨부.txt"))
        assert asked["turn_status"] == "needs_confirmation"
        assert expected in asked["answer"].replace("\\", "/")
        assert "에에" not in asked["answer"]
        assert pc.sent == []
        return await pc.reply()

    done = asyncio.run(turn())
    assert done["turn_status"] == "complete"
    assert pc.saved_paths() == [("work/" if roots is DRIVE_ROOT else "") + saved]
    assert expected in done["answer"]
    assert "job에" not in pc.saved_paths()[0]


@pytest.mark.parametrize("confirm_writes", [True, False])
def test_root_particle_and_quoted_folder_need_no_extra_question(monkeypatch, confirm_writes):
    for text, expected, saved in (
        ("이 파일을 내 PC C:\\work에 첨부사본.txt로 저장해 줘",
         "C:/work/첨부사본.txt", "첨부사본.txt"),
        ("이 파일을 내 PC 'C:\\work\\a\\job에'에 저장해 줘",
         "C:/work/a/job에/첨부.txt", "a/job에/첨부.txt"),
    ):
        pc = _pc(monkeypatch, confirm_writes=confirm_writes, roots=WORK_ROOT)

        async def turn():
            asked = await pc.ask(text, attached("첨부.txt"))
            assert expected in asked["answer"].replace("\\", "/")
            return asked, (await pc.reply() if asked["turn_status"] == "needs_confirmation" else None)

        asked, done = asyncio.run(turn())
        if confirm_writes:
            assert asked["turn_status"] == "needs_confirmation"
            assert done["turn_status"] == "complete"
        else:
            assert asked["turn_status"] == "complete"
        assert pc.saved_paths() == [saved]


def test_two_new_names_and_label_rule_are_unchanged():
    roots = [*WORK_ROOT, {"label": "문서", "path": "D:/문서"}]
    assert plan_attachment_paths(
        roots, "C:\\work\\a\\job에 하나.txt, 둘.txt로 저장해 줘", ["첨부.txt"],
    ) == ([], NEED_PATH)
    assert plan_attachment_paths(
        roots, "문서 폴더에 첨부사본.txt로 저장해 줘", ["첨부.txt"],
    ) == (["문서/첨부사본.txt"], None)
    assert plan_attachment_paths(
        roots, "첨부를 문서 폴더에 저장해줘", ["a.txt", "b.txt"],
    ) == (["문서/a.txt", "문서/b.txt"], None)
    assert "저장할 경로" in plan_question(NEED_PATH)
