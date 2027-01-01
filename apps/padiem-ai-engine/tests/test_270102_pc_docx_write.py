"""#270102 PC write card details and unsupported-format Word suggestion."""
from __future__ import annotations

from app.pc_action_delegation import action_question, confirmed_delegation_action
from app.pc_action_harness import PcActionHarness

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
