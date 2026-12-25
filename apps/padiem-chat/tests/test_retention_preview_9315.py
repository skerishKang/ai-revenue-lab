from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import retention_preview as preview
from app.history_conversation_page import TOOL_CONVERSATION_PREFIXES

from _support.connector_retention_rig import (
    NOW, OWNER, call_record, connector_conversation, open_host, person_conversation, stamp,
)


PRIVATE = "비공개_픽스처_본문"
WINDOW = 11


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


@pytest.fixture
def snapshots(tmp_path, monkeypatch):
    host = open_host(tmp_path)
    queue = tmp_path / "fixture #%.sqlite3"
    schema = Path(__file__).resolve().parents[2] / "padiem-mesh-queue" / "schema.py"
    # The queue runs from its own folder, so its modules import each other by bare name.
    monkeypatch.syspath_prepend(str(schema.parent))
    spec = importlib.util.spec_from_file_location("retention_fixture_queue_schema", schema)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with closing(sqlite3.connect(queue)) as db:
        module.apply(db)
    yield host, queue
    host.connection.close()


def _dispatch(db, dispatch, run, state, command=None):
    db.execute(
        "INSERT INTO oracle_mesh_dispatch "
        "(dispatch_id,user_id,run_id,command_id,tool_request_ref,request_id,revision_ref,request_fingerprint,"
        "account_ref,workspace_ref,device_id,node_ref,root_ref,path_relative,file_path,state,expires_at,created_at,"
        "kind,command_text) VALUES (?,?,?,'cmd',?,'req','rev','digest','acct','ws','dev','node','root','a','a',"
        "?,?,?,'command',?)",
        (dispatch, OWNER, run, dispatch, state, stamp(-1), stamp(WINDOW + 2), command),
    )


def _fixture_file(root, name, contents, at):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    when = at.timestamp()
    os.utime(path, (when, when))


def _policy(root):
    path = root / "policy.json"
    fields = {f"{key}_days": WINDOW for key in preview._DAY_WINDOWS}
    fields["connector_originals_days"] = WINDOW - 2
    path.write_text(json.dumps({**fields, "pc_input_orphan_hours": WINDOW}), encoding="utf-8")
    return path


def _hashes(root):
    return {path: hashlib.sha256(path.read_bytes()).digest() for path in root.rglob("*") if path.is_file()}


