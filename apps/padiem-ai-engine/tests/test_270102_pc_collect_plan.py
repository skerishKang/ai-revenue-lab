"""The server's plan card: only its own signature runs, and the card says what it holds."""
from __future__ import annotations

import json

from app.pc_plan_collect import _sign, card_text, signed_plan_actions, unplanned_count

SECRET = "s" * 32
ROWS = [["mkdir", "D:/일/docx", ""], ["move", "D:/일/a.docx", "D:/일/docx/a.docx"]]


def _shown(text, rows, sig):
    card = {"card": "confirm", "text": text, "plan": {"rows": rows, "sig": sig}}
    return "```a2ui\n" + json.dumps(card, ensure_ascii=False) + "\n```"


def test_a_signed_card_gives_back_exactly_its_actions():
    assert signed_plan_actions(_shown("진행할까요?", ROWS, _sign(SECRET, "진행할까요?", ROWS)), SECRET) == [
        {"op": "mkdir", "path": "D:/일/docx"},
        {"op": "move", "path": "D:/일/a.docx", "destination": "D:/일/docx/a.docx"}]


def test_a_card_with_anything_changed_is_not_the_servers():
    sig = _sign(SECRET, "진행할까요?", ROWS)
    more = ROWS + [["move", "D:/일/b.docx", "D:/밖/b.docx"]]
    assert signed_plan_actions(_shown("진행할까요?", more, sig), SECRET) is None
    assert signed_plan_actions(_shown("다른 말", ROWS, sig), SECRET) is None
    assert signed_plan_actions(_shown("진행할까요?", ROWS, "0" * 64), SECRET) is None
    assert signed_plan_actions(_shown("진행할까요?", ROWS, sig), "t" * 32) is None
    assert signed_plan_actions("진행할까요?", SECRET) is None


def test_renames_and_left_out_files_are_said():
    rows = [["move", "D:/일/a.txt", "D:/일/b.txt"], ["move", "D:/일/c.txt", "D:/일/d.txt"]]
    text = card_text(rows, unplanned=3, separate=1, after_reading=True)
    assert text.startswith("읽은 자료를 바탕으로") and "옮길까요?" in text
    assert "이름 바꾸기 2개: a.txt → b.txt, c.txt → d.txt" in text
    assert "파일 3개는 계획에 없어" in text and "지우기 1건은 이 계획에 넣지 않았어요" in text


def test_a_listing_of_another_folder_is_not_counted():
    def listing(*names):
        return {"tool_id": "claw.pc.list_files", "output": {"items": [{"path": n, "type": "file"} for n in names]}}

    assert unplanned_count(ROWS, (listing("a.docx", "z.txt"), listing("other.txt"))) == 1
