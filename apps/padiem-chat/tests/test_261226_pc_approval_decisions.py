"""Only the first decision on a stored PC attachment question can change the turn."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import uuid

import pytest

from _support.approval_turn import CHAT, STREAM, screen
from _support.pc_attachment_save import CONVERSATION, OWNER
from app.chat_pc_drive import CHAT_PC_RUN_PREFIX
from app.task_modes import get_task_mode

pytestmark = pytest.mark.asyncio


def _snapshot(screen):
    return (list(screen.db.execute("SELECT * FROM claw_run_history ORDER BY run_id")),
            list(screen.db.execute("SELECT * FROM messages ORDER BY sequence_number")),
            screen.usage(), len(screen.pc.outputs), screen.model.calls, len(screen.transport.calls))


def _other(path):
    return STREAM if path == CHAT else CHAT


async def test_the_selected_bridge_resolves_the_owner_at_the_real_stream_boundary(screen):
    bridge = screen.app.state.orchestration_bridge
    records = [value async for value in bridge.start_stream(
        user_id=OWNER, messages=[{"role": "user", "content": "질문"}],
        skill=get_task_mode("auto"), model_id="b14/model", user_text="질문", conversation_id=None,
        subject_id=None, session_id="session_1",
    )]
    assert records[-1]["result"].answer == "OK"
    assert screen.resolver.calls == [OWNER] and len(screen.transport.calls) == 1
    assert json.loads(screen.transport.calls[0]["body"])["subject_id"] == screen.resolver.subject
    assert screen.transport.closed


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("case", ["cancelled", "purging", "gone", "late_cancel"])
async def test_decision_boundary_is_the_conditional_write(screen, monkeypatch, path, case):
    item = await screen.upload()
    await screen.ask(item)
    card = screen.pc.waiting_cards()[0]["run_id"]
    run = CHAT_PC_RUN_PREFIX + uuid.uuid5(uuid.NAMESPACE_URL, card).hex
    owner = screen.store._inner
    write = owner._run
    updates = []

    async def interrupt(sql, *args):
        if "UPDATE claw_run_history SET status='cancelled'" not in sql:
            return await write(sql, *args)
        updates.append(True)
        if case == "cancelled":
            screen.db.execute(
                "INSERT INTO claw_run_history(id,run_id,user_id,channel,action,title,status,created_at,"
                "updated_at,conversation_id,workspace_id) SELECT ?,?,user_id,channel,'pc_files_query',title,"
                "'cancelled',created_at,updated_at,conversation_id,workspace_id FROM claw_run_history WHERE run_id=?",
                (run, run, card),
            )
        elif case == "purging":
            screen.db.execute("UPDATE chat_attachments SET purging_at=created_at WHERE id=?", (item["file_id"],))
        elif case == "gone":
            screen.db.execute("DELETE FROM chat_attachment_links WHERE attachment_id=?", (item["file_id"],))
            screen.db.execute("DELETE FROM chat_attachments WHERE id=?", (item["file_id"],))
        result = await write(sql, *args)
        if case == "late_cancel":
            assert not await screen.store.update_claw_run_status(OWNER, card, "cancelled")
        return result

    monkeypatch.setattr(owner, "_run", interrupt)
    status, first = await screen.say(path)
    saved = _snapshot(screen)
    status2, repeated = await screen.say(_other(path))
    assert status == status2 == 200 and updates == [True]
    assert _snapshot(screen) == saved and not screen.model.calls and not screen.transport.calls
    if case == "late_cancel":
        assert first["turn_status"] == repeated["turn_status"] == "complete"
        assert screen.pc.saved_paths() == ["a.txt"] and screen.usage()["day"] == 1
    else:
        assert not screen.pc.outputs and not screen.pc.sent and not screen.usage()
        assert first["turn_status"] == repeated["turn_status"] == "failed"
        assert ("취소" if case == "cancelled" else "원본") in (first if path == CHAT else repeated)["answer"]
        if case == "cancelled":
            assert screen.pc.run_status(run) == "cancelled"


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("permanent", [False, True])
async def test_lost_claim_and_read_only_recovery(screen, monkeypatch, path, permanent):
    await screen.ask()
    inner = screen.store._inner
    write, read = inner._run, screen.store.get_claw_run
    consumed, reads = [], []

    async def lose(sql, *args):
        result = await write(sql, *args)
        if "UPDATE claw_run_history SET status='cancelled'" in sql:
            consumed.append(True)
            raise TimeoutError("claim response lost")
        return result

    async def unavailable(*args, **kwargs):
        if consumed:
            reads.append(True)
            if permanent or len(reads) == 1:
                raise OSError("read unavailable")
        return await read(*args, **kwargs)

    monkeypatch.setattr(inner, "_run", lose)
    monkeypatch.setattr(screen.store, "get_claw_run", unavailable)
    status, first = await screen.say(path)
    assert status == 200 and len(reads) > 1
    monkeypatch.setattr(screen.store, "get_claw_run", read)
    snapshot = _snapshot(screen)
    _, second = await screen.say(_other(path))
    assert consumed == [True] and not screen.model.calls and not screen.transport.calls
    assert _snapshot(screen) == snapshot
    if permanent:
        assert not screen.pc.outputs and not screen.usage()
        assert "저장됐는지 확인하지 못" in (first if path == CHAT else second)["answer"]
        assert first["turn_status"] not in ("complete", "failed")
        assert second["turn_status"] not in ("complete", "failed")
    else:
        assert first["turn_status"] == second["turn_status"] == "complete"
        assert screen.pc.saved_paths() == ["a.txt"] and screen.usage()["day"] == 1


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("case", ["offline", "original", "usage", "cancelled"])
async def test_denial_and_late_approval_share_the_first_result(screen, monkeypatch, path, case):
    await screen.ask()
    if case == "offline":
        screen.pc.online.clear()
    elif case == "original":
        from app.chat_attachment_links import storage_key
        file_id = screen.db.execute("SELECT id FROM chat_attachments").fetchone()[0]
        await screen.files.r2_bucket.delete(storage_key(OWNER, file_id) + "/body")
    elif case == "usage":
        gate = screen.app.state.usage_gate
        gate.settings = replace(gate.settings, quota_salt="")
    else:
        await screen.store.update_claw_run_status(OWNER, screen.pc.waiting_cards()[0]["run_id"], "cancelled")
    gate_both = asyncio.Barrier(2)
    take = screen.store.consume_pc_command_confirmation

    async def overlap(*args, **kwargs):
        await gate_both.wait()
        return await take(*args, **kwargs)

    async with asyncio.timeout(12):
        monkeypatch.setattr(screen.store, "consume_pc_command_confirmation", overlap)
        one, two = await asyncio.gather(screen.say(path), screen.say(_other(path)))
        before = _snapshot(screen)
        late = await screen.say(CHAT)
        assert before == _snapshot(screen)
        assert not screen.pc.outputs and not screen.model.calls and not screen.transport.calls and not screen.usage()
        assert one[0] == two[0] == late[0] == (503 if case == "usage" else 200)
        if case == "usage":
            assert one == two == late and late[1]["error"]["code"] == "live_abuse_gate_unavailable"
        else:
            assert (one if path == CHAT else two) == late
            for _, reply in (one, two, late):
                assert reply["turn_status"] == "failed" and not reply.get("pc_pending")
                assert reply["error_code"] == late[1]["error_code"]


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("permanent", [False, True])
async def test_repeated_result_reads_never_repeat_a_write(screen, monkeypatch, path, permanent):
    await screen.ask()
    _, done = await screen.say(_other(path))
    assert done["turn_status"] == "complete"
    before = _snapshot(screen)
    first = screen.store._first
    reads = []

    async def read(sql, *args):
        if any(str(value).endswith("_saved") for value in args):
            reads.append(True)
            if permanent or len(reads) == 1:
                raise OSError("receipt not readable")
        return await first(sql, *args)

    monkeypatch.setattr(screen.store, "_first", read)
    _, answer = await screen.say(path)
    assert len(reads) > 1
    assert answer["turn_status"] == ("result_unconfirmed" if permanent else "complete")
    monkeypatch.setattr(screen.store, "_first", first)
    assert (await screen.say(CHAT))[1]["turn_status"] == "complete"
    assert screen.pc.saved_paths() == ["a.txt"] and before == _snapshot(screen)


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("ok", [False, True])
async def test_cancellation_after_take_keeps_the_actual_receipt(screen, monkeypatch, path, ok):
    from app import chat_attachment_pc_save as save

    await screen.ask()
    screen.pc.answers = lambda name: False
    monkeypatch.setattr(save, "_default_wait_seconds", lambda request: 0.05)
    status, waiting = await screen.say(path)
    assert status == 200 and waiting["pc_pending"]
    run = waiting["run_id"]
    assert await screen.store.update_claw_run_status(OWNER, run, "cancelled")
    assert await screen.pc.report(screen.pc.late[0], ok=ok) == 200
    before = _snapshot(screen)
    for address in (_other(path), path):
        _, result = await screen.say(address)
        assert result["turn_status"] == ("complete" if ok else "failed")
        assert not result.get("pc_pending") and screen.pc.run_status(run) == "cancelled"
        if address == CHAT:
            assert "a.txt" in result["answer"]
    assert before == _snapshot(screen) and screen.pc.saved_paths() == ["a.txt"]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_denial_between_list_and_latest_message_is_not_expiry(screen, monkeypatch, path):
    await screen.ask()
    screen.pc.online.clear()
    listed, release = asyncio.Event(), asyncio.Event()
    fetch = screen.store.list_recent_claw_runs

    async def pause(*args, **fields):
        rows = await fetch(*args, **fields)
        if not listed.is_set():
            listed.set()
            await release.wait()
        return rows

    async with asyncio.timeout(12):
        monkeypatch.setattr(screen.store, "list_recent_claw_runs", pause)
        follower = asyncio.create_task(screen.say(CHAT))
        try:
            await listed.wait()
            assert (await screen.say(path))[1]["turn_status"] == "failed"
            snapshot = _snapshot(screen)
        finally:
            release.set()
        late = await follower
        assert late == await screen.say(CHAT)
        assert not screen.usage() and not screen.pc.sent and _snapshot(screen) == snapshot


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_owned_counter_refusal_retains_the_original_http_status(screen, monkeypatch, path):
    from app.usage_gate import UsageDecision

    await screen.ask()
    calls = []

    async def limit(**kwargs):
        calls.append(True)
        return UsageDecision(False, code="rate_limited", status_code=429,
                             user_message="요청이 잠시 많습니다.", retry_after_seconds=60)

    monkeypatch.setattr(screen.app.state.usage_gate, "authorize", limit)
    first = await screen.say(path)
    before = _snapshot(screen)
    again = await screen.say(_other(path))
    assert first == again and first[0] == 429 and calls == [True]
    assert before == _snapshot(screen) and not screen.pc.sent and not screen.usage()


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_later_member_of_a_group_keeps_its_refusal_on_replay(screen, monkeypatch, path):
    a, b = await screen.upload(), await screen.upload("b.txt")
    await screen.ask(a, b)
    write = screen.store._inner._run
    claims = []

    async def pause(sql, *values):
        if "UPDATE claw_run_history SET status='cancelled'" in sql:
            claims.append(True)
            if len(claims) == 2:
                screen.db.execute("UPDATE chat_attachments SET purging_at=created_at WHERE id=?", (b["file_id"],))
        return await write(sql, *values)

    monkeypatch.setattr(screen.store._inner, "_run", pause)
    _, result = await screen.say(path)
    before = _snapshot(screen)
    _, again = await screen.say(CHAT)
    assert len(claims) == 2 and not screen.pc.outputs and not screen.usage()
    assert _snapshot(screen) == before
    assert result["turn_status"] == again["turn_status"] == "failed" and "원본" in again["answer"]
    if path == CHAT:
        assert again == result
