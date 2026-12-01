"""#9098 PR 2: a verified administrator is not cut by our wait, bound or schema ceiling.

Each value the grade table names keeps its member number for a member; a failed
or unreadable grade is the member row (the grade seam decides, not this file).
"""
from __future__ import annotations

import asyncio
import types
from datetime import datetime, timedelta, timezone

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from padiem_ai_core.tier_limits import ADMIN_LIMITS as ADMIN_MODEL_LIMITS
from padiem_ai_engine_client import ENGINE_HEALTH_PATH, ENGINE_MULTIMODAL_ATTACHMENTS_PATH, ENGINE_RESEARCH_PATH

from app import mcp_gateway_session as session
from app import mcp_gateway_shell as shell
from app.claw_pc_search_command import pc_search_command
from app.local_engine_transport import LocalEngineHttpTransport
from app.model_request_tier import current_model_limits
from app.pc_dispatch_wait import pc_wait_block

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
SESSION_ID = "a" * 32
JOB = "dsp_" + SESSION_ID
SEARCH_ROOTS = [{"label": "docs", "path": "D:/padiem-docs"}]


def _queued() -> dict:
    return {
        "state": "pending", "claimed": False,
        "expires_at": (NOW + timedelta(seconds=540)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }


def test_grade_table_names_the_member_ceilings_and_no_admin_ones() -> None:
    assert MEMBER_LIMITS.ask_user_wait_seconds == 21
    assert ADMIN_LIMITS.ask_user_wait_seconds is None
    assert not hasattr(MEMBER_LIMITS, "handler_seconds")


def test_admin_queued_job_is_never_turned_into_a_question() -> None:
    wait = pc_wait_block(
        _queued(), queue={"position": 9, "queue_size": 12, "eta_seconds": 90}, now=NOW,
        ask_user_after=ADMIN_LIMITS.ask_user_wait_seconds,
    )
    assert wait["eta_seconds"] == 90
    assert wait["ask_user"] is False


def test_member_queued_job_asks_only_past_its_ceiling() -> None:
    queue = {"position": 2, "queue_size": 3, "eta_seconds": 21}
    at_ceiling = pc_wait_block(_queued(), queue=queue, now=NOW, ask_user_after=MEMBER_LIMITS.ask_user_wait_seconds)
    past = pc_wait_block(
        _queued(), queue={**queue, "eta_seconds": 22}, now=NOW, ask_user_after=MEMBER_LIMITS.ask_user_wait_seconds,
    )
    assert at_ceiling["ask_user"] is False
    assert past["ask_user"] is True


def test_admin_pc_shell_read_wait_is_not_refused() -> None:
    args = {"job_id": JOB, "wait_ms": 20_000}
    assert shell.validate_shell_tool_arguments(
        "pc_shell_read", args, session_enabled=True, session_limits=ADMIN_LIMITS) is True
    assert shell.validate_shell_tool_arguments(
        "pc_shell_read", args, session_enabled=True, session_limits=MEMBER_LIMITS) is False


def test_member_pc_shell_read_wait_keeps_its_ten_second_boundary() -> None:
    at_limit = {"job_id": JOB, "wait_ms": 10_000}
    over = {"job_id": JOB, "wait_ms": 10_001}
    assert shell.validate_shell_tool_arguments(
        "pc_shell_read", at_limit, session_enabled=True, session_limits=MEMBER_LIMITS) is True
    assert shell.validate_shell_tool_arguments(
        "pc_shell_read", over, session_enabled=True, session_limits=MEMBER_LIMITS) is False


def test_input_wait_is_not_cut_for_an_admin_and_is_for_a_member() -> None:
    assert session._input_wait_under(ADMIN_LIMITS, 20_000) == 20_000
    assert session._input_wait_under(MEMBER_LIMITS, 20_000) == 10_000
    assert session._input_wait_under(MEMBER_LIMITS, 5_000) == 5_000


def test_session_schema_wait_ceiling_follows_the_grade() -> None:
    assert "maximum" not in session.session_read_properties(ADMIN_LIMITS)["wait_ms"]
    assert "maximum" not in session.session_start_properties(ADMIN_LIMITS)["wait_ms"]
    assert session.session_read_properties(MEMBER_LIMITS)["wait_ms"]["maximum"] == 10_000
    assert session.session_start_properties(MEMBER_LIMITS)["wait_ms"]["maximum"] == 10_000


def test_an_unanswered_session_reply_still_names_its_job(monkeypatch) -> None:
    clock = iter([0.0, 1_000.0, 1_000.0])  # the reply window ends at once
    monkeypatch.setattr(session, "_NOW", lambda: next(clock))

    async def still_running(_request, *, uid, dispatch_id):
        return {"state": "running"}

    monkeypatch.setattr(shell, "_dispatch_row", still_running)
    result = asyncio.run(session._wait_session_reply(
        object(), identity={"user_id": "owner"}, run_id="chat_pcq_" + "b" * 32,
        dispatch_id=JOB, conversation_id="chat_" + "c" * 32, op="read", session_id=SESSION_ID,
    ))
    assert result["status"] == "failed"
    assert result["code"] == "pc_session_reply_unavailable"
    assert result["job_id"] == JOB


def test_admin_research_and_attachments_are_not_cut_by_the_engine_timeout() -> None:
    transport = types.SimpleNamespace(_timeout=30.0, _stream_timeout=600.0)
    token = current_model_limits.set(ADMIN_MODEL_LIMITS)
    try:
        assert LocalEngineHttpTransport._request_timeout(transport, ENGINE_RESEARCH_PATH, None) is None
        assert LocalEngineHttpTransport._request_timeout(transport, ENGINE_MULTIMODAL_ATTACHMENTS_PATH, None) is None
        # A health answer is one reply: the member window stays for everyone.
        assert LocalEngineHttpTransport._request_timeout(transport, ENGINE_HEALTH_PATH, None) == 30.0
    finally:
        current_model_limits.reset(token)
    assert LocalEngineHttpTransport._request_timeout(transport, ENGINE_RESEARCH_PATH, None) == 30.0


def test_content_search_file_ceiling_follows_the_grade() -> None:
    member = pc_search_command(roots=SEARCH_ROOTS, query="견적", mode="content", parser_ready=True)
    admin = pc_search_command(
        roots=SEARCH_ROOTS, query="견적", mode="content", parser_ready=True,
        content_file_bytes=ADMIN_LIMITS.search_max_content_file_bytes,
    )
    # The parser's own source guard carries the number; the pager's null-checked
    # validation is not the admin's ceiling (a None value skips it).
    guard = "-gt [int64]" + str(MEMBER_LIMITS.search_max_content_file_bytes)
    assert guard in member
    assert guard not in admin
