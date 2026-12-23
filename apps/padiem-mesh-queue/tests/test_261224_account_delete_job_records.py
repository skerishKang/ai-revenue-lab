"""Deleting an account also empties the records tied to its kept dispatch rows.

A dispatch row outlives its account because its presence refuses a replay. The rows
that hang on it must not keep what the PC work was about. These cases drive the real
queue service and then look for the owner's words in every column of the database.
"""
from __future__ import annotations

import base64
import json

import pytest

from _queue_store_support import _app, _body, _call
from padiem_ai_core.pc_detached_page import PART_PREFIX

OWNER, OTHER = "account-one", "account-two"
NOW, LATER = "2026-12-24T00:00:00.000Z", "2099-12-24T00:00:00.000Z"
OPERATIONS = {
    "read": {"op": "read", "path": "C:/{who}-secret/a.txt"},
    "chunk": {"op": "read_chunk", "path": "C:/{who}-secret/a.txt", "selectors": {}},
    "list": {"op": "list", "path": "C:/{who}-secret", "search_query": "{who}-secret"},
    "search": {"op": "search", "path": "C:/", "search_query": "{who}-secret"},
    "move": {"op": "move", "path": "C:/{who}-secret/a.txt", "destination": "C:/{who}-secret/b.txt"},
    "shell": {"op": "shell", "detached": True},
    "session": {"op": "session"},
    "browser": {"op": "browser_act", "action": "click"},
}


def _dispatch(connection, who, number, operation, *, state="pending", claimed=False):
    dispatch_id = "dsp_" + format(number, "032x")
    connection.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
        "tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, "
        "account_ref, workspace_ref, device_id, binding_ref, node_ref, root_ref, path_relative, "
        "file_path, kind, command_text, state, expires_at, created_at, read_only, nonce_sha256, "
        "claimed_until) VALUES (" + ",".join("?" * 25) + ")",
        (dispatch_id, who, f"run-{number}", f"cmd-{number}", f"tool-{number}", f"req-{number}",
         f"rev-{number}", f"{who}-secret", "f" * 64, who, who, f"device-{who}", who, f"node-{who}",
         f"C:/{who}-secret", f"{who}-secret/a.txt", f"C:/{who}-secret/a.txt", "command",
         f"type {who}-secret", state, LATER, NOW, 1, format(number, "064x") if claimed else None,
         LATER if claimed else None))
    if operation is not None:
        operation = json.dumps(operation).replace("{who}", who)
    connection.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) "
        "VALUES (?,1,?)", (dispatch_id, operation))
    return dispatch_id


def _page(connection, who, number, job, *, stored=True):
    page = {"op": "output_page", "job_id": job, "offset": 0, "length": 100}
    dispatch_id = _dispatch(connection, who, number, page, claimed=True)
    if stored:
        connection.execute(
            "INSERT INTO oracle_mesh_page_result VALUES (?,?,?)",
            (dispatch_id, base64.b64encode(f"{who}-secret".encode()).decode(), NOW))
    return dispatch_id


def _member(connection, who, start):
    rows = {name: _dispatch(connection, who, start + index, operation,
                            claimed=name in ("shell", "search"))
            for index, (name, operation) in enumerate(OPERATIONS.items())}
    rows["none"] = _dispatch(connection, who, start + 20, None, state="done")
    rows["page"] = _page(connection, who, start + 21, rows["shell"])
    rows["waiting_page"] = _page(connection, who, start + 22, rows["shell"], stored=False)
    connection.execute(
        "INSERT INTO pc_search_cursor VALUES (?,?,?,?,?,?,?)",
        (who, "tool", f"{who}-secret", f"C:/{who}-secret", "name", f"{who}-secret", NOW))
    return rows


