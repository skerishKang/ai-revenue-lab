"""One attachment question, verified through both public Chat request paths."""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.approval_turn import CHAT, STREAM, SAVE, DESKTOP_ROOT, OTHER_ROOT, Screen, screen
from _support.pc_attachment_save import CONVERSATION, OWNER
from app import chat_attachment_links as links
from app import chat_routes


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_either_address_answers_the_same_card_once(screen, path):
    async with asyncio.timeout(12):
        await screen.ask()
        status, reply = await screen.say(path)
        assert status == 200
        assert screen.pc.saved_paths() == ["a.txt"]
        assert screen.model.calls == 0
        assert reply["turn_status"] == "complete"
        assert reply["conversation_id"] == CONVERSATION
        if path == CHAT:
            assert "a.txt" in reply["answer"]
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(("first", "second"), [(CHAT, STREAM), (STREAM, CHAT), (CHAT, CHAT), (STREAM, STREAM)])
async def test_resend_reads_finished_answers_without_charging_or_writing_again(screen, first, second):
    async with asyncio.timeout(12):
        await screen.ask(await screen.upload(), await screen.upload("b.txt"))
        assert (await screen.say(first))[1]["turn_status"] == "complete"
        status, reply = await screen.say(second)
        assert status == 200 and reply["turn_status"] == "complete"
        assert screen.pc.saved_paths() == ["a.txt", "b.txt"]
        assert screen.model.calls == 0
        assert reply["conversation_id"] == CONVERSATION
        if second == CHAT:
            assert "a.txt" in reply["answer"] and "b.txt" in reply["answer"]
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
async def test_two_readers_of_the_same_card_have_one_winner(screen, monkeypatch):
    async with asyncio.timeout(12):
        await screen.ask()
        both = asyncio.Barrier(2)
        take = screen.store.consume_pc_command_confirmation

        async def together(*args, **kwargs):
            await both.wait()
            return await take(*args, **kwargs)

        monkeypatch.setattr(screen.store, "consume_pc_command_confirmation", together)
        replies = await asyncio.gather(screen.say(CHAT), screen.say(STREAM))
        assert all(status == 200 for status, _ in replies)
        assert any(r["turn_status"] == "complete" for _, r in replies)
        assert screen.pc.saved_paths() == ["a.txt"]
        assert screen.model.calls == 0
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
async def test_disconnect_after_dispatch_only_polls_the_original_run(screen, monkeypatch):
    from app import chat_attachment_pc_save as save

    async with asyncio.timeout(12):
        await screen.ask()
        screen.pc.answers = lambda name: False
        monkeypatch.setattr(save, "_default_wait_seconds", lambda request: 0.05)
        sent = asyncio.Event()
        poll = save._poll_dispatch

        async def signal(*args, **kwargs):
            sent.set()
            return await poll(*args, **kwargs)

        monkeypatch.setattr(save, "_poll_dispatch", signal)
        pending = asyncio.create_task(screen.say(STREAM))
        await sent.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        status, result = await screen.say(CHAT)
        job = screen.pc.late[0]
        assert status == 200 and result["turn_status"] == "in_progress"
        assert result["pc_pending"] is True and result["run_id"] == job["run_id"]
        assert result["pc_pending_runs"][0]["run_id"] == job["run_id"]
        assert result["conversation_id"] == CONVERSATION
        assert await screen.pc.report(job) == 200
        answer = (await screen.say(CHAT))[1]
        assert answer["turn_status"] == "complete" and "a.txt" in answer["answer"]
        assert screen.pc.saved_paths() == ["a.txt"] and not screen.model.calls
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("case", ["owner", "conversation", "expired", "cancelled", "offline", "substituted",
                                  "body", "metadata", "missing", "newer_turn"])
