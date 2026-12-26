"""마지막으로 확인된 도우미가 최소 버전 이상이면 PC 명령은 새 보고를 기다리지 않는다.

보고와 청하기를 담는 저장소, 버전 규칙, 명령을 큐에 넣는 길은 실제 것이다. PC를 읽는 실행기만 대역이고,
실제처럼 청을 받은 PC만 한 번 읽는다. 읽는 데는 언제나 DELAY만큼 걸린다.
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from app import chat_pc_front
from app import pc_helper_rollout as rollout
from app import pc_helper_version_routes as versions
from app.pc_helper_update_policy import load_update_view
from app.pc_helper_update_routes import command_update_denial
from _support.helper_report_world import (  # noqa: F401
    MANIFEST, OLD_SHA, PC, World, quick, ready, run_with_executor,
)
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from _support import queue_backed_command_store as production

DELAY = 0.4
HOUR = timedelta(hours=1)
REFUSED = (409, "pc_helper_update_required", "업데이트 후 사용할 수 있어요")


def helper(version):
    return ready(helper_version=version, helper_sha256=OLD_SHA, helper_build=OLD_SHA[:12])


class Pc(World):
    """``last``는 ``age`` 전에 온 보고, ``installed``는 지금 PC에 있는 도우미."""

    def __init__(self, monkeypatch, *, last=None, installed="0.3.0", age=HOUR, minimum="0.3.0", device=PC):
        super().__init__(observed=helper(installed))
        self.minimum = minimum
        monkeypatch.setattr(versions, "helper_manifest", lambda _state: self.manifest())

        async def offered(_state, _candidate, **_named):
            return self.manifest()

        monkeypatch.setattr(rollout, "device_offer", offered)
        if last is not None:
            asyncio.run(self.drive.upsert_helper_ready(
                device_id=device, state=helper(last), received_at=datetime.now(timezone.utc) - age))

    def manifest(self):
        return {**MANIFEST, "version": "0.4.0", "sha256": "e" * 64, "min_supported_version": self.minimum}

    async def executor(self):
        while not self._stop:
            for device in await self.drive.requested_helper_devices():
                await asyncio.sleep(DELAY)
                self.reads.append(device)
                await self.drive.upsert_helper_ready(
                    device_id=device, state=self.observed, received_at=datetime.now(timezone.utc))
            await asyncio.sleep(0.02)

    async def command(self):
        """(거절 또는 None, 걸린 시간)"""
        started = time.monotonic()
        answer = await command_update_denial(
            self.state, device_id=PC, command="whoami", user_mode=True, helper_update_control=False,
            now=datetime.now(timezone.utc))
        return answer, time.monotonic() - started

    async def until_read(self):
        while not self.reads:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)


def judge(pc):
    answer, seconds = run_with_executor(pc, pc.command)
    print("HELPER_WAIT answer=%s seconds=%.2f" % (answer and answer[1], seconds))
    return answer, seconds >= DELAY


@pytest.mark.parametrize("last", ["0.3.0", "0.3.1", "0.4.0"])
@pytest.mark.parametrize("age", [timedelta(seconds=125), HOUR, timedelta(days=9)])
def test_a_pc_last_seen_at_the_minimum_is_not_waited_for_and_is_asked_once(quick, monkeypatch, last, age):
    pc = Pc(monkeypatch, last=last, age=age)

    async def body():
        first = await pc.command()
        assert pc.reads == []  # 새 보고가 오기 전에 답했다
        await pc.until_read()
        return first, await pc.command()

    (answer, seconds), (again, _) = run_with_executor(pc, body)
    print("HELPER_WAIT stale-but-current seconds=%.2f" % seconds)
    assert (answer, again) == (None, None)
    assert pc.reads == [PC]


@pytest.mark.parametrize("last, age", [
    (None, HOUR), ("unknown", HOUR), ("0.2.9", HOUR), ("0.3.0-rc4", HOUR), ("0.4.0", -HOUR)],
    ids=["no-report", "no-version", "below", "candidate-below", "from-the-future"])
@pytest.mark.parametrize("installed, answer", [("0.3.0", None), ("0.2.9", REFUSED)])
def test_anything_else_waits_for_the_new_report_and_is_judged_on_it(
        quick, monkeypatch, last, age, installed, answer):
    pc = Pc(monkeypatch, last=None if last == "unknown" else last, installed=installed, age=age)
    if last == "unknown":
        asyncio.run(pc.drive.upsert_helper_ready(
            device_id=PC, state={key: value for key, value in helper("0.4.0").items() if key != "helper_version"},
            received_at=datetime.now(timezone.utc) - age))
    assert judge(pc) == (answer, True)
    assert pc.reads == [PC]


def test_a_minimum_that_was_raised_a_moment_ago_counts_at_once(quick, monkeypatch):
    pc = Pc(monkeypatch, last="0.3.0", installed="0.3.0", minimum="0.3.1")
    assert judge(pc) == (REFUSED, True)


def test_another_pcs_report_says_nothing_about_this_one(quick, monkeypatch):
    pc = Pc(monkeypatch, last="0.4.0", installed="0.2.9", device="node//another-pc")
    assert judge(pc) == (REFUSED, True)


def test_a_helper_put_back_to_an_old_version_is_refused_from_the_next_command(quick, monkeypatch):
    pc = Pc(monkeypatch, last="0.4.0", installed="0.2.9")

    async def body():
        first, _ = await pc.command()
        await pc.until_read()
        return first, (await pc.command())[0]

    assert run_with_executor(pc, body) == (None, REFUSED)
    assert pc.reads == [PC]


def test_a_known_old_helper_whose_pc_does_not_answer_is_judged_as_before(quick, monkeypatch):
    # 180초가 넘은 보고는 모르는 것이고, 모르는 것은 막지 않는다. 이 규칙은 그대로다.
    pc = Pc(monkeypatch, last="0.2.9")
    assert asyncio.run(pc.command())[0] is None
    recent = Pc(monkeypatch, last="0.2.9", age=timedelta(seconds=150))
    assert asyncio.run(recent.command())[0] == REFUSED


def test_every_other_reader_still_calls_an_old_report_unknown(monkeypatch):
    pc = Pc(monkeypatch, last="0.4.0")
    view = asyncio.run(load_update_view(pc.state, device_id=PC, now=datetime.now(timezone.utc)))
    assert view["helper_version"] is None and view["update_required"] is False


@pytest.mark.no_model
@pytest.mark.parametrize("last, installed, status, rows", [
    ("0.3.0", "0.3.0", 200, 1), ("0.2.9", "0.2.9", 409, 0), ("0.2.9", "0.3.0", 200, 1)],
    ids=["current", "old", "updated-since"])
def test_the_command_goes_to_the_pc_once_or_not_at_all(quick, monkeypatch, last, installed, status, rows):
    production.setup_auth(monkeypatch)
    pc = Pc(monkeypatch, last=last, installed=installed, device=production.DEVICE)
    connection = production.new_connection()
    store, _inner = production.wrapped_store(connection)
    state = production.app_state(store)
    state.mesh_device_drive_store = pc.drive

    async def body():
        return await chat_pc_front.answer_pc_command(
            production.Request({}, state), uid=production.OWNER, raw={}, user_text="내 PC hostname 알려줘",
            conversation_id=None, store=store, pc_context={
                "workspace_id": production.TENANT_WS, "pc_tools": {"device_id": production.DEVICE}})

    try:
        answer = run_with_executor(pc, body)
        assert answer.status_code == status, answer.body
        if status == 409:
            assert json.loads(answer.body)["error"]["code"] == "pc_helper_update_required"
        assert connection.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0] == rows
    finally:
        connection.close()
