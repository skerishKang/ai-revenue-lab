"""계획 카드의 '네' 한 번으로 적힌 폴더 만들기와 옮기기를 끝까지 하는지 본다.

가짜 모델과 가짜 PC를 Chat·Engine 실제 길로 이어 돌린다. PC 셸이 있으면
시험 폴더에서 실제 명령을 실행한다.
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from _support import external_ai_rig as external
from _support.pc_change_rig import Changing, DONE, FILE, MOVED, OTHER, only_linked, step

pytestmark = pytest.mark.no_model
REQUEST = "보고서 폴더의 파일 20개를 종류별 폴더로 나눠 줘"
FOLDERS = ["보고서/문서", "보고서/이미지", "보고서/자료"]


class LinkedPc(Changing):
    def __init__(self, *args):
        super().__init__(*args)
        only_linked(self)


def card(text):
    return '```a2ui\n{"card":"confirm","text":%s}\n```' % json.dumps(text, ensure_ascii=False)


def plan_card(folders, moves, extra=()):
    lines = ["다음 계획을 진행할까요?"]
    lines += [f"{n}. `{folder}` 폴더를 만들까요?" for n, folder in enumerate(folders, 1)]
    start = len(folders)
    lines += [f"{start + n}. `{src}`를 `{dst}`로 옮길까요?"
              for n, (src, dst) in enumerate(moves, 1)]
    lines += list(extra)
    return card("\n".join(lines))


def twenty_moves():
    moves = []
    for index in range(20):
        folder = FOLDERS[index % len(FOLDERS)].split("/", 1)[1]
        src = f"보고서/파일{index}.txt"
        moves.append((src, f"보고서/{folder}/파일{index}.txt"))
    return moves


def seed(pc, count, skip=()):
    for index in range(count):
        if index not in skip:
            (pc.disk / f"파일{index}.txt").write_text(f"내용 {index}", encoding="utf-8")


def tree(pc):
    return sorted(str(path.relative_to(pc.disk)).replace("\\", "/") for path in pc.disk.rglob("*"))


async def play(pc, first_text, reply="네"):
    async with pc.running():
        pc.text, pc.talks = first_text, True
        _said, first = await pc.ask(REQUEST)
        pc.talks = False
        return await pc.ask(reply, first["conversation_id"])


def test_twenty_file_plan_finishes_on_one_yes(monkeypatch, tmp_path):
    moves = twenty_moves()
    pc = LinkedPc(monkeypatch, tmp_path, "mkdir", [DONE, DONE, DONE, DONE])
    seed(pc, 20)
    said, last = asyncio.run(asyncio.wait_for(
        play(pc, plan_card(FOLDERS, moves)), 150))
    assert last["turn_status"] == "complete", (said, last)
    assert "폴더 3개를 만들고 파일 20개를 옮겼습니다" in said
    assert "문서/파일0.txt" in tree(pc) and "이미지/파일1.txt" in tree(pc)
    assert "자료/파일2.txt" in tree(pc) and "파일19.txt" not in tree(pc)
    moved = [path for path in tree(pc) if path.endswith(".txt")
             and path.split("/")[0] in {"문서", "이미지", "자료"}]
    assert len(moved) == 20


def test_failure_at_seventh_move_reports_six_moved(monkeypatch, tmp_path):
    moves = twenty_moves()
    pc = LinkedPc(monkeypatch, tmp_path, "mkdir", [DONE, DONE, DONE])
    seed(pc, 20, skip={6})
    said, last = asyncio.run(asyncio.wait_for(
        play(pc, plan_card(FOLDERS, moves)), 150))
    assert last["turn_status"] == "failed", (said, last)
    assert "파일 6개만 옮겼습니다" in said
    assert "`보고서/파일6.txt`" in said and "옮기지 못했습니다" in said
    assert "20개를 옮겼습니다" not in said
    moved = [path for path in tree(pc) if path.endswith(".txt")
             and path.split("/")[0] in {"문서", "이미지", "자료"}]
    assert len(moved) == 6 and "문서/파일6.txt" not in moved
    assert "파일7.txt" in tree(pc)


def test_unplanned_file_stops_and_asks(monkeypatch, tmp_path):
    card_text = plan_card(["보고서/문서"], [(FILE, MOVED)])
    pc = LinkedPc(monkeypatch, tmp_path, "mkdir", [
        step("move", path=OTHER, destination="보고서/문서/다른 글.txt"), DONE, DONE])
    (pc.disk / "다른 글.txt").write_text("다른", encoding="utf-8")
    before = tree(pc)
    said, last = asyncio.run(asyncio.wait_for(play(pc, card_text), 120))
    assert last["turn_status"] == "needs_confirmation", (said, last)
    assert "계획에 없는 동작" in said and "다른 글.txt" in said and "옮길까요?" in said
    assert (tree(pc), pc.saved) == (before, [])


def test_delete_in_plan_stops_and_asks(monkeypatch, tmp_path):
    extra = [f"4. `{FILE}` 파일을 지울까요?"]
    card_text = plan_card(["보고서/문서"], [(FILE, MOVED)], extra)
    pc = LinkedPc(monkeypatch, tmp_path, "mkdir", [DONE, DONE, DONE])
    before = tree(pc)
    said, last = asyncio.run(asyncio.wait_for(play(pc, card_text), 120))
    assert last["turn_status"] == "needs_confirmation", (said, last)
    assert "지우기" in said and "지울까요?" in said
    assert (tree(pc), pc.saved) == (before, [])


def test_owner_stop_halts_remaining_plan_actions(monkeypatch, tmp_path):
    moves = [(f"보고서/파일{index}.txt", f"보고서/문서/파일{index}.txt") for index in range(5)]
    pc = LinkedPc(monkeypatch, tmp_path, "mkdir", [DONE, DONE, DONE])
    seed(pc, 5)
    held_name = "_stand_in" if external.SHELL is None else "_run"
    held = getattr(external, held_name)
    release = threading.Event()

    def hold_until_cancel(command, disk):
        release.wait(5)
        return held(command, disk)

    monkeypatch.setattr(external, held_name, hold_until_cancel)

    async def scene():
        async with pc.running():
            pc.text, pc.talks = plan_card(["보고서/문서"], moves), True
            _said, first = await pc.ask(REQUEST)
            pc.talks = False
            asking = asyncio.ensure_future(pc.ask("네", first["conversation_id"]))
            for _ in range(300):
                rows = pc.db.execute(
                    "SELECT run_id FROM oracle_mesh_dispatch ORDER BY rowid").fetchall()
                if rows:
                    try:
                        stopped = await pc.member("POST", "/api/pc/cancel", json={"run_id": rows[0]["run_id"]})
                        assert stopped.status_code == 200, stopped.text
                    finally:
                        release.set()
                    break
                await asyncio.sleep(0.02)
            release.set()
            return await asking

    said, last = asyncio.run(asyncio.wait_for(scene(), 150))
    assert "그만" in said and "멈췄습니다" in said, (said, last)
    assert "아직 아무것도 바꾸지 않았습니다" in said
    assert len(pc.saved) < 6 and len([p for p in tree(pc) if p.startswith("문서/")]) < 5


def test_single_file_change_is_unchanged(monkeypatch, tmp_path):
    card_text = card(f"`{FILE}` 파일을 `{MOVED}`로 옮길까요?")
    pc = LinkedPc(monkeypatch, tmp_path, "move", [step("move"), DONE, DONE])
    said, last = asyncio.run(asyncio.wait_for(play(pc, card_text), 120))
    assert last["turn_status"] == "complete", (said, last)
    assert said.startswith("했습니다.")
    assert pc.folder() == {"새이름.txt": "처음 글"} and len(pc.saved) == 1


def test_text_only_card_reissues_action_card_then_runs_all(monkeypatch, tmp_path):
    moves = twenty_moves()
    lines = [f"{n}. `{folder}` 폴더를 만들까요?" for n, folder in enumerate(FOLDERS, 1)]
    start = len(FOLDERS)
    lines += [f"{start + n}. `{src}`를 `{dst}`로 옮길까요?"
              for n, (src, dst) in enumerate(moves, 1)]
    body = "다음 계획으로 진행하겠습니다." + chr(10) + chr(10).join(lines)
    only_text = ("```a2ui" + chr(10)
                 + '{"card":"confirm","text":"위 계획대로 폴더를 만들고 파일 20개를 종류별 폴더로 옮길까요?","yes":"네, 진행","no":"아니요"}'
                 + chr(10) + "```")
    pc = LinkedPc(monkeypatch, tmp_path, "mkdir", [DONE, DONE, DONE, DONE])
    seed(pc, 20)

    async def scene():
        async with pc.running():
            pc.text, pc.talks = body + chr(10) + chr(10) + only_text, True
            _said, first = await pc.ask(REQUEST)
            pc.talks = False
            again, second = await pc.ask("네, 진행", first["conversation_id"])
            assert second["turn_status"] == "needs_confirmation", (again, second)
            assert "```a2ui" in again and "보고서/파일0.txt" in again
            assert len([path for path in tree(pc) if path.endswith(".txt")
                        and path.split("/")[0] in {"문서", "이미지", "자료"}]) == 0
            final, last = await pc.ask("네, 진행", first["conversation_id"])
            return again, final, last

    _again, final, last = asyncio.run(asyncio.wait_for(scene(), 150))
    assert last["turn_status"] == "complete", (final, last)
    assert "폴더 3개를 만들고 파일 20개를 옮겼습니다" in final
    moved = [path for path in tree(pc) if path.endswith(".txt")
             and path.split("/")[0] in {"문서", "이미지", "자료"}]
    assert len(moved) == 20 and "파일19.txt" not in tree(pc)
