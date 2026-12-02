"""#9098: the command original's ceiling follows the caller's verified grade.

A verified administrator's command output has no ceiling of ours. A member keeps
the host-configured limit, which the local host leaves unset (no ceiling) and the
store default bounds otherwise. The host setting only ever bounds a member.
"""
from __future__ import annotations

import asyncio
import hashlib

import pytest

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS as PC_ADMIN_LIMITS, MEMBER_LIMITS as PC_MEMBER_LIMITS
from app.history import HistoryError
from _support.mesh_dispatch import (
    CONVERSATION, MID, OWNER, RUN, _dispatch_kwargs, fixture,
)

HOST_LIMIT = 1_000
# Each writer gates differently: the over-budget original is only checked above the
# 8,000-character preview, the command result by its own byte check. Each case gives
# the host limit, a text over it and a text under it for that writer.
CASES = [
    ("store_oracle_mesh_original", 10_000, "가" * 9_000, "a" * 9_000),
    ("store_oracle_mesh_command_result", HOST_LIMIT, "가" * HOST_LIMIT, "a" * HOST_LIMIT),
]
STORE_METHODS = tuple(case[0] for case in CASES)


def _stage(store, run_id=RUN) -> str:
    asyncio.run(store.record_claw_run(
        user_id=OWNER, run_id=run_id, channel="web", action="txt_read",
        title="Claw: probe", status="pending", conversation_id=CONVERSATION,
        workspace_id="ws-1",
    ))
    row = asyncio.run(store.create_oracle_mesh_dispatch(**_dispatch_kwargs(run_id=run_id)))
    return row["dispatch_id"]


def _pin(store, dispatch_id, raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    assert asyncio.run(store.record_oracle_mesh_first_result(
        dispatch_id=dispatch_id, content_sha256=digest, content_bytes=len(raw),
    )) is True
    return digest


def _grade(store, limits) -> None:
    async def resolve(_user_id):
        return limits

    store._verified_pc_limits_for_owner = resolve


def _save(store, method: str, text: str) -> str:
    body = text.encode("utf-8")
    dispatch_id = _stage(store)
    digest = _pin(store, dispatch_id, body)
    fields = dict(user_id=OWNER, dispatch_id=dispatch_id, conversation_id=CONVERSATION,
                  message_id=MID, raw=text, expected_sha256=digest, expected_bytes=len(body))
    asyncio.run(getattr(store, method)(**fields))
    return dispatch_id


def _read_back(store, dispatch_id: str) -> bytes:
    payload, _pinned = asyncio.run(store.read_oracle_mesh_original(
        user_id=OWNER, dispatch_id=dispatch_id, conversation_id=CONVERSATION, message_id=MID))
    return payload


@pytest.mark.parametrize("method", STORE_METHODS)
def test_a_verified_admin_command_original_has_no_ceiling_even_over_a_host_limit(tmp_path, method: str) -> None:
    store, bucket = fixture(tmp_path)
    store.mesh_command_output_max_bytes = HOST_LIMIT
    _grade(store, PC_ADMIN_LIMITS)
    text = "가" * 1_000_000  # 3,000,000 bytes: far over the host limit
    dispatch_id = _save(store, method, text)
    assert _read_back(store, dispatch_id) == text.encode("utf-8")
    assert len(bucket.objects) == 1


@pytest.mark.parametrize("method,limit,over,under", CASES)
def test_a_member_command_original_keeps_the_host_limit(tmp_path, method, limit, over, under) -> None:
    store, bucket = fixture(tmp_path)
    store.mesh_command_output_max_bytes = limit
    _grade(store, PC_MEMBER_LIMITS)
    assert len(over.encode("utf-8")) > limit
    with pytest.raises(HistoryError, match="bounded storage envelope|was not stored"):
        _save(store, method, over)
    assert bucket.objects == {}


@pytest.mark.parametrize("method,limit,over,under", CASES)
def test_a_member_command_original_under_the_host_limit_is_stored(tmp_path, method, limit, over, under) -> None:
    store, _bucket = fixture(tmp_path)
    store.mesh_command_output_max_bytes = limit
    _grade(store, PC_MEMBER_LIMITS)
    assert len(under.encode("utf-8")) <= limit
    dispatch_id = _save(store, method, under)
    assert _read_back(store, dispatch_id) == under.encode("utf-8")


@pytest.mark.parametrize("method,limit,over,under", CASES)
def test_a_failed_grade_is_the_member_row_for_the_command_ceiling(tmp_path, method, limit, over, under) -> None:
    store, bucket = fixture(tmp_path)
    store.mesh_command_output_max_bytes = limit

    async def unreadable(_user_id):
        raise RuntimeError("authority unavailable")

    store._verified_pc_limits_for_owner = unreadable
    with pytest.raises(HistoryError, match="bounded storage envelope|was not stored"):
        _save(store, method, over)
    assert bucket.objects == {}


@pytest.mark.parametrize("method", STORE_METHODS)
def test_a_member_on_a_host_without_a_limit_has_no_ceiling(tmp_path, method: str) -> None:
    # The local host sets no limit by default, so a member's command original is not bounded either.
    store, _bucket = fixture(tmp_path)
    store.mesh_command_output_max_bytes = None
    _grade(store, PC_MEMBER_LIMITS)
    text = "가" * 1_000_000
    dispatch_id = _save(store, method, text)
    assert _read_back(store, dispatch_id) == text.encode("utf-8")