async def test_invalid_confirmation_never_dispatches(screen, path, case, monkeypatch):
    import hashlib
    from datetime import datetime, timedelta, timezone
    from _support.multi_tool_result_storage import OTHER_OWNER
    from app import oracle_mesh_read_return_routes as routes
    from app.pc_command_confirmation import PENDING_PC_COMMAND_MAX_AGE_SECONDS

    async with asyncio.timeout(12):
        item = await screen.upload()
        await screen.ask(item)
        cid = CONVERSATION
        if case == "owner":
            monkeypatch.setattr(chat_routes, "current_user_id", lambda request: OTHER_OWNER)
        elif case == "conversation":
            cid = await screen.store.append_exchange(OWNER, None, "무관한 질문", "답", product_scope="b62-chat")
        elif case == "expired":
            old = datetime.now(timezone.utc) - timedelta(seconds=PENDING_PC_COMMAND_MAX_AGE_SECONDS + 60)
            screen.db.execute("UPDATE claw_run_history SET created_at=?", (old.isoformat(),))
        elif case == "cancelled":
            screen.db.execute("UPDATE claw_run_history SET status='cancelled'")
        elif case == "offline":
            screen.pc.online.clear()
        elif case == "substituted":
            target = routes._engine_pc_files_target

            async def changed(*args, **kw):
                value, error = await target(*args, **kw)
                assert value is not None
                value["target"]["device_id"] = "different-pc"
                return value, error

            monkeypatch.setattr(routes, "_engine_pc_files_target", changed)
        elif case == "newer_turn":
            await screen.store.append_exchange(OWNER, cid, SAVE, "다른 답", product_scope="b62-chat")
        else:
            meta, original = await screen.files.read_owner_attachment(OWNER, item["file_id"])
            base = links.storage_key(OWNER, item["file_id"])
            bucket = screen.files.r2_bucket
            if case == "missing":
                await bucket.delete(base + "/body")
            else:
                replacement = b"x" * len(original)
                await bucket.put(base + "/body", replacement)
                if case == "metadata":
                    meta["sha256"] = hashlib.sha256(replacement).hexdigest()
                    await bucket.put(base + "/meta.json", json.dumps(meta).encode())
        status, reply = await screen.say(path, cid=cid)
        assert not screen.pc.sent and not screen.pc.outputs
        if case == "owner":
            assert status == 404 and not screen.usage()
        elif case in {"conversation", "newer_turn"}:
            assert screen.model.calls == 1
        else:
            assert status == 200 and reply["turn_status"] == "failed" and reply["error_code"]
            assert not screen.model.calls
            assert not screen.usage()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("text", ["아니요", "다른 질문입니다"])
async def test_unrelated_turn_remains_a_normal_answer(screen, path, text):
    async with asyncio.timeout(12):
        await screen.ask()
        status, _ = await screen.say(path, text)
        assert status == 200 and screen.model.calls == 1 and not screen.pc.sent
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}
        await screen.say(CHAT)
        assert not screen.pc.sent


@pytest.mark.asyncio
async def test_direct_save_and_input_refusal_are_not_counted(monkeypatch, tmp_path):
    async with asyncio.timeout(12):
        screen = Screen(monkeypatch, tmp_path, confirm=False)
        try:
            file = await screen.upload()
            status, _ = await screen.say(STREAM, SAVE, attachments=[file])
            assert status == 422 and not screen.pc.sent
            status, reply = await screen.say(CHAT, SAVE, attachments=[file])
            assert status == 200 and reply["turn_status"] == "complete"
            assert screen.pc.saved_paths() == ["a.txt"] and not screen.model.calls
            assert not screen.usage()
        finally:
            screen.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("loss", ["none", "one", "all", "uncertain", "response_lost"])
async def test_keep_answer_and_distinguish_missing_links(screen, monkeypatch, loss):
    async with asyncio.timeout(12):
        one, two = await screen.upload(), await screen.upload("b.txt")
        files = [one, two]
        if loss != "all":
            await links.link_saved_turn(screen.store, CONVERSATION, [one])
        if loss in ("one", "all"):
            screen.db.execute("DELETE FROM chat_attachments WHERE id=?", (two["file_id"],))
            if loss == "all":
                screen.db.execute("DELETE FROM chat_attachments")
        run = links._run

        async def error(binding, sql, *args):
            if loss == "uncertain" and "chat_attachment_links" in sql and sql.lstrip().startswith("SELECT"):
                raise RuntimeError("synthetic read loss")
            result = await run(binding, sql, *args)
            if loss == "response_lost" and "INSERT OR IGNORE INTO chat_attachment_links" in sql:
                raise RuntimeError("synthetic write reply loss")
            return result

        monkeypatch.setattr(links, "_run", error)
        status, reply = await screen.say(CHAT, "두 문서를 요약해 주세요", attachments=files)
        assert status == 200 and reply["answer"] == "일반 답"
        assert reply["conversation_id"] == CONVERSATION and screen.model.calls == 1
        assert len(reply["attachments"]) == 2
        if loss in {"none", "response_lost"}:
            assert "save_notice" not in reply
        elif loss == "uncertain":
            assert "확인" in reply["save_notice"]
        else:
            assert "첨부" in reply["save_notice"] and "빠" in reply["save_notice"]
            assert ("일부" in reply["save_notice"]) == (loss == "one")