@pytest.mark.asyncio
async def test_preview_counts_candidates_without_exposing_or_changing_snapshots(snapshots, monkeypatch, capsys):
    host, queue = snapshots
    old = WINDOW + 2
    eligible, _ = await connector_conversation(host, day="2026-11-01", calls=1, idle_days=old)
    recent, _ = await connector_conversation(host, day="2026-11-02", calls=1, idle_days=old)
    held, (running,) = await connector_conversation(host, day="2026-11-03", calls=1, idle_days=old)
    pinned, _ = await connector_conversation(host, day="2026-11-04", calls=1, idle_days=old)
    active, _ = await connector_conversation(host, day="2026-11-05", calls=1, idle_days=old, status="running")
    malformed, _ = await connector_conversation(host, day="2026-11-06", calls=1, idle_days=old)
    mixed, _ = await connector_conversation(host, day="2026-11-07", calls=1, idle_days=old)
    person = await person_conversation(host, idle_days=old)
    deleted = await person_conversation(host, idle_days=old)
    db = host.connection
    db.execute("UPDATE conversations SET title=? WHERE id=?", (TOOL_CONVERSATION_PREFIXES[0], person))
    db.execute("UPDATE conversations SET pinned=1 WHERE id=?", (pinned,))
    db.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (stamp(old), deleted))
    host.bucket.put(f"claw-model-context/v1/{deleted}/original.utf8", b"deleted original")
    db.execute("UPDATE messages SET created_at=? WHERE conversation_id=? AND role='user'", (stamp(WINDOW), recent))
    db.execute("UPDATE messages SET created_at=? WHERE conversation_id=? AND role='user'", (PRIVATE, malformed))
    db.execute("UPDATE messages SET content=? WHERE conversation_id=? AND role='user'", (PRIVATE, mixed))
    db.execute("UPDATE messages SET content=? WHERE conversation_id=? AND role='assistant'", (PRIVATE, eligible))
    call_record(host, days_ago=old)
    call_record(host, days_ago=old, job="open-job")
    call_record(host, days_ago=old, job="closed-job")
    call_record(host, days_ago=WINDOW)
    call_record(host, days_ago=old, created_at=PRIVATE)
    db.execute("INSERT INTO ops_audit_log VALUES (?,?,?,?,?,?,?)",
               ("fixture-audit", OWNER, "fixture_action", "fixture_type", PRIVATE, json.dumps({"test": PRIVATE}), stamp(old)))
    db.executemany("INSERT INTO ops_alert_outbox (alert_id,kind,target_id,label,created_at,delivered_at) "
                   "VALUES (?,'site_feedback',?,'fixture',?,?)",
                   [("old-alert", PRIVATE, stamp(old), stamp(old)), ("pending-alert", "pending", stamp(old), None)])
    db.execute("INSERT INTO ops_alert_delivery (alert_id,channel,delivered_at) VALUES ('old-alert','email',?)", (stamp(old),))
    host.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    scope, ref, orphan, finished = "a" * 64, "b" * 32, "c" * 32, "d" * 32
    with closing(sqlite3.connect(queue)) as db:
        _dispatch(db, "open-job", running, "pending", f"pc-shell-input:v1:{ref}:{scope}:{scope}:bash")
        _dispatch(db, "closed-job", "closed-run", "done", f"pc-shell-input:v1:{finished}:{scope}:{scope}:bash")
        db.executemany("INSERT INTO oracle_mesh_page_result VALUES (?,?,?)",
                       [("closed-job", "YQ==", stamp(old)), ("open-job", "Yg==", stamp(old))])
        db.commit()

    stale = NOW - timedelta(days=old)
    pc = host.folder / "pc-files"
    _fixture_file(pc, "outputs/scope/old.bin", b"result", stale)
    _fixture_file(pc, "outputs/scope/old.json", b"{}", NOW)
    _fixture_file(pc, "outputs/scope/new.bin", b"recent", NOW)
    _fixture_file(pc, "uploads/scope/stale.part", b"part", stale)
    _fixture_file(pc, "uploads/scope/stale.json", b"{}", stale)
    _fixture_file(pc, f"shell-inputs/{scope}-{ref}.json", PRIVATE.encode(), stale)
    _fixture_file(pc, f"shell-inputs/{scope}-{orphan}.json.tmp", b"orphan", stale)
    _fixture_file(pc, f"shell-inputs/{scope}-{finished}.json", b"ended", NOW)
    policy = _policy(host.folder)
    # Close the fixture's writer so the CLI gets standalone SQLite snapshots.
    host.connection.close()
    before = _hashes(host.folder)
    monkeypatch.setattr(preview, "datetime", FrozenDateTime)
    assert preview.main([
        "--enable", "--chat-db", str(host.folder / "chat.sqlite3"), "--queue-db", str(queue),
        "--policy", str(policy), "--objects-dir", str(host.folder / "objects"), "--pc-dir", str(pc),
    ]) == 0
    stdout, stderr = capsys.readouterr()
    result = json.loads(stdout)
    expected = {
        "connector_conversations": 1, "connector_messages": 2, "connector_runs": 1,
        "connector_originals": 2, "deleted_conversations": 1, "deleted_messages": 2,
        "deleted_conversation_originals": 1,
        "ops_audit_log": 1, "connector_calls": 2, "ops_alert_outbox": 1, "ops_alert_delivery": 1,
        "queue_page_results": 1, "chat_page_results": 0,
        "pc_output_files": 2, "pc_upload_files": 2, "pc_shell_input_files": 2,
    }
    assert {name: result[name]["count"] for name in expected} == expected
    assert result["connector_messages"]["approximate_bytes"] >= len(PRIVATE.encode())
    assert result["pc_output_files"] == {"count": 2, "approximate_bytes": 8, "oldest_date": stale.date().isoformat()}
    assert result["pc_shell_input_files"]["approximate_bytes"] == len(b"orphanended")
    assert result["chat_page_results"] == {"count": 0, "approximate_bytes": 0, "oldest_date": None}
    assert all(set(row) == {"count", "approximate_bytes", "oldest_date"} for row in result.values())
    assert all(row["oldest_date"] is None or datetime.fromisoformat(row["oldest_date"]) for row in result.values())
    for secret in (PRIVATE, OWNER, eligible, held, active, "open-job", "stale.part", "pending-alert"):
        assert secret not in stdout
    assert not stderr
    assert _hashes(host.folder) == before


@pytest.mark.parametrize("schema", ["main", "queue_db"])
def test_snapshots_are_opened_read_only(snapshots, schema):
    host, queue = snapshots
    host.connection.close()
    before = _hashes(host.folder)
    with preview.open_snapshots(host.folder / "chat.sqlite3", queue) as db:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute(f"CREATE TABLE {schema}.test_write_probe (n INTEGER)")
    assert _hashes(host.folder) == before


def test_switch_defaults_off_even_with_unusable_paths(monkeypatch, capsys):
    def unexpected(*args):
        pytest.fail("disabled preview tried to access a file")

    monkeypatch.setattr(preview, "_read_policy", unexpected)
    monkeypatch.setattr(preview, "open_snapshots", unexpected)
    assert preview.main(["--chat-db", PRIVATE, "--queue-db", PRIVATE, "--policy", PRIVATE]) == 0
    assert capsys.readouterr() == ("자료 보관 미리 보기 꺼짐\n", "")


def test_cli_refuses_a_snapshot_with_pending_wal(snapshots, cross_app_source_paths):
    host, queue = snapshots
    host.connection.close()
    wal = host.folder / "chat.sqlite3-wal"
    wal.write_bytes(PRIVATE.encode())
    policy = _policy(host.folder)
    before = _hashes(host.folder)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "app.retention_preview", "--enable", "--chat-db",
         str(host.folder / "chat.sqlite3"), "--queue-db", str(queue), "--policy", str(policy)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=30,
    )
    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr == "미리 보기 실패. 독립 SQLite 사본과 기준안 설정을 확인합니다.\n"
    assert _hashes(host.folder) == before
