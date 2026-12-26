"""#10515: the record line saying why a plain listing was not answered by the server."""
from __future__ import annotations

from app.pc_listing_note import listing_note

PLAIN = {"pc": "DESK-01 · 사무실", "language": "ko"}
OUTPUT = {
    "ok": True, "truncated": False, "has_more": False,
    "execution_confirmed": True, "termination": "exited", "exit_code": 0,
    "skipped_folders": 0, "entry_count": 2, "offset": 0, "total": 2,
    "items": [{"type": "file", "name": "보고서.docx"}, {"type": "file", "name": "정산.xlsx"}],
}


def obs(output):
    return ({"tool_id": "claw.pc.list_files", "output": output},)


def test_plain_not_marked():
    assert listing_note(None, None, ()) == "listing=not_marked"
    assert listing_note({}, None, obs(OUTPUT)) == "listing=not_marked"


def test_refusal_wins():
    assert listing_note(PLAIN, {"code": "denied"}, obs(OUTPUT)) == "listing=refused"


def test_wrong_step_count_names_the_count():
    assert listing_note(PLAIN, None, ()) == "listing=steps count=0"
    assert listing_note(PLAIN, None, ({"output": OUTPUT}, {"output": OUTPUT})) == "listing=steps count=2"


def test_non_dict_output_shows_the_type_only():
    assert listing_note(PLAIN, None, obs(["보고서.docx"])) == "listing=result shape=list"
    assert listing_note(PLAIN, None, obs("C:\\Users\\me\\보고서.docx")) == "listing=result shape=str"
    assert listing_note(PLAIN, None, ({},)) == "listing=result shape=NoneType"


def test_dict_output_lists_fields_in_order():
    note = listing_note(PLAIN, None, obs(OUTPUT))
    assert note == (
        "listing=result ok=True truncated=False has_more=False "
        "execution_confirmed=True termination=exited exit_code=0 "
        "skipped_folders=0 entry_count=2 offset=0 total=2 items=2"
    )


def test_other_values_show_only_the_type_name():
    output = {
        "ok": "yes", "truncated": 1, "has_more": None,
        "execution_confirmed": True, "termination": "killed", "exit_code": "0",
        "skipped_folders": [3], "entry_count": 2.5, "offset": False,
        "total": 3, "items": "보고서.docx",
    }
    assert listing_note(PLAIN, None, obs(output)) == (
        "listing=result ok=str truncated=1 has_more=None "
        "execution_confirmed=True termination=str exit_code=str "
        "skipped_folders=list entry_count=float offset=False total=3 items=str"
    )


def test_an_ending_we_know_is_named_and_any_other_is_not():
    for word in ("exited", "no_exit_code", "output_too_large", "not_executed", "timed_out", "cancelled", "no_reply", "bad_reply"):
        assert f" termination={word} " in listing_note(PLAIN, None, obs({**OUTPUT, "termination": word}))
    for word in ("no_exit_code ", "NO_EXIT_CODE", "보고서.docx", ""):
        assert " termination=str " in listing_note(PLAIN, None, obs({**OUTPUT, "termination": word}))
    assert " termination=list " in listing_note(PLAIN, None, obs({**OUTPUT, "termination": ["exited"]}))
    assert "page_unproven" not in listing_note(PLAIN, None, obs(OUTPUT))
    assert " page_unproven=True " in listing_note(PLAIN, None, obs({**OUTPUT, "page_unproven": True}))


def test_names_paths_pc_and_question_never_appear():
    question = "D드라이브에서 고객 계약서 비밀 목록 보여줘"
    long_text = "아주 긴 글이 반복됩니다 " * 80
    output = {
        **OUTPUT,
        "items": [{"path": "C:\\Users\\limone\\Documents\\고객_계약서_최종_v3.docx"}],
        "termination": "C:\\Users\\limone\\Documents\\고객_계약서_최종_v3.docx " + long_text,
        "total": "C:\\Users\\limone\\Documents\\고객_계약서_최종_v3.docx",
    }
    notes = (
        listing_note(PLAIN, None, obs(output)),
        listing_note({"pc": "PADIEM-SECRET-PC", "language": "ko"}, "refused: " + question, obs(output)),
        listing_note({"pc": "PADIEM-SECRET-PC", "language": "ko"}, None, ("C:\\Users\\limone " + long_text,)),
        listing_note(PLAIN, None, obs("C:\\Users\\limone\\Documents\\고객_계약서_최종_v3.docx " + question)),
    )
    for note in notes:
        for secret in ("고객_계약서_최종_v3.docx", "C:\\Users\\limone", "limone",
                       "PADIEM-SECRET-PC", "DESK-01", "계약서", "아주 긴 글"):
            assert secret not in note
    assert notes[0].startswith("listing=result ")
    assert notes[1] == "listing=refused"
    assert notes[2] == "listing=result shape=NoneType"
    assert notes[3] == "listing=result shape=str"
