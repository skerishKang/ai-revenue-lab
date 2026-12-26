"""Forgetting a run's PC records reads only the named dispatch rows, not a member's whole index."""
from __future__ import annotations

import json

from _queue_store_support import _app, _body, _call
from pc_search_cursor_store import _SEARCH_ID_ROW

OWNER, OTHER = "member-one", "member-two"
PAST = "2026-01-01T00:00:00.000Z"


def dispatch(app, number, run, *, who=OWNER):
    db, job = app.state.queue_database.connection, f"dsp_{number:032x}"
    ref = f"tool-{number}"
    text = f"fake command {number}"
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, tool_request_ref, "
        "tool_call_ref, request_id, revision_ref, evidence_ref, request_fingerprint, account_ref, "
        "workspace_ref, device_id, binding_ref, node_ref, root_ref, path_relative, file_path, kind, "
        "command_text, state, expires_at, created_at, read_only, nonce_sha256, claimed_until) "
        "VALUES (" + ",".join("?" * 26) + ")",
        (job, who, run, "cmd", ref, ref, "req", "rev", text, "f" * 64, who, who,
         "device", who, "node", "root", text, "C:/" + text, "command", text, "done", PAST, PAST, 1,
         None, None))
    for suffix in ("", _SEARCH_ID_ROW):
        db.execute("INSERT INTO pc_search_cursor VALUES (?,?,?,?,?,?,?)",
                   (who, ref + suffix, text, "C:/" + text, "name", None, PAST))
    return job, ref


def fixture(tmp_path):
    return _app(output_directory=str(tmp_path / "outputs"),
                background_jobs_directory=str(tmp_path / "jobs"))


def forget(app, *runs, who=OWNER):
    response = _call(app, {"method": "forget_run_records",
                           "arguments": {"user_id": who, "run_ids": list(runs)}})
    return _body(response)["result"] if response.status_code == 200 else response.status_code


def test_statements_one_and_six_reach_dispatch_by_dispatch_id(tmp_path):
    app = fixture(tmp_path)
    job, _ = dispatch(app, 1, "run-1")
    store = app.state.pc_run_records_store
    statements = store._statements(OWNER, json.dumps([job]))
    conn = app.state.queue_database.connection
    for index in (0, 5):
        stmt = statements[index]
        details = [str(row[3]) for row in conn.execute(
            "EXPLAIN QUERY PLAN " + stmt._sql, stmt._values).fetchall()]
        dispatch_lines = [d for d in details if "oracle_mesh_dispatch" in d]
        assert dispatch_lines, details
        assert any("dispatch_id=?" in d for d in dispatch_lines), details
        assert all("user_id=?" not in d for d in dispatch_lines), details


def test_another_member_and_another_run_keep_their_rows(tmp_path):
    app = fixture(tmp_path)
    dispatch(app, 1, "run-1")
    dispatch(app, 2, "run-2")
    other_job, _ = dispatch(app, 3, "run-1", who=OTHER)
    db = app.state.queue_database.connection
    other_dispatch_before = [tuple(r) for r in db.execute(
        "SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?", (other_job,))]
    other_cursor_before = [tuple(r) for r in db.execute(
        "SELECT * FROM pc_search_cursor WHERE user_id=? ORDER BY tool_call_ref", (OTHER,))]
    assert forget(app, "run-1") == {"cleared": ["run-1"], "waiting": []}
    assert [tuple(r) for r in db.execute(
        "SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?", (other_job,))] == other_dispatch_before
    assert [tuple(r) for r in db.execute(
        "SELECT * FROM pc_search_cursor WHERE user_id=? ORDER BY tool_call_ref", (OTHER,))] == other_cursor_before
    assert db.execute("SELECT COUNT(*) FROM pc_search_cursor WHERE user_id=?", (OWNER,)).fetchone()[0] == 2


def test_target_run_clears_both_cursor_forms_and_keeps_other_runs(tmp_path):
    app = fixture(tmp_path)
    job, ref = dispatch(app, 1, "run-1")
    _, ref2 = dispatch(app, 2, "run-2")
    db = app.state.queue_database.connection
    assert forget(app, "run-1") == {"cleared": ["run-1"], "waiting": []}
    left = [r[0] for r in db.execute(
        "SELECT tool_call_ref FROM pc_search_cursor WHERE user_id=? ORDER BY tool_call_ref", (OWNER,))]
    assert ref not in left and ref + _SEARCH_ID_ROW not in left
    assert sorted(left) == sorted([ref2 + _SEARCH_ID_ROW, ref2])
