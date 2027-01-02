from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

from starlette.testclient import TestClient

from app.app_factory import create_app


def test_owner_can_download_selected_answer_table(monkeypatch):
    from app import answer_table_xlsx_routes as routes
    conversation = {"id": "chat_" + "a" * 32, "title": "견적 비교", "messages": [
        {"role": "assistant", "content": "|품목|금액|\n|---|---|\n|A|1,250|\n\n|품목|금액|\n|---|---|\n|B|2,500|"}
    ]}

    class Store:
        async def get_conversation(self, uid, cid, *, product_scope):
            assert uid == "member-a"
            return conversation if cid == conversation["id"] else None

    app = create_app()
    app.state.history_store = Store()
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: "member-a")
    with TestClient(app) as client:
        response = client.get(f"/api/conversations/{conversation['id']}/messages/1/tables/2/xlsx")
    assert response.status_code == 200
    from openpyxl import load_workbook
    book = load_workbook(BytesIO(response.content), data_only=True)
    assert list(book.active.values) == [("품목", "금액"), ("B", 2500)]
    book.close()


def test_missing_table_and_wrong_owner_are_not_found(monkeypatch):
    from app import answer_table_xlsx_routes as routes

    class Store:
        async def get_conversation(self, uid, cid, *, product_scope):
            return None

    app = create_app()
    app.state.history_store = Store()
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: "member-a")
    with TestClient(app) as client:
        response = client.get(f"/api/conversations/chat_{'b' * 32}/messages/1/tables/1/xlsx")
    assert response.status_code == 404


def test_unauthenticated_is_refused(monkeypatch):
    from app import answer_table_xlsx_routes as routes
    app = create_app()
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: None)
    with TestClient(app) as client:
        response = client.get(f"/api/conversations/chat_{'c' * 32}/messages/1/tables/1/xlsx")
    assert response.status_code == 401


def test_a2ui_card_table_from_the_stored_answer_is_downloaded(monkeypatch):
    """The phone answer that showed an a2ui table card (no markdown table)."""
    from app import answer_table_xlsx_routes as routes

    answer = (
        "```a2ui\n"
        '{"card":"table","columns":["품목","수량","단가","금액"],'
        '"rows":[["연필","3자루","약 166.67원","500원"],["공책","2권","750원","1,500원"],'
        '["지우개","5개","60원","300원"]]}\n'
        "```\n\n"
        "연필은 3자루에 500원이라 단가가 딱 떨어지지 않아 약 166.67원으로 적었습니다."
    )
    conversation = {"id": "chat_" + "d" * 32, "title": "품목 표", "messages": [
        {"role": "assistant", "content": answer}
    ]}

    class Store:
        async def get_conversation(self, uid, cid, *, product_scope):
            assert uid == "member-a"
            return conversation if cid == conversation["id"] else None

    app = create_app()
    app.state.history_store = Store()
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: "member-a")
    with TestClient(app) as client:
        response = client.get(f"/api/conversations/{conversation['id']}/messages/1/tables/1/xlsx")
    assert response.status_code == 200
    from openpyxl import load_workbook
    book = load_workbook(BytesIO(response.content), data_only=True)
    values = list(book.active.values)
    book.close()
    assert values[0] == ("품목", "수량", "단가", "금액")
    assert values[1] == ("연필", "3자루", "약 166.67원", "500원")
    assert values[2] == ("공책", "2권", "750원", "1,500원")
    assert values[3] == ("지우개", "5개", "60원", "300원")


def test_a2ui_table_number_beyond_the_answer_is_not_found(monkeypatch):
    from app import answer_table_xlsx_routes as routes

    conversation = {"id": "chat_" + "e" * 32, "title": "표", "messages": [
        {"role": "assistant", "content": '```a2ui\n{"card":"table","columns":["a"],"rows":[["1"]]}\n```'}
    ]}

    class Store:
        async def get_conversation(self, uid, cid, *, product_scope):
            return conversation if cid == conversation["id"] else None

    app = create_app()
    app.state.history_store = Store()
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: "member-a")
    with TestClient(app) as client:
        response = client.get(f"/api/conversations/{conversation['id']}/messages/1/tables/2/xlsx")
    assert response.status_code == 404
