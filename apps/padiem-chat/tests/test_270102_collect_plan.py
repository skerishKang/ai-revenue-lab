"""여러 파일 정리: 모델이 어떤 모양으로 내놓아도 카드 한 장, '네' 한 번에 끝까지.

가짜 모델(짜 놓은 단계)과 가짜 PC를 Chat·Engine 실제 길로 이어 돌린다.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading

import pytest

import test_270102_together_practice as practice

pytestmark = pytest.mark.no_model
REQUEST = "이 폴더의 파일을 종류별 폴더로 나눠 줘"
DONE_ANSWER = {"action": "complete", "answer": "다 옮겼습니다."}


def _step(tool_id, **arguments):
    return practice._tool(tool_id, "files_write", **arguments)


LIST = _step("claw.pc.list_files", path=".")


def _changes():
    folders, moves = practice._plan_groups()
    return ([("mkdir", {"path": folder}) for folder in folders]
            + [("move", {"path": src, "destination": dst}) for src, dst in moves])


def _one(change):
    op, arguments = change
    return _step("claw.pc.mkdir" if op == "mkdir" else "claw.pc.move_file", **arguments)


def _batch(changes):
    return _step("claw.pc.batch", stop_on_error=True,
                 operations=[{"op": op, **arguments} for op, arguments in changes])


def _pc(monkeypatch, tmp_path, steps):
    pc = practice.TogetherPc(monkeypatch, tmp_path, "mkdir", steps)
    for entry in pc.chat.state.pc_device_pairing_store.links:
        entry["roots"] = [root for root in entry["roots"] if root.get("label") == "보고서"]
    (pc.disk / "메모.txt").unlink()
    practice._seed_kind_files(pc)

    async def stream_text_auto(_messages, *, tools=(), **_options):
        if "files_write" in [tool.name for tool in tools]:
            yield practice._call("files_write")
            return
        yield practice.event(delta_content=pc.text)
        yield practice.event(done=True)

    pc.model.stream_text_auto = stream_text_auto
    return pc


def _card(text):
    found = re.search(r"```a2ui\s*([\s\S]*?)```", text)
    return json.loads(found.group(1)) if found else None


def _play(pc, reply="네", request=REQUEST, during=None):
    async def scene():
        async with pc.running():
            before = practice._tree(pc)
            first, first_last = await pc.ask(request)
            assert practice._tree(pc) == before, "nothing may change before the yes"
            if reply is None:
                return first, first_last, None, None
            asking = asyncio.ensure_future(pc.ask(reply, first_last["conversation_id"]))
            if during is not None:
                await during()
            second, last = await asking
            return first, first_last, second, last

    return asyncio.run(asyncio.wait_for(scene(), 200))


def _moved(pc):
    return [path for path in practice._tree(pc)
            if "/" in path and path.split("/")[0] in {"문서", "엑셀", "텍스트", "이미지"}]


SHAPES = {
    "one_at_a_time": lambda c: [LIST, *map(_one, c), DONE_ANSWER],
    "all_at_once": lambda c: [LIST, _batch(c), DONE_ANSWER],
    "words_first": lambda c: [LIST, {"action": "complete", "answer": "문서, 엑셀, 텍스트, 이미지로 나눌게요."},
                              _batch(c), DONE_ANSWER],
    "same_action_twice": lambda c: [LIST, _one(c[0]), _one(c[0]), *map(_one, c[1:]), _one(c[-1]), DONE_ANSWER],
    "reads_in_between": lambda c: [LIST, *map(_one, c[:6]),
                                   _step("claw.pc.read_file", path="보고서/메모1.txt"), *map(_one, c[6:]), DONE_ANSWER],
    "never_finishes": lambda c: [LIST, _batch(c), _one(c[0]), _one(c[0])],
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_every_shape_gives_the_same_card_and_one_yes_finishes(monkeypatch, tmp_path, shape):
    pc = _pc(monkeypatch, tmp_path, SHAPES[shape](_changes()))
    first, first_last, second, last = _play(pc)
    print("CARD", shape, _card(first)["text"] if _card(first) else first)
    assert first_last["turn_status"] == "needs_confirmation", first
    text = _card(first)["text"]
    assert "만들 폴더 4개: 문서, 엑셀, 텍스트, 이미지" in text and "옮길 파일 20개" in text
    assert "- 텍스트 폴더로 8개: 메모1.txt, 메모2.txt, 메모3.txt, 메모4.txt 외 4개" in text
    assert "계획에 없어" not in text and len(_card(first)["plan"]["rows"]) == 24
    assert last["turn_status"] == "complete", (second, last)
    assert "폴더 4개를 만들고 파일 20개를 옮겼습니다" in second, second
    assert len(_moved(pc)) == 20


def test_words_only_twice_changes_nothing(monkeypatch, tmp_path):
    words = {"action": "complete", "answer": "종류별로 나누면 됩니다."}
    pc = _pc(monkeypatch, tmp_path, [LIST, words, words])
    first, first_last, _second, _last = _play(pc, reply=None)
    print("WORDS", first_last.get("turn_status"), first)
    assert _card(first) is None and not _moved(pc)


def test_stopping_after_eight_says_what_is_left_out(monkeypatch, tmp_path):
    changes = _changes()[:8]
    pc = _pc(monkeypatch, tmp_path, [LIST, *map(_one, changes), DONE_ANSWER])
    first, _first_last, second, last = _play(pc)
    text = _card(first)["text"]
    print("CARD eight", text)
    assert "옮길 파일 4개" in text and "파일 16개는 계획에 없어" in text and "다 옮겼" not in first
    assert last["turn_status"] == "complete", (second, last)
    assert "폴더 4개를 만들고 파일 4개를 옮겼습니다" in second and len(_moved(pc)) == 4


def test_the_production_shape_of_one_folder_then_words_asks_that_folder(monkeypatch, tmp_path):
    later = {"action": "complete", "answer": "docx 폴더를 만들고 파일을 옮기겠습니다."}
    pc = _pc(monkeypatch, tmp_path, [LIST, _step("claw.pc.mkdir", path="보고서/docx"), later])
    first, first_last, _second, _last = _play(pc, reply=None)
    print("SINGLE", first)
    assert first_last["turn_status"] == "needs_confirmation"
    assert _card(first) is None and first.endswith("`보고서/docx` 폴더를 만들까요?"), first


def test_no_changes_nothing(monkeypatch, tmp_path):
    words = {"action": "complete", "answer": "알겠어요. 하지 않았어요.", "needs_info": True}
    pc = _pc(monkeypatch, tmp_path, [LIST, _batch(_changes()), DONE_ANSWER, words, words])
    _first, _first_last, second, _last = _play(pc, reply="아니요")
    print("NO", second)
    assert not _moved(pc) and not (pc.disk / "문서").exists()


def test_one_failed_file_reports_how_far_it_got(monkeypatch, tmp_path):
    pc = _pc(monkeypatch, tmp_path, [LIST, _batch(_changes()), DONE_ANSWER])

    async def lose_one():
        (pc.disk / "안내3.docx").unlink()

    _first, _first_last, second, last = _play(pc, during=lose_one)
    print("FAIL", second)
    assert last["turn_status"] == "failed", (second, last)
    assert "파일 2개만 옮겼습니다" in second and "`보고서/안내3.docx`" in second


def test_owner_stop_halts_the_rest(monkeypatch, tmp_path):
    pc = _pc(monkeypatch, tmp_path, [LIST, _batch(_changes()), DONE_ANSWER])
    held, release = practice._run_fast, threading.Event()

    async def stop():
        seen = pc.db.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0]
        monkeypatch.setattr(practice, "_run_fast", lambda command, disk: (release.wait(5), held(command, disk))[1])
        for _ in range(500):
            rows = pc.db.execute("SELECT run_id FROM oracle_mesh_dispatch ORDER BY rowid").fetchall()
            if len(rows) > seen:
                try:
                    stopped = await pc.member("POST", "/api/pc/cancel", json={"run_id": rows[-1]["run_id"]})
                    assert stopped.status_code == 200, stopped.text
                finally:
                    release.set()
                return
            await asyncio.sleep(0.01)
        release.set()

    _first, _first_last, second, last = _play(pc, during=stop)
    print("STOP", second)
    assert "그만" in second and "멈췄습니다" in second, (second, last)
    assert len(_moved(pc)) < 20


def test_the_production_request_with_a_full_folder_path(monkeypatch, tmp_path):
    """The request as it was said: a drive opened whole, a full folder path, one action at a time."""
    steps = []
    pc = _pc(monkeypatch, tmp_path, steps)
    for entry in pc.chat.state.pc_device_pairing_store.links:
        entry["roots"] = [{**root, "label": "C:", "path": "C:\\"} for root in entry["roots"]]
    base = "C:/disk"
    local = practice._local  # a drive root arrives as "C:\/disk/...": the stand-in PC reads it as one slash
    monkeypatch.setattr(practice, "_local", lambda disk, raw: local(
        disk, re.sub(r"/+", "/", raw.replace("\\", "/"))))
    changes = [(op, {key: value.replace("보고서", base, 1) for key, value in arguments.items()})
               for op, arguments in _changes()]
    steps += [_step("claw.pc.list_files", path=base), *map(_one, changes), DONE_ANSWER]
    request = base.replace("/", "\\") + " 폴더의 파일을 종류별 폴더로 나눠 줘"
    first, first_last, second, last = _play(pc, request=request)
    print("FULL", first)
    assert first_last["turn_status"] == "needs_confirmation", first
    assert "위치: " + base in _card(first)["text"] and "옮길 파일 20개" in _card(first)["text"]
    assert last["turn_status"] == "complete" and len(_moved(pc)) == 20, (second, last)
