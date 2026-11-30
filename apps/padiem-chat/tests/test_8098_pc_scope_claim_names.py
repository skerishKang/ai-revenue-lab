"""#8098 — the Chat verifier knows every scope name the Engine can admit.

#8048 taught the Engine (kagent's ``PC_REQUEST_SCOPE_TOOLS``) three read-only
single-step scopes — ``files_search``, ``files_search_contents``,
``files_chunk`` — and the decision stage escalated a recursive name search to
``admitted=files_search``. Chat's signed-claim verifier never learned those
names, so a recursive ``pc_search`` on the external connector died 422
``pc_scope_claim_invalid`` before the PC saw it.

No Mesh, Identity or PC is contacted here. The claim is verified with the
real route helper on both products (the Chat lane and the b54 claw lane share
it), and the name-set contract pins Chat's table to the Engine's table.
The helpers are local on purpose: test modules must not import other tests.
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import oracle_mesh_read_return_routes as routes

KAGENT_ADAPTER = (Path(__file__).resolve().parents[2]
                  / "korean-ai-code-agent" / "src" / "kagent" / "pc_query_adapter.py")
SECRET = "s" * 48


def _claim(*, admitted, ops, requested=None, product="chat"):
    return {
        "version": 1, "requested": requested or admitted, "admitted": admitted,
        "source": "decision", "ops": ops,
        "app_id": "padiem-chat" if product == "chat" else "b54-padiem-claw",
    }


def _request_for(claim, *, product="chat", raw=b'{"mode":"context"}'):
    encoded = json.dumps(claim, sort_keys=True, separators=(",", ":"))
    timestamp = "1762000000"
    proof = hmac.new(
        SECRET.encode(), timestamp.encode() + b"." + raw + b"." + encoded.encode(),
        hashlib.sha256,
    ).hexdigest()
    return SimpleNamespace(
        headers={
            "X-Claw-PC-Scope": encoded, "X-Claw-PC-Scope-Proof": proof,
            "X-Claw-Engine-Time": timestamp,
        },
        app=SimpleNamespace(state=SimpleNamespace(
            claw_engine_desktop_secret=SECRET,
        )),
    )


def test_recursive_name_search_claim_is_accepted_on_both_products():
    # #8048's decision escalation: requested stays the declared files_list,
    # admitted is the single-step files_search the escalation chose.
    for product in ("chat", "claw"):
        claim = _claim(admitted="files_search", requested="files_list",
                       ops=["search_name"], product=product)
        parsed, error = routes._engine_pc_scope_claim(
            _request_for(claim, product=product), b'{"mode":"context"}', product=product,
        )
        assert error is None and parsed == claim, product


def test_content_search_and_chunk_claims_are_accepted():
    contents = _claim(admitted="files_search_contents", requested="files",
                      ops=["search_content"])
    parsed, error = routes._engine_pc_scope_claim(
        _request_for(contents), b'{"mode":"context"}', product="chat",
    )
    assert error is None and parsed == contents

    for ops in ([], ["read_chunk"]):
        # An older scope claim with no ops still parses. Only the named
        # operation can authorize a range dispatch.
        chunk = _claim(admitted="files_chunk", requested="files", ops=ops)
        parsed, error = routes._engine_pc_scope_claim(
            _request_for(chunk), b'{"mode":"context"}', product="chat",
        )
        assert error is None and parsed == chunk


@pytest.mark.parametrize("scope, ops", [("files_chunk", []), ("files", ["read"])])
def test_missing_range_operation_is_denied_before_dispatch(monkeypatch, scope, ops):
    from _support.pc_read_dispatch import _SignedRequest, _base_payload, _state

    state = _state(monkeypatch)
    payload = _base_payload(op="read_chunk", path="sample.md", offset=3500, length=20000)
    claim = _claim(admitted=scope, ops=ops)
    response = asyncio.run(routes.oracle_mesh_engine_chat_files_call(
        _SignedRequest(state, payload, scope=claim),
    ))
    assert response.status_code == 403
    assert json.loads(response.body)["error"]["code"] == "pc_scope_denied"
    assert not state.history_store.rows


def test_an_unknown_scope_name_is_still_refused():
    invented = _claim(admitted="files_search_recursive", requested="files_list",
                      ops=["search_name"])
    _, error = routes._engine_pc_scope_claim(
        _request_for(invented), b'{"mode":"context"}', product="chat",
    )
    assert error is not None and error.status_code == 422

    unknown_requested = _claim(admitted="files_list", requested="files_deep",
                               ops=["search_name"])
    _, error = routes._engine_pc_scope_claim(
        _request_for(unknown_requested), b'{"mode":"context"}', product="chat",
    )
    assert error is not None and error.status_code == 422


def test_ops_outside_the_scope_ceiling_are_refused():
    # files_search names exactly one op; it never widens into a listing,
    # a content search or a read.
    for ops in (["list"], ["search_content"], ["read"]):
        over = _claim(admitted="files_search", requested="files_list", ops=ops)
        _, error = routes._engine_pc_scope_claim(
            _request_for(over), b'{"mode":"context"}', product="chat",
        )
        assert error is not None and error.status_code == 422, ops
    for requested, op in (("files", "read"), ("files", "write"), ("files_list", "read_chunk")):
        chunk_over = _claim(admitted="files_chunk", requested=requested, ops=[op])
        _, error = routes._engine_pc_scope_claim(
            _request_for(chunk_over), b'{"mode":"context"}', product="chat",
        )
        assert error is not None and error.status_code == 422


def test_every_verifier_scope_has_a_pinnable_notice_label():
    from app.history_constants import PC_SCOPE_NOTICE_LABELS, pc_scope_notice

    missing = set(routes._ENGINE_PC_FILES_SCOPE_OPS) - set(PC_SCOPE_NOTICE_LABELS)
    assert not missing, (
        f"scopes {sorted(missing)} pass the signature check but cannot be "
        "pinned; the recursive PC call then dies 503 pc_scope_store_unavailable"
    )
    for name in ("files_search", "files_search_contents", "files_chunk"):
        claim = _claim(admitted=name, ops=routes._ENGINE_PC_FILES_SCOPE_OPS[name])
        assert isinstance(pc_scope_notice(claim), str) and pc_scope_notice(claim)


def test_recursive_claim_pins_on_the_real_store():
    import sqlite3
    from app.d1_sqlite import SqliteD1
    from app.history import D1HistoryStore

    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    try:
        connection.executescript(
            "CREATE TABLE claw_run_history (id TEXT PRIMARY KEY, run_id TEXT, user_id TEXT, "
            "conversation_id TEXT, status TEXT, action TEXT, updated_at TEXT, "
            "result_summary TEXT, workspace_id TEXT);"
            "CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT, deleted_at TEXT);"
            "CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, "
            "content TEXT, created_at TEXT, sequence_number INTEGER, "
            "UNIQUE(conversation_id,sequence_number));"
            "CREATE TABLE oracle_mesh_dispatch (dispatch_id TEXT PRIMARY KEY);"
        )
        connection.execute(
            "INSERT INTO claw_run_history (id, run_id, user_id, status, action) "
            "VALUES ('r1', ?, ?, 'running', 'pc_files_query')",
            ("run_scope_8048", "usr_" + "a" * 32),
        )
        connection.execute(
            "INSERT INTO conversations VALUES ('c1', ?, NULL)", ("usr_" + "a" * 32,)
        )
        connection.execute(
            "UPDATE claw_run_history SET conversation_id='c1' WHERE run_id=?", ("run_scope_8048",)
        )
        connection.commit()
        store = D1HistoryStore(SqliteD1(connection))
        claim = _claim(admitted="files_search", requested="files_list",
                       ops=["search_name"], product="chat")
        asyncio.run(store.pin_pc_run_scope(
            user_id="usr_" + "a" * 32, run_id="run_scope_8048", claim=claim))
        assert asyncio.run(store.get_pc_run_scope(
            user_id="usr_" + "a" * 32, run_id="run_scope_8048")) == claim
        row = connection.execute("SELECT content FROM messages").fetchone()
        assert row["content"].startswith("요청한 폴더의 하위 폴더까지")
    finally:
        connection.close()


def test_chat_verifier_names_match_the_engine_scope_table():
    # Same-type regression guard (#8098): every scope name the Engine's
    # PC_REQUEST_SCOPE_TOOLS can admit must exist in Chat's file-lane
    # verifier table, minus the browser scope — a browser claim verifies in
    # claw_pc_browser_routes and must stay out of the file lane.
    chat_names = set(routes._ENGINE_PC_FILES_SCOPE_OPS)

    tree = ast.parse(KAGENT_ADAPTER.read_text(encoding="utf-8"))
    engine_names = None
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "PC_REQUEST_SCOPE_TOOLS"
                        for t in node.targets)
                and isinstance(node.value, ast.Dict)):
            engine_names = {
                key.value for key in node.value.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
            break
    assert engine_names, "PC_REQUEST_SCOPE_TOOLS not found in the kagent adapter"

    assert chat_names == engine_names - {"browser"}, (
        f"Chat verifier scopes {sorted(chat_names)} vs "
        f"Engine file scopes {sorted(engine_names - {'browser'})} — a new "
        "Engine scope name must be mirrored in _ENGINE_PC_FILES_SCOPE_OPS "
        "(or explicitly kept browser-only)."
    )
    assert "browser" in engine_names
