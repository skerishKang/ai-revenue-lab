"""A request to sort files into folders must not offer the files themselves as folders to make."""
from __future__ import annotations

import pytest

from app.pc_action_harness import PcActionHarness

BASE = "D:/작업/모음"
FILES = [f"문서{n}.docx" for n in range(1, 5)] + [f"표{n}.xlsx" for n in range(1, 5)]
LISTING = ({"tool_id": "claw.pc.list_files", "output": {
    "entries": [{"relative_path": f"{BASE}/{name}", "PSIsContainer": False} for name in FILES]}},)


def _user(content):
    return {"role": "user", "content": content}


@pytest.mark.parametrize("request_text", [
    f"{BASE} 폴더의 파일을 종류별 폴더로 나눠 줘",
    "이 안의 파일을 종류별로 정리해 줘",
])
def test_the_question_names_the_folder_and_no_file(request_text):
    harness = PcActionHarness([_user(request_text)])
    arguments = {"path": f"{BASE}/docx"}
    question = harness.question("claw.pc.mkdir", arguments, observations=LISTING)
    assert question == f"`{BASE}/docx` 폴더를 만들까요?"
    assert not any(name in question for name in FILES)

    confirmed = PcActionHarness([
        _user(request_text), {"role": "assistant", "content": question}, _user("네")])
    assert confirmed.question("claw.pc.mkdir", arguments) is None
    assert confirmed.question("claw.pc.mkdir", {"path": f"{BASE}/xlsx"}) is not None


def test_a_file_change_still_offers_the_files():
    harness = PcActionHarness([_user("하나 골라서 처리해 줘")])
    question = harness.question("claw.pc.delete_file", {"path": f"{BASE}/문서1.docx"}, observations=LISTING)
    assert all(name in question for name in FILES)
