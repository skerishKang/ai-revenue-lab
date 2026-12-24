"""The last step of saving a chat attachment to a PC is staged by the real queue store (#10126).

Chat's own code makes the steps; the real store on a real SQLite file stages them. The queue used to
refuse the job record of the last step ("invalid file mutation metadata"), so every piece reached the
PC and the file never appeared.
"""
from __future__ import annotations

import asyncio
import hashlib
from contextlib import closing

import pytest
from test_queue_background_dispatch import _store, connect, schema
from test_queue_dispatch_create import USER, _arguments

from app import mcp_pc_attachment as attachment
from app.history import HistoryError
from padiem_ai_core.pc_action_verification import valid_mutation_job

BODY = b"attachment " * 10_000
SAVE = {"name": "첨부.bin", "target_path": "D:/문서/첨부.bin"}


def _steps(monkeypatch, chat_save):
    """(command, job record) of every step Chat stages for one attachment."""
    steps = []

    async def dispatch(_request, *, command, job_operation=None, **_more):
        steps.append((command, job_operation))
        return {"dispatch_id": "dsp_" + "a" * 32}, None

    monkeypatch.setattr(attachment, "_dispatch", dispatch)
    _answer, failure = asyncio.run(attachment.queue_attachment_commands(
        None, run_id="run", device_id="device", trusted_owner=None, attachment_id="att_1", path="첨부.bin",
        loaded={"body": BODY, "size": len(BODY), "sha256": hashlib.sha256(BODY).hexdigest()},
        target={"root": "D:/문서", "relative": "첨부.bin", "target_path": "D:/문서/첨부.bin", "target": {}},
        chat_save=chat_save))
    assert failure is None and len(steps) == 3
    return steps


@pytest.mark.parametrize("chat_save", [None, SAVE, {**SAVE, "target_path": None}], ids=["connector", "chat", "chat-no-path"])
def test_every_step_is_staged_and_the_last_ones_record_is_read_back(tmp_path, monkeypatch, chat_save):
    steps = _steps(monkeypatch, chat_save)
    with closing(connect(str(tmp_path / "queue.sqlite3"))) as connection:
        schema.apply(connection)
        store = _store(connection)

        async def stage():
            for number, (command, operation) in enumerate(steps):
                row = await store.create_oracle_mesh_dispatch(**{
                    **_arguments(), "kind": "command", "command_text": command, "tool_call_ref": f"step-{number}",
                    "tool_request_ref": f"step-{number}", "command_id": f"cmd-{number}", "request_id": f"req-{number}",
                    "request_fingerprint": f"print-{number}", "job_operation": operation})
            return await store.get_pc_output_dispatch_for_owner(user_id=USER, dispatch_id=row["dispatch_id"])

        last = asyncio.run(stage())
    record = last["job_operation"]
    assert record == steps[-1][1] and record["mode"] == "attachment"
    assert (record["expected_bytes"], record["expected_sha256"]) == (len(BODY), hashlib.sha256(BODY).hexdigest())
    assert record.get("chat_save") == chat_save


@pytest.mark.parametrize("change", [
    {"attachment_id": None}, {"attachment_id": ""}, {"expected_sha256": "x"}, {"expected_bytes": -1}, {"mode": "other"},
    {"chat_save": "text"}, {"chat_save": {"name": "a", "more": "b"}}, {"chat_save": {"name": ["a"]}}, {"extra": 1}])
def test_a_record_that_is_not_an_attachments_is_still_refused(tmp_path, monkeypatch, change):
    record = {**_steps(monkeypatch, SAVE)[-1][1], **change}
    assert valid_mutation_job(record) is False
    with closing(connect(str(tmp_path / "queue.sqlite3"))) as connection:
        schema.apply(connection)
        with pytest.raises(HistoryError, match="invalid file mutation metadata"):
            asyncio.run(_store(connection).create_oracle_mesh_dispatch(**{
                **_arguments(), "kind": "command", "command_text": "x", "job_operation": record}))