@pytest.mark.asyncio
@pytest.mark.parametrize("reply_lost", ["exception", "pc_attachment_dispatch_failed", "oracle_mesh_command_uncertain",
                                      "oracle_mesh_dispatch_unavailable"])
async def test_lost_queue_acknowledgment_follows_the_existing_run(screen, monkeypatch, reply_lost):
    from app import chat_attachment_pc_save as save

    async with asyncio.timeout(12):
        await screen.ask()
        screen.pc.answers = lambda name: False
        queue = save.queue_attachment_commands

        async def lose_ack(*args, **kwargs):
            await queue(*args, **kwargs)
            if reply_lost == "exception":
                raise TimeoutError("acknowledgment lost")
            return None, {"code": reply_lost}

        monkeypatch.setattr(save, "queue_attachment_commands", lose_ack)
        _, waiting = await screen.say(CHAT)
        job = screen.pc.late[0]
        assert waiting["pc_pending"] and waiting["run_id"] == job["run_id"]
        assert (await screen.say(STREAM))[1]["run_id"] == job["run_id"]
        assert await screen.pc.report(job) == 200
        _, saved = await screen.say(CHAT)
        assert saved["turn_status"] == "complete" and "a.txt" in saved["answer"]
        assert screen.pc.saved_paths() == ["a.txt"] and not screen.model.calls
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
async def test_usage_refusal_cannot_write_or_charge(screen):
    from dataclasses import replace

    async with asyncio.timeout(12):
        await screen.ask()
        gate = screen.app.state.usage_gate
        gate.settings = replace(gate.settings, quota_salt="")
        status, reply = await screen.say(CHAT)
        assert status == 503 and reply["error"]["code"] == "live_abuse_gate_unavailable"
        assert not screen.pc.sent and not screen.model.calls and not screen.usage()


@pytest.mark.asyncio
async def test_changed_second_file_invalidates_the_whole_question(screen):
    async with asyncio.timeout(12):
        second = await screen.upload("b.txt")
        await screen.ask(await screen.upload(), second)
        await screen.files.r2_bucket.put(links.storage_key(OWNER, second["file_id"]) + "/body", b"other")
        _, reply = await screen.say(CHAT)
        assert reply["turn_status"] == "failed" and reply["error_code"]
        assert not screen.pc.sent and not screen.pc.outputs and not screen.usage()


@pytest.mark.asyncio
async def test_completed_json_preserves_settled_and_pending_files(screen, monkeypatch):
    from app import chat_attachment_pc_save as save

    async with asyncio.timeout(12):
        await screen.ask(await screen.upload(), await screen.upload("b.txt"))
        screen.pc.answers = lambda name: name != "b.txt"
        monkeypatch.setattr(save, "_default_wait_seconds", lambda request: 0.1)
        status, first = await screen.say(CHAT)
        assert status == 200 and first["answer"] and first["pc_pending"]
        assert first["turn_status"] == "in_progress" and first["conversation_id"] == CONVERSATION
        assert first["pc_settled_failed"] is False and "a.txt" in first["pc_settled_answer"]
        assert first["run_id"] == screen.pc.late[0]["run_id"]
        assert [row["run_id"] for row in first["pc_pending_runs"]] == [first["run_id"]]
        _, second = await screen.say(STREAM)
        assert second["run_id"] == first["run_id"]
        assert second["pc_settled_answer"] == first["pc_settled_answer"]
        assert screen.pc.saved_paths() == ["a.txt", "b.txt"]
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
async def test_wrong_owner_and_duplicate_link_do_not_prove_another_file_was_kept(screen):
    from _support.multi_tool_result_storage import OTHER_OWNER

    async with asyncio.timeout(12):
        first, other = await screen.upload(), await screen.upload("b.txt")
        screen.db.execute("UPDATE chat_attachments SET user_id=? WHERE id=?", (OTHER_OWNER, other["file_id"]))
        result = {"answer": "답"}
        await links.keep_saved_turn(result, screen.store, CONVERSATION, [first, first, other])
        assert result["answer"] == "답" and "일부" in result["save_notice"]
        assert screen.db.execute("SELECT COUNT(*) FROM chat_attachment_links").fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", ["turn", "question", "second_card"])
