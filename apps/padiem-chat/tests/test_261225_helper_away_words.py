"""A direct-path PC whose helper fell silent is described with one sentence, everywhere.

The verdict (online, state, code) is asserted next to the words: only the words may differ from
the ones an old-path PC keeps.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import mcp_device_selection
from app.mesh_presence_rule import MESH_PRESENCE_MAX_AGE_SECONDS, choose_presence
from app.pc_connection_state import STATE_OFFLINE, STATE_READY, resolve_pc_connection_state
from app.pc_helper_away import HELPER_AWAY_TEXT, offline_words
from app.pc_job_liveness import PC_OFFLINE, liveness_fields
from app.pc_work_context import PcWorkContext, render_pc_work_context, resolve_pc_work_context
from _support.pc_connection_state import (
    NODE, OWNER, DriveStore, PairingStore, PresenceStore, _helper_row, _link, _presence_row, _request,
)

pytestmark = pytest.mark.asyncio
OLD = MESH_PRESENCE_MAX_AGE_SECONDS + 5


def rows(now):
    receipt = _presence_row(now, age=OLD)
    silent = choose_presence(receipt, device_id=NODE, direct=True, now=now,
                             asked_at=now - timedelta(seconds=OLD))
    asking = choose_presence(receipt, device_id=NODE, direct=True, now=now, asked_at=now)
    return {"silent": silent, "asking": asking, "old_path": receipt}


class QueuePresence(PresenceStore):
    """The queue-backed store answers asynchronously, as in production."""

    async def load(self, *, device_id):
        return super().load(device_id=device_id)


def request_for(row, now):
    return _request(pairing=PairingStore([_link()]), presence=QueuePresence(row),
                    drive=DriveStore(_helper_row(now)))


async def test_the_sentence_is_the_agreed_one():
    assert HELPER_AWAY_TEXT == "PC가 꺼져 있거나, 로그인하지 않았거나, 연결 프로그램이 멈춰 있어요."


@pytest.mark.parametrize("kind,state,reason", [
    ("silent", STATE_OFFLINE, "helper_away"), ("asking", STATE_READY, None),
    ("old_path", STATE_OFFLINE, None),
])
async def test_the_screen_gets_a_reason_only_for_a_silent_helper(kind, state, reason):
    now = datetime.now(timezone.utc)
    found = await resolve_pc_connection_state(
        request_for(rows(now)[kind], now), owner_id=OWNER, link=_link(), now=now)
    assert (found.state, found.offline_reason) == (state, reason)


async def test_a_refusal_keeps_its_own_words_for_every_other_pc():
    now = datetime.now(timezone.utc)
    for kind, expected in (("silent", HELPER_AWAY_TEXT), ("asking", "old"), ("old_path", "old")):
        state = request_for(rows(now)[kind], now).app.state
        assert await offline_words(state, NODE, "old") == expected, kind
    state = request_for(rows(now)["silent"], now).app.state
    assert await offline_words(state, NODE, "old", away="own") == "own"
    assert await offline_words(request_for(None, now).app.state, NODE, "old") == "old"


async def test_an_outside_call_is_refused_the_same_way_with_better_words():
    from app.mcp_gateway_execution import _pc_not_ready

    now = datetime.now(timezone.utc)
    denied = "이 토큰의 PC에 접근할 수 없습니다."
    for kind, reason, words in (("silent", "device_offline", HELPER_AWAY_TEXT),
                                ("old_path", "device_offline", denied),
                                ("silent", "mesh_grant_denied", denied)):
        refusal = await _pc_not_ready(request_for(rows(now)[kind], now), NODE, reason)
        assert (refusal.code, refusal.status_code, refusal.user_message) == (
            "chat_pc_target_unavailable", 403, words)


async def test_a_running_job_says_it_and_keeps_its_code():
    now = datetime.now(timezone.utc)
    dispatch = {"claimed": True, "claimed_until": (now + timedelta(seconds=30)).isoformat()}
    answers = {}
    for kind in ("silent", "old_path"):
        found = await liveness_fields(request_for(rows(now)[kind], now), dispatch=dispatch,
                                      device_id=NODE, now=now)
        assert found["code"] == PC_OFFLINE
        answers[kind] = found["answer"]
    assert answers["silent"].startswith(HELPER_AWAY_TEXT) and "job_id" in answers["silent"]
    assert answers["old_path"].startswith("PC와 연결이 잠시 끊겼어요.")


@pytest.mark.parametrize("kind", ["silent", "old_path", "asking"])
async def test_the_default_pc_refusal_still_names_the_pc(monkeypatch, kind):
    now = datetime.now(timezone.utc)

    async def targets(_request, _owner):
        return [{"device_id": NODE, "label": "작업실 PC", "id6": "abc123"}]

    monkeypatch.setattr(mcp_device_selection, "_owner_targets", targets)
    device = (await mcp_device_selection.owner_devices(
        request_for(rows(now)[kind], now), owner_id=OWNER))[0]
    assert device["online"] is (kind == "asking")
    assert device.get("helper_away", False) is (kind == "silent")
    refusal = mcp_device_selection.offline_default_refusal({
        "label": device["name"], "id6": device["id6"], "helper_away": device.get("helper_away", False)})
    assert "기본 PC(작업실 PC, id6 abc123)" in str(refusal)
    assert (HELPER_AWAY_TEXT in str(refusal)) is (kind == "silent")
    assert ("꺼져 있습니다." in str(refusal)) is (kind != "silent")


async def test_the_conversation_is_told_the_sentence_and_still_not_to_run(monkeypatch):
    now = datetime.now(timezone.utc)
    for kind in ("silent", "old_path"):
        context = await resolve_pc_work_context(
            request_for(rows(now)[kind], now), owner_id=OWNER, workspace_id="workspace",
            session_id="session", selected_device_id=NODE)
        assert context.selection_offline is True and context.tool_available is False
        assert context.offline_helper_away is (kind == "silent")
        text = render_pc_work_context(context)
        assert "PC 작업을 실행하지 마세요." in text
        assert (HELPER_AWAY_TEXT in text) is (kind == "silent")
    assert PcWorkContext(broker_status="ready").offline_helper_away is False
