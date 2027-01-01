"""Compound PC requests retain the mutation-capable route from the first choice."""
from __future__ import annotations

from app.chat_pc_drive import pc_tools_for_turn
from app import pc_first_decision as first
from app.pc_first_decision import first_decision
from app.model_first import pc_tools_for_context


MIXED = r"내 PC D:\자료 폴더의 파일을 종류별 폴더로 나눠 줘"
QUOTES = r"내 PC D:\견적 폴더의 견적서 5개를 읽어서 업체별 합계 엑셀 한 장으로 만들어 같은 폴더에 저장해 줘"
ROOTS = [{"label": "D:", "path": "D:/"}]


def names(text):
    return {tool.name for tool in pc_tools_for_turn(text)}


def test_compound_mutation_is_offered_for_both_requests():
    assert "files_write" in names(MIXED)
    assert "files_write" in names(QUOTES)


def test_model_context_offers_write_for_ordinary_list_but_not_refusal():
    context = {"pc_tools": {"allowed_scopes": ["files_list", "files_write"]}}
    assert "files_write" in {t.name for t in pc_tools_for_context(context, "내 PC D 드라이브에 뭐 있어?")}
    assert "files_write" not in {t.name for t in pc_tools_for_context(context, "바꾸지 말고 목록만 보여 줘")}


def test_listing_and_explicit_refusal_stay_read_only():
    assert "files_write" in names("내 PC D 드라이브에 뭐 있어?")
    assert "files_write" not in names("바꾸지 말고 목록만 보여 줘")


def test_plain_names_answer_is_not_attached_to_a_compound_write(monkeypatch):
    from app import orchestration_routes
    monkeypatch.setattr(orchestration_routes, "_turn_metrics", lambda _request: {})
    request = type("Request", (), {"state": type("State", (), {})()})()
    given = {
        "path": "D:/견적", "written_in_this_message": True,
        "needs_more_than_names": False, "asks_for_several_things": False,
    }
    text = QUOTES.replace("D:\\견적", "D:/견적")
    decision = first.decide(
        request, "files_list", given, text=text,
        links=[{"mesh_node_id": "pc", "label": "Desk", "roots": ROOTS}], device_id="pc",
    )
    assert decision is not None
    assert "plain" not in decision


def test_read_only_request_can_still_finish_as_a_plain_listing(monkeypatch):
    from app import orchestration_routes
    monkeypatch.setattr(orchestration_routes, "_turn_metrics", lambda _request: {})
    request = type("Request", (), {"state": type("State", (), {})()})()
    given = {
        "path": "D:", "written_in_this_message": True,
        "needs_more_than_names": False, "asks_for_several_things": False,
    }
    decision = first.decide(
        request, "files_list", given, text="내 PC D: 목록 보여 줘",
        links=[{"mesh_node_id": "pc", "label": "Desk", "roots": ROOTS}], device_id="pc",
    )
    assert decision is not None and decision.get("plain") == {"pc": "Desk", "language": "ko"}