async def test_latest_question_checked_in_each_consume_update(screen, monkeypatch, interrupt):
    async with asyncio.timeout(12):
        await screen.ask(await screen.upload(), await screen.upload("b.txt"))
        write = screen.store._inner._run
        updates = []

        async def interleave(sql, *values):
            if "UPDATE claw_run_history SET status='cancelled'" in sql:
                updates.append(sql)
                if len(updates) == (2 if interrupt == "second_card" else 1):
                    if interrupt == "question":
                        await screen.ask(await screen.upload("new.txt"))
                    else:
                        await screen.store.append_exchange(OWNER, CONVERSATION, SAVE, "다른 답", product_scope="b62-chat")
            return await write(sql, *values)

        monkeypatch.setattr(screen.store._inner, "_run", interleave)
        status, reply = await screen.say(CHAT)
        assert updates and status == 200 and reply["turn_status"] == "failed"
        assert not screen.pc.sent and not screen.pc.outputs and not screen.model.calls and not screen.usage()
        assert len(screen.pc.waiting_cards()) == {"turn": 2, "question": 3, "second_card": 1}[interrupt]
        if interrupt == "question":
            assert (await screen.say(CHAT))[1]["turn_status"] == "complete"
            assert screen.pc.saved_paths() == ["new.txt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["same_label", "root", "relative", "target_path"])
async def test_approved_location_cannot_move(screen, monkeypatch, change):
    from app import chat_attachment_pc_save as save
    from app import oracle_mesh_read_return_routes as routes

    async with asyncio.timeout(12):
        await screen.ask()
        folders = routes._engine_pc_files_target
        resolve = save.resolve_attachment_target

        async def moved(*args, **kwargs):
            value, error = await folders(*args, **kwargs)
            assert value is not None and error is None
            for root in value["roots"]:
                if root["label"] == "바탕화면":
                    root["path"] = OTHER_ROOT
            return value, error

        async def changed(*args, **kwargs):
            target, error = await resolve(*args, **kwargs)
            assert target is not None and error is None
            target[change] = "other.txt" if change == "relative" else OTHER_ROOT
            return target, error

        if change == "same_label":
            monkeypatch.setattr(routes, "_engine_pc_files_target", moved)
        else:
            monkeypatch.setattr(save, "resolve_attachment_target", changed)
        status, result = await screen.say(CHAT)
        assert status == 200 and result["turn_status"] == "failed"
        assert not screen.pc.sent and not screen.pc.outputs and not screen.model.calls
        if change == "same_label":
            assert not screen.usage()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("after", ["list", "marker"])
async def test_winner_approved_between_reads_does_not_fall_through(screen, monkeypatch, path, after):
    async with asyncio.timeout(12):
        await screen.ask()
        method = "list_recent_claw_runs" if after == "list" else "_first"
        read = getattr(screen.store, method)
        listed = asyncio.Event()
        release = asyncio.Event()

        async def pause(*args, **kwargs):
            rows = await read(*args, **kwargs)
            if not listed.is_set() and (after == "list" or "AS last_user" in args[0]):
                listed.set()
                await release.wait()
            return rows

        monkeypatch.setattr(screen.store, method, pause)
        loser = asyncio.create_task(screen.say(path))
        try:
            await listed.wait()
            assert (await screen.say(CHAT))[1]["turn_status"] == "complete"
        finally:
            release.set()
        status, again = await loser
        assert not screen.model.calls and screen.pc.saved_paths() == ["a.txt"]
        assert status == 200 and again["turn_status"] == "complete"
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("both_read", [False, True])
async def test_repeat_before_winner_stages_only_follows_original_run(screen, monkeypatch, both_read):
    async with asyncio.timeout(12):
        await screen.ask()
        consumed = asyncio.Event()
        release = asyncio.Event()
        take = screen.store.consume_pc_command_confirmation
        ready = asyncio.Barrier(2) if both_read else None

        async def pause(*args, **kwargs):
            if ready is not None:
                await ready.wait()
            won = await take(*args, **kwargs)
            if won:
                consumed.set()
                await release.wait()
            return won

        monkeypatch.setattr(screen.store, "consume_pc_command_confirmation", pause)
        requests = [asyncio.create_task(screen.say(CHAT))]
        if both_read:
            requests.append(asyncio.create_task(screen.say(CHAT)))
        try:
            await consumed.wait()
            if not both_read:
                requests.append(asyncio.create_task(screen.say(CHAT)))
            done, pending = await asyncio.wait(requests, return_when=asyncio.FIRST_COMPLETED)
            status, waiting = done.pop().result()
            assert not screen.pc.sent and not screen.model.calls and not screen.usage()
        finally:
            release.set()
            await asyncio.gather(*requests)
        assert status == 200 and waiting["turn_status"] == "in_progress"
        assert "다시 첨부" not in waiting["answer"] and waiting["pc_pending"]
        assert pending.pop().result()[1]["turn_status"] == "complete"
        assert waiting["run_id"] == screen.pc.sent[0]["run_id"] == waiting["pc_pending_runs"][0]["run_id"]
        assert screen.pc.saved_paths() == ["a.txt"] and not screen.model.calls
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_at", [1, 2])
async def test_cancelled_during_consume_is_not_a_winner(screen, monkeypatch, cancel_at):
    async with asyncio.timeout(12):
        await screen.ask(await screen.upload(), await screen.upload("b.txt"))
        take = screen.store.consume_pc_command_confirmation
        attempts = []

        async def cancel(uid, run_id, **kwargs):
            attempts.append(run_id)
            if len(attempts) == cancel_at:
                await screen.store.update_claw_run_status(uid, run_id, "cancelled")
            return await take(uid, run_id, **kwargs)

        monkeypatch.setattr(screen.store, "consume_pc_command_confirmation", cancel)
        for path in (CHAT, STREAM):
            _, result = await screen.say(path)
            assert result["turn_status"] == "failed" and not result.get("pc_pending")
        assert not screen.pc.sent and not screen.model.calls and not screen.usage()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", ["a.txt", "b.txt"])
@pytest.mark.parametrize("lost_ack", [False, True])
async def test_partial_stage_failure_preserves_the_other_result(screen, monkeypatch, failed, lost_ack):
    async with asyncio.timeout(12):
        await screen.ask(await screen.upload(), await screen.upload("b.txt"))
        record = screen.store._inner.record_claw_run
        attempts = []

        async def fail_one(**kwargs):
            if kwargs["action"] == "pc_files_query":
                attempts.append(kwargs["run_id"])
                if len(attempts) == (1 if failed == "a.txt" else 2):
                    if lost_ack:
                        await record(**kwargs)
                    raise OSError("stage unavailable")
            return await record(**kwargs)

        monkeypatch.setattr(screen.store._inner, "record_claw_run", fail_one)
        other = "a.txt" if failed == "b.txt" else "b.txt"
        _, first = await screen.say(CHAT)
        assert first["turn_status"] == "failed" and first["failed_attachment_names"] == [failed]
        assert other in first["answer"] and screen.pc.saved_paths() == [other]
        _, replay = await screen.say(CHAT)
        assert not screen.model.calls and screen.pc.saved_paths() == [other]
        assert replay["turn_status"] == "failed" and not replay.get("pc_pending")
        assert other in replay["answer"] and failed in replay["answer"]
        assert replay["failed_attachment_names"] == [failed]
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["chunk", "commit"])
@pytest.mark.parametrize("loss", ["exception", "pc_attachment_dispatch_failed", "oracle_mesh_command_uncertain",
                                  "oracle_mesh_dispatch_unavailable"])