def _dump(connection):
    tables = [row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {table: [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]
            for table in tables}


def _leftovers(connection, who):
    """Every table.column that still names the member or carries their words."""
    encoded = base64.b64encode(f"{who}-secret".encode()).decode()
    return sorted({f"{table}.{column}" for table, rows in _dump(connection).items()
                   for row in rows for column, value in row.items()
                   if isinstance(value, str) and (who in value or encoded in value)})


@pytest.fixture
def service(tmp_path):
    app = _app(output_directory=str(tmp_path / "outputs"),
               background_jobs_directory=str(tmp_path / "jobs"))
    connection = app.state.queue_database.connection
    return app, connection, _member(connection, OWNER, 100), _member(connection, OTHER, 200)


def _delete(app):
    return _call(app, {"method": "delete_account_pc_data", "arguments": {"user_id": OWNER}})


def test_nothing_the_member_worked_on_is_left_and_others_are_untouched(service):
    app, connection, _rows, others = service
    assert "queue_background_dispatch.job_operation_json" in _leftovers(connection, OWNER)

    def of_others():
        mine = set(others.values())
        return {table: [row for row in rows if row.get("dispatch_id") in mine
                        or OTHER in map(str, row.values())]
                for table, rows in _dump(connection).items()}

    before, kept = of_others(), connection.execute(
        "SELECT dispatch_id, run_id, tool_request_ref, request_fingerprint, nonce_sha256"
        " FROM oracle_mesh_dispatch ORDER BY dispatch_id").fetchall()
    for _ in range(2):  # a repeated request finds nothing more to do
        response = _delete(app)
        assert response.status_code == 200 and _body(response) == {"ok": True, "result": True}
        assert _leftovers(connection, OWNER) == []
        assert of_others() == before
    # The replay keys of every row are still there, so the same run is still refused.
    assert connection.execute(
        "SELECT dispatch_id, run_id, tool_request_ref, request_fingerprint, nonce_sha256"
        " FROM oracle_mesh_dispatch ORDER BY dispatch_id").fetchall() == kept


def test_work_still_on_the_pc_can_end_but_its_answer_is_not_kept(service):
    app, connection, rows, _others = service
    assert _delete(app).status_code == 200
    operations = dict(connection.execute(
        "SELECT dispatch_id, job_operation_json FROM queue_background_dispatch").fetchall())
    assert json.loads(operations[rows["shell"]]) == {"op": "shell", "detached": True}
    assert json.loads(operations[rows["waiting_page"]])["op"] == "output_page"
    assert operations[rows["search"]] is None

    text = b"late output"
    frame = PART_PREFIX + b"0:%d:" % len(text) + base64.b64encode(text)
    _call(app, {"method": "store_page_result", "arguments": {
        "dispatch_id": rows["waiting_page"], "frame_base64": base64.b64encode(frame).decode()}})
    assert connection.execute(
        "SELECT COUNT(*) FROM oracle_mesh_page_result WHERE dispatch_id=?",
        (rows["waiting_page"],)).fetchone()[0] == 0
    finished = _call(app, {"method": "finish_oracle_mesh_dispatch", "arguments": {
        "dispatch_id": rows["waiting_page"], "outcome": "done"}})
    assert _body(finished) == {"ok": True, "result": True}


def test_a_deletion_that_stops_halfway_is_completed_by_the_next_request(service, monkeypatch):
    app, connection, _rows, _others = service
    # The last step, the one that takes the account out of the dispatch rows.
    base = next(c for c in type(app.state.pc_device_pairing_store).__mro__
                if c.__name__ == "D1PcPairingStore")
    real = base.delete_account_pc_data

    async def broken(self, *, user_id):
        raise RuntimeError("synthetic stop")

    monkeypatch.setattr(base, "delete_account_pc_data", broken)
    assert _delete(app).status_code != 200
    assert connection.execute(
        "SELECT COUNT(*) FROM oracle_mesh_dispatch WHERE user_id=?", (OWNER,)).fetchone()[0] > 0
    monkeypatch.setattr(base, "delete_account_pc_data", real)
    assert _delete(app).status_code == 200
    assert _leftovers(connection, OWNER) == []
