"""#270102 PC write card details and unsupported-format Word suggestion."""
from __future__ import annotations

import pytest

from app.pc_action_delegation import (
    action_question, confirmed_delegation_action, unsupported_write_question,
)
from app.pc_action_harness import PcActionHarness
from padiem_ai_core.pc_write_formats import unsupported_write_format_label

WORK = "C:/demo/docx-write"


def user(text):
    return {"role": "user", "content": text}


def assistant(text):
    return {"role": "assistant", "content": text}


def test_docx_question_shows_file_name_folder_and_format_in_easy_words():
    args = {"path": f"{WORK}/납품 일정 안내문.docx", "content": "# 제목"}
    question = action_question("write", args)
    assert question.startswith(f"`{args['path']}` 파일을 저장할까요?\n\n")
    assert "파일 이름: 납품 일정 안내문" in question
    assert "폴더: C:/demo/docx-write" in question
    assert "형식: 워드 문서(.docx)" in question


def test_natural_word_request_asks_with_card_details_and_one_yes_confirms():
    args = {"path": f"{WORK}/납품 일정 안내문.docx", "content": "# 납품 일정 안내문"}
    request = "거래처에 보낼 납품 일정 안내문을 써서 C:/demo/docx-write에 워드로 저장해 줘"
    harness = PcActionHarness([user(request)])
    question = harness.question("claw.pc.write_file", args)
    assert question is not None and "파일 이름: 납품 일정 안내문" in question
    assert "폴더: C:/demo/docx-write" in question and "형식: 워드 문서(.docx)" in question
    records = [user(request), assistant(question), user("네")]
    assert confirmed_delegation_action("claw.pc.write_file", args, records)
    assert PcActionHarness(records).question("claw.pc.write_file", args) is None
    changed = {**args, "path": f"{WORK}/다른 문서.docx"}
    assert not confirmed_delegation_action("claw.pc.write_file", changed, records)
    assert PcActionHarness(records).question("claw.pc.write_file", changed) is not None


def test_unsupported_format_explains_before_asking_and_word_yes_confirms_suggested_path():
    original = {"path": f"{WORK}/안내문.hwp", "content": "# 안내문"}
    suggested = {"path": f"{WORK}/안내문.docx", "content": "# 안내문"}
    request = f"`{original['path']}`에 안내문을 저장해줘"
    harness = PcActionHarness([user(request)])
    question = harness.question("claw.pc.write_file", original)
    assert question is not None
    assert "한글 문서(.hwp) 형식이라 만들 수 없어요" in question
    assert f"대신 `{suggested['path']}` 파일을 워드 문서(.docx)로 저장할까요?" in question
    assert "파일 이름: 안내문" in question and "형식: 워드 문서(.docx)" in question
    records = [user(request), assistant(question), user("네")]
    assert not confirmed_delegation_action("claw.pc.write_file", original, records)
    assert PcActionHarness(records).question("claw.pc.write_file", original) is not None
    assert confirmed_delegation_action("claw.pc.write_file", suggested, records)
    assert PcActionHarness(records).question("claw.pc.write_file", suggested) is None
    wrong = {"path": f"{WORK}/다른문서.docx", "content": "# 안내문"}
    assert not confirmed_delegation_action("claw.pc.write_file", wrong, records)


@pytest.mark.parametrize("suffix", (
    ".doc", ".ppt", ".odt", ".rtf", ".zip", ".png", ".jpg", ".mp3",
    ".pdf", ".hwp", ".hwpx", ".pptx",
))
def test_binary_write_formats_explain_and_recommend_word(suffix):
    path = f"{WORK}/안내문{suffix}"
    assert unsupported_write_format_label(path)
    question = unsupported_write_question(path)
    assert f"`{path}` 파일은" in question and "형식이라 만들 수 없어요" in question
    assert f"대신 `{WORK}/안내문.docx` 파일을 워드 문서(.docx)로 저장할까요?" in question
    assert "파일 이름: 안내문" in question and "형식: 워드 문서(.docx)" in question
    assert action_question("write", {"path": path, "content": "# 안내문"}) == question


def test_xls_explains_and_recommends_xlsx_with_one_yes_confirmation():
    original = {"path": f"{WORK}/견적.xls", "content": "| 업체 | 합계 |\n| --- | --- |\n| 가나 | 100 |"}
    suggested = {**original, "path": f"{WORK}/견적.xlsx"}
    request = f"`{original['path']}`에 견적을 저장해줘"
    question = PcActionHarness([user(request)]).question("claw.pc.write_file", original)
    assert question is not None and "예전 엑셀 문서(.xls) 형식이라 만들 수 없어요" in question
    assert f"대신 `{suggested['path']}` 파일을 엑셀 문서(.xlsx)로 저장할까요?" in question
    assert "파일 이름: 견적" in question and "형식: 엑셀 문서(.xlsx)" in question
    records = [user(request), assistant(question), user("네")]
    assert not confirmed_delegation_action("claw.pc.write_file", original, records)
    assert confirmed_delegation_action("claw.pc.write_file", suggested, records)
    assert PcActionHarness(records).question("claw.pc.write_file", suggested) is None


@pytest.mark.parametrize("suffix", (".txt", ".md", ".csv", ".html", ".json"))
def test_plain_text_write_formats_are_not_blocked(suffix):
    path = f"{WORK}/자료{suffix}"
    assert unsupported_write_format_label(path) is None
    question = action_question("write", {"path": path, "content": "글"})
    assert question.startswith(f"`{path}` 파일을 저장할까요?")
    assert "워드 문서(.docx)" not in question