async def test_chunk_loss_never_waits_for_an_unsent_commit(screen, monkeypatch, phase, loss):
    from app import mcp_pc_attachment as transfer

    async with asyncio.timeout(12):
        await screen.ask()
        screen.pc.answers = lambda name: False
        send = transfer._dispatch
        calls = []

        async def lose_one_reply(*args, **kwargs):
            part = "commit" if kwargs.get("job_operation") else "chunk"
            calls.append(part)
            result = await send(*args, **kwargs)
            if part != phase:
                return result
            if loss == "exception":
                raise TimeoutError("lost reply")
            return None, {"code": loss}

        monkeypatch.setattr(transfer, "_dispatch", lose_one_reply)
        _, first = await screen.say(CHAT)
        _, replay = await screen.say(CHAT)
        if phase == "chunk":
            assert calls == ["chunk"] and not screen.pc.sent
            assert first["turn_status"] == replay["turn_status"] == "failed"
            assert not first.get("pc_pending") and not replay.get("pc_pending")
            assert "a.txt" in first["answer"] and "a.txt" in replay["answer"]
        else:
            assert calls == ["chunk", "commit"]
            job = screen.pc.late[0]
            assert first["pc_pending"] and replay["pc_pending"]
            assert first["run_id"] == replay["run_id"] == job["run_id"]
            assert await screen.pc.report(job) == 200
            assert (await screen.say(CHAT))[1]["turn_status"] == "complete"
        assert not screen.model.calls and screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("finished", [False, True])
async def test_replay_retains_original_names_for_each_result(screen, monkeypatch, path, finished):
    from app import chat_attachment_pc_save as save
    from app.chat_attachment_pc_result import UNCONFIRMED_NAMES_PREFIX

    async with asyncio.timeout(12):
        await screen.ask(await screen.upload("first.txt"), await screen.upload("둘째.txt"))
        screen.pc.answers = lambda name: name == "first.txt"
        monkeypatch.setattr(save, "_default_wait_seconds", lambda request: 0.05)
        _, first = await screen.say(CHAT)
        pending, = screen.pc.late
        assert first["pc_pending_runs"] == [
            {"run_id": pending["run_id"], "no_result": UNCONFIRMED_NAMES_PREFIX + "둘째.txt"},
        ]
        if finished:
            assert await screen.pc.report(pending, ok=False) == 200
        _, replay = await screen.say(path)
        if finished:
            assert replay["turn_status"] == "failed" and replay["failed_attachment_names"] == ["둘째.txt"]
        else:
            assert replay["pc_pending_runs"] == first["pc_pending_runs"]
            assert replay["pc_settled_answer"] == first["pc_settled_answer"]
        assert not screen.model.calls and screen.pc.saved_paths() == ["first.txt", "둘째.txt"]
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_preflight_miss_cannot_approve_a_later_question(screen, monkeypatch, path):
    from app import chat_attachment_pc_confirm as confirm

    async with asyncio.timeout(12):
        select = confirm._question_cards
        reads = []

        async def insert_after_lookup(*args, **kwargs):
            result = await select(*args, **kwargs)
            reads.append(result is None)
            if len(reads) == 1:
                await screen.ask()
            return result

        monkeypatch.setattr(confirm, "_question_cards", insert_after_lookup)
        status, _ = await screen.say(path)
        assert status == 200 and not screen.pc.sent and not screen.pc.outputs
        assert reads == [True] and len(screen.pc.waiting_cards()) == 1
        assert screen.model.calls == 1
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("change", ["unchanged", "root", "relative", "device", "missing_device", "revoked",
                                    "error", "resolver_timeout"])
async def test_live_location_after_chunk_before_commit(screen, monkeypatch, path, change):
    from app import mcp_pc_attachment as transfer
    from app import oracle_mesh_read_return_routes as routes

    async with asyncio.timeout(12):
        await screen.ask()
        folders = routes._engine_pc_files_target
        send = transfer._dispatch
        calls = []
        checked = []

        async def track(*args, **kwargs):
            result = await send(*args, **kwargs)
            calls.append("commit" if kwargs.get("job_operation") else "chunk")
            return result

        async def registered(*args, **kwargs):
            value, error = await folders(*args, **kwargs)
            assert value is not None and error is None
            if calls == ["chunk"]:
                checked.append(True)
                desktop = next(root for root in value["roots"] if root["label"] == "바탕화면")
                if change == "root":
                    desktop["path"] = OTHER_ROOT
                elif change == "relative":
                    value["roots"] = [{**desktop, "label": "renamed"}]
                elif change == "device":
                    value["target"]["device_id"] = "changed"
                elif change == "missing_device":
                    del value["target"]["device_id"]
                elif change == "revoked":
                    value["authorized"] = False
                elif change == "error":
                    raise OSError("registration unavailable")
            return value, error

        async def unavailable(*args, **kwargs):
            checked.append(calls == ["chunk"])
            raise TimeoutError("target lookup unavailable")

        if change == "resolver_timeout":
            monkeypatch.setattr(transfer, "resolve_attachment_target", unavailable)
        monkeypatch.setattr(transfer, "_dispatch", track)
        monkeypatch.setattr(routes, "_engine_pc_files_target", registered)
        status, reply = await screen.say(path)
        _, again = await screen.say(CHAT)
        assert status == 200 and not screen.model.calls
        if change == "unchanged":
            assert calls == ["chunk", "commit"] and screen.pc.saved_paths() == ["a.txt"]
            operation = screen.pc.sent[0]["operation"]
            assert operation["chat_save"] == {"name": "a.txt", "target_path": DESKTOP_ROOT + "/a.txt"}
            assert reply["turn_status"] == again["turn_status"] == "complete"
        else:
            assert calls == ["chunk"] and not screen.pc.sent
            assert reply["turn_status"] == again["turn_status"] == "failed"
            assert not reply.get("pc_pending") and not again.get("pc_pending")
            assert reply["failed_attachment_names"] == again["failed_attachment_names"] == ["a.txt"]
        assert checked == [True] and screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("lost_at", [1, 2])
async def test_consumption_reply_lost_after_conditional_update(screen, monkeypatch, path, lost_at):
    from app.history_run_summary import MAX_RUN_RESULT_SUMMARY_CHARS

    async with asyncio.timeout(12):
        await screen.ask(await screen.upload(), await screen.upload("b.txt"))
        write = screen.store._inner._run
        updates = []

        async def lose(sql, *values):
            result = await write(sql, *values)
            if "UPDATE claw_run_history SET status='cancelled'" in sql:
                updates.append(True)
                if len(updates) == lost_at:
                    raise TimeoutError("conditional update reply lost")
            return result

        monkeypatch.setattr(screen.store._inner, "_run", lose)
        status, result = await screen.say(path)
        _, replay = await screen.say(STREAM if path == CHAT else CHAT)
        assert status == 200 and result["turn_status"] == replay["turn_status"] == "complete"
        assert len(updates) == 2 and screen.pc.saved_paths() == ["a.txt", "b.txt"]
        sizes = screen.db.execute("SELECT length(result_summary) FROM claw_run_history WHERE action='pc_command'")
        assert all(row[0] <= MAX_RUN_RESULT_SUMMARY_CHARS for row in sizes)
        assert not screen.model.calls and screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
async def test_lost_loser_response_cannot_take_the_winners_claim(screen, monkeypatch):
    async with asyncio.timeout(12):
        await screen.ask()
        write = screen.store._inner._run
        entered, won, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def overlap(sql, *values):
            if "UPDATE claw_run_history SET status='cancelled'" not in sql:
                return await write(sql, *values)
            if not entered.is_set():
                entered.set()
                await won.wait()
                await write(sql, *values)
                raise TimeoutError("loser reply lost")
            result = await write(sql, *values)
            won.set()
            await release.wait()
            return result

        monkeypatch.setattr(screen.store._inner, "_run", overlap)
        loser = asyncio.create_task(screen.say(STREAM))
        await entered.wait()
        winner = asyncio.create_task(screen.say(CHAT))
        try:
            _, waiting = await loser
            assert not screen.pc.outputs and not screen.usage()
        finally:
            release.set()
            _, result = await winner
        assert waiting["turn_status"] == "in_progress" and waiting["pc_pending"]
        assert result["turn_status"] == (await screen.say(CHAT))[1]["turn_status"] == "complete"
        assert screen.pc.saved_paths() == ["a.txt"] and waiting["run_id"] == screen.pc.sent[0]["run_id"]
        assert not screen.model.calls and screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("names", [["a.txt"], ["a.txt", "b.txt"]])
@pytest.mark.parametrize("failure", ["runs", "runs_lost", "approval", "approval_lost", "approval_refused"])
async def test_all_stages_failed_keeps_the_same_refusal(screen, monkeypatch, path, names, failure):
    from app.chat_attachment_pc_result import failed_answer

    async with asyncio.timeout(12):
        await screen.ask(*[await screen.upload(name) for name in names])
        inner = screen.store._inner
        record = inner.record_claw_run
        mark = inner.record_chat_pc_drive_run
        marks = []
        runs = []

        async def fail_runs(**kwargs):
            runs.append(kwargs["run_id"])
            if failure == "runs_lost":
                await record(**kwargs)
            raise OSError("execution row unavailable")

        async def approval(**kwargs):
            marks.append(kwargs["user_message_id"])
            if failure == "approval_refused":
                return None
            if failure == "approval_lost":
                await mark(**kwargs)
            if failure.startswith("approval"):
                raise OSError("approval unavailable")
            return await mark(**kwargs)

        monkeypatch.setattr(inner, "record_chat_pc_drive_run", approval)
        if failure.startswith("runs"):
            monkeypatch.setattr(inner, "record_claw_run", fail_runs)
        for address in (path, STREAM if path == CHAT else CHAT, CHAT):
            status, reply = await screen.say(address)
            assert status == 200 and reply["turn_status"] == "failed" and not reply.get("pc_pending")
            assert reply["conversation_id"] == CONVERSATION and reply["failed_attachment_names"] == names
            if address == CHAT:
                assert reply["answer"] == "\n".join(failed_answer(name) for name in names)
        assert len(marks) == 1 and len(runs) == (len(names) if failure.startswith("runs") else 0)
        if failure not in {"approval", "approval_refused"}:
            latest = screen.db.execute("SELECT id FROM messages WHERE role='user' ORDER BY sequence_number DESC LIMIT 1")
            assert latest.fetchone()[0] == marks[0]
        assert not screen.pc.outputs and not screen.pc.sent and not screen.model.calls
        assert screen.usage() == {"minute": 1, "day": 1, "global_day": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["refused", "exception", "stored_but_lost", "stored_but_false"])
async def test_question_requires_a_stored_assistant_message(screen, monkeypatch, failure):
    from app.chat_attachment_pc_confirm import ASK_SAVE_SUFFIX

    async with asyncio.timeout(12):
        append = screen.store.append_step_result_message
        attempts = []

        async def uncertain(**kwargs):
            attempts.append(kwargs["message_id"])
            if failure.startswith("stored"):
                await append(**kwargs)
            if failure in {"refused", "stored_but_false"}:
                return False
            raise OSError("append reply unavailable")

        monkeypatch.setattr(screen.store, "append_step_result_message", uncertain)
        status, reply = await screen.say(CHAT, SAVE, attachments=[await screen.upload(), await screen.upload("b.txt")])
        assert status == 200 and reply["conversation_id"] == CONVERSATION and len(attempts) == 1
        assert not screen.pc.outputs and not screen.usage() and not screen.model.calls
        stored = screen.db.execute("SELECT content FROM messages WHERE role='assistant' AND id=?", (attempts[0],))
        if failure.startswith("stored"):
            assert stored.fetchone()[0] == reply["answer"] and reply["turn_status"] == "needs_confirmation"
            assert len(screen.pc.waiting_cards()) == 2
            assert (await screen.say(STREAM))[1]["turn_status"] == "complete"
            assert screen.pc.saved_paths() == ["a.txt", "b.txt"]
        else:
            assert stored.fetchone() is None and reply["turn_status"] == "failed" and reply["error_code"]
            assert ASK_SAVE_SUFFIX not in reply["answer"] and not screen.pc.waiting_cards()
            rows = screen.db.execute("SELECT status FROM claw_run_history WHERE action='pc_command'")
            assert [row[0] for row in rows] == ["cancelled", "cancelled"]
            await screen.say(STREAM)
            assert not screen.pc.outputs and not screen.pc.sent


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_expiry_between_listing_and_marker_is_a_refusal(screen, monkeypatch, path):
    from datetime import datetime, timedelta
    from app import chat_attachment_pc_confirm as confirm
    from app.pc_command_confirmation import PENDING_PC_COMMAND_MAX_AGE_SECONDS

    async with asyncio.timeout(12):
        await screen.ask()
        listing = screen.store.list_recent_claw_runs
        seen = []

        class Elapsed(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(seconds=PENDING_PC_COMMAND_MAX_AGE_SECONDS + 1)

        async def expire_after_list(*args, **kwargs):
            rows = await listing(*args, **kwargs)
            if not seen:
                seen.append(rows[0]["status"])
                monkeypatch.setattr(confirm, "datetime", Elapsed)
            return rows

        monkeypatch.setattr(screen.store, "list_recent_claw_runs", expire_after_list)
        status, result = await screen.say(path)
        assert seen == ["waiting_approval"] and status == 200 and result["turn_status"] == "failed"
        assert result["conversation_id"] == CONVERSATION and result["error_code"]
        assert screen.pc.shown()[-1]["content"] == confirm.ATTACHMENT_SAVE_CARD_EXPIRED
        assert not screen.pc.outputs and not screen.pc.sent and not screen.model.calls and not screen.usage()
