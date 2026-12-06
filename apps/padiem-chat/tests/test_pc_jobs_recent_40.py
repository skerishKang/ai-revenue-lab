"""#40 — pc_jobs_recent lists this token's own recent PC command jobs on the selected PC.

The list is how a caller finds a job id the app never returned (the reply was cut
off). It must show only jobs this token started, never output or command text, and
must refuse anything it cannot verify.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from padiem_ai_core.pc_gateway import PC_JOBS_RECENT_PAGE_SIZE

from app.mcp_gateway_shell import (
    PC_JOBS_RECENT_DEFAULT_LIMIT,
    PC_JOBS_RECENT_MAX_LIMIT,
    PC_JOBS_RECENT_TOOL_NAME,
    PC_SHELL_TOOL_NAMES,
    execute_pc_jobs_recent,
    normalize_pc_jobs_recent_arguments,
    validate_pc_jobs_recent_arguments,
    validate_shell_tool_arguments,
)
from app.pc_jobs_cursor import recent_jobs_cursor_key

TEST_SECRET = "fixture-session-secret-for-recent-cursor"
TEST_KEY = recent_jobs_cursor_key(TEST_SECRET)

USER = "usr_" + "b" * 32
DEVICE = "dev_" + "d" * 24
IDENTITY = {"user_id": USER, "device_id": DEVICE, "token_id": "mcp_" + "1" * 32}


def _job(n: int) -> str:
    return f"dsp_{n:032x}"


def _row(n: int, **overrides) -> dict:
    row = {
        "dispatch_id": _job(n), "device_id": DEVICE, "state": "done", "termination": None,
        "exit_code": 0, "has_output": True, "result_bytes": 12, "claimed": False,
        "expired": False, "created_at": f"2026-11-0{n}T00:00:00.000Z",
        "expires_at": "2026-11-09T00:00:00.000Z",
    }
    row.update(overrides)
    return row


class _Reader:
    def __init__(self, rows=None, error=None):
        self.rows = rows if rows is not None else []
        self.error = error
        self.calls = []

    async def list_recent_pc_command_dispatches(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return list(self.rows)


class _Owns:
    def __init__(self, owned, error=None):
        self.owned = set(owned)
        self.error = error
        self.seen = []

    async def owns_job_receipt(self, *, identity, job_id):
        self.seen.append((dict(identity), job_id))
        if self.error:
            raise self.error
        return job_id in self.owned


def _request(history_store=None, mcp_store=None):
    state = SimpleNamespace(
        history_store=history_store, mcp_gateway_store=mcp_store,
        settings=SimpleNamespace(session_secret=TEST_SECRET),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _run(reader, owns, arguments=None):
    request = _request(reader, owns)
    return asyncio.run(execute_pc_jobs_recent(
        request, identity=IDENTITY, arguments=arguments or {"limit": PC_JOBS_RECENT_DEFAULT_LIMIT}))


# ------------------------------------------------------------------ arguments


def test_tool_is_a_shell_tool_with_closed_arguments():
    assert PC_JOBS_RECENT_TOOL_NAME in PC_SHELL_TOOL_NAMES
    assert PC_JOBS_RECENT_DEFAULT_LIMIT == 10 and PC_JOBS_RECENT_MAX_LIMIT == 20
    assert PC_JOBS_RECENT_PAGE_SIZE == 200
    assert normalize_pc_jobs_recent_arguments({}) == {"limit": 10}
    assert normalize_pc_jobs_recent_arguments({"device": DEVICE, "limit": 3}) == {"limit": 3}
    assert validate_shell_tool_arguments(PC_JOBS_RECENT_TOOL_NAME, {"limit": 20})
    # 관리자 상한 없음(#34): 회원 상한을 넘는 수를 인자 검사에서 거절하지 않는다.
    assert validate_shell_tool_arguments(PC_JOBS_RECENT_TOOL_NAME, {"limit": 100})


@pytest.mark.parametrize("arguments", [
    {"job_id": _job(1)},
    {"limit": 0},
    {"limit": -3},
    {"limit": True},
    {"limit": "5"},
    {"limit": 2.0},
    {"device": 5},
    {"cwd": "C:/"},
    {"cursor": "broken"},
    {"cursor": "A" * 54},
    {"cursor": "A" * 2000},
    {"cursor": None},
    ["limit"],
])
def test_closed_arguments_refuse_everything_else(arguments):
    assert not validate_pc_jobs_recent_arguments(arguments)
    assert not validate_shell_tool_arguments(PC_JOBS_RECENT_TOOL_NAME, arguments)
    with pytest.raises(ValueError):
        normalize_pc_jobs_recent_arguments(arguments)


# ------------------------------------------------------------------ listing


def test_lists_only_jobs_this_token_started_newest_first():
    reader = _Reader([_row(3), _row(2), _row(1)])
    owns = _Owns({_job(3), _job(1)})
    result = _run(reader, owns)
    assert result["status"] == "completed"
    assert [job["job_id"] for job in result["jobs"]] == [_job(3), _job(1)]
    assert reader.calls == [{"user_id": USER, "device_id": DEVICE, "limit": 20}]
    assert all(identity["device_id"] == DEVICE for identity, _ in owns.seen)


def test_rows_carry_status_and_size_but_never_output_or_command_text():
    row = _row(1, has_output=True, result_bytes=7, exit_code=3)
    result = _run(_Reader([row]), _Owns({_job(1)}))
    (job,) = result["jobs"]
    assert set(job) == {"job_id", "status", "exit_code", "has_output", "result_bytes",
                        "created_at", "expires_at"}
    assert job["has_output"] is True and job["result_bytes"] == 7 and job["exit_code"] == 3


@pytest.mark.parametrize("row, status", [
    (_row(1, state="pending", claimed=False), "queued"),
    (_row(1, state="pending", claimed=True), "running"),
    (_row(1, state="received"), "running"),
    (_row(1, state="done"), "completed"),
    (_row(1, state="failed", exit_code=None), "failed"),
    (_row(1, state="failed", termination="cancelled"), "cancelled"),
    (_row(1, state="pending", claimed=False, expired=True), "expired"),
    (_row(1, state="pending", claimed=True, expired=True), "running"),
])
def test_status_names_match_the_job_snapshot(row, status):
    (job,) = _run(_Reader([row]), _Owns({_job(1)}))["jobs"]
    assert job["status"] == status


def test_output_less_job_is_listed_without_output_size():
    row = _row(1, state="failed", has_output=False, result_bytes=None, exit_code=None)
    (job,) = _run(_Reader([row]), _Owns({_job(1)}))["jobs"]
    assert job["has_output"] is False and job["result_bytes"] is None


def test_limit_caps_the_list_and_bounds_the_scan():
    rows = [_row(n) for n in range(1, 31)]
    owns = _Owns({_job(n) for n in range(1, 31)})
    reader = _Reader(rows)
    result = _run(reader, owns, {"limit": 3})
    assert len(result["jobs"]) == 3
    assert reader.calls[0]["limit"] == 6
    assert len(owns.seen) == 3


def test_scan_never_exceeds_the_queue_cap():
    reader = _Reader([])
    _run(reader, _Owns([]), {"limit": 20})
    assert reader.calls[0]["limit"] == 40


def test_member_limit_above_twenty_is_reduced_not_refused():
    """회원은 20에서 줄고, 거절되지 않는다(관리자만 상한 없음)."""
    reader = _Reader([_row(n) for n in range(1, 31)])
    result = _run(reader, _Owns({_job(n) for n in range(1, 31)}), {"limit": 100})
    assert reader.calls[0]["limit"] == 40
    assert len(result["jobs"]) == 20


def test_admin_keeps_the_requested_count_up_to_the_queue_bound(monkeypatch):
    """관리자는 회원 상한 없이 요청 수를 그대로 받는다(#34)."""
    seen = []

    async def is_admin(*, user_id):
        seen.append(user_id)
        return True

    monkeypatch.setattr("app.platform_admin_authority.platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=is_admin))
    rows = [_row(n) for n in range(1, 151)]
    owns = _Owns({row["dispatch_id"] for row in rows})
    reader = _Reader(rows)
    result = _run(reader, owns, {"limit": 100})
    assert seen == [USER]
    assert reader.calls[0]["limit"] == 200
    assert len(result["jobs"]) == 100
    # 기술 상한(200)은 관리자에게도 그대로 남는다 — 한 번의 읽기 크기 보호.
    reader = _Reader(rows)
    assert len(_run(reader, owns, {"limit": 500})["jobs"]) == 150
    assert reader.calls[0]["limit"] == PC_JOBS_RECENT_PAGE_SIZE


def test_admin_lookup_failure_falls_back_to_the_member_cap(monkeypatch):
    """상한 확인 실패는 회원으로 본다(fail-closed)."""
    def broken(request):
        raise RuntimeError("authority unavailable")

    monkeypatch.setattr("app.platform_admin_authority.platform_authority_for", broken)
    reader = _Reader([_row(n) for n in range(1, 31)])
    result = _run(reader, _Owns({_job(n) for n in range(1, 31)}), {"limit": 100})
    assert reader.calls[0]["limit"] == 40
    assert len(result["jobs"]) == 20


def test_empty_list_says_so():
    result = _run(_Reader([]), _Owns([]))
    assert result == {"status": "completed", "jobs": [],
                      "answer": "이 기기에서 이 토큰이 시작한 최근 PC 작업이 없습니다."}


def test_rows_from_other_tokens_are_hidden_even_when_the_queue_returns_them():
    result = _run(_Reader([_row(1), _row(2)]), _Owns({_job(2)}))
    assert [job["job_id"] for job in result["jobs"]] == [_job(2)]


def test_malformed_queue_rows_are_skipped():
    rows = [{"dispatch_id": "not-a-job"}, "junk", _row(1)]
    result = _run(_Reader(rows), _Owns({_job(1)}))
    assert [job["job_id"] for job in result["jobs"]] == [_job(1)]


# ------------------------------------------------------------------ refusals


def test_unavailable_without_queue_reader_or_receipt_check():
    for reader, owns in [(None, _Owns([])), (_Reader([]), None)]:
        result = asyncio.run(execute_pc_jobs_recent(
            _request(reader, owns), identity=IDENTITY, arguments={"limit": 5}))
        assert result["status"] == "unavailable"
        assert result["code"] == "pc_jobs_unavailable"


def test_queue_failure_is_unavailable_not_an_empty_list():
    result = _run(_Reader(error=RuntimeError("queue down")), _Owns([]))
    assert result["status"] == "unavailable" and "jobs" not in result


def test_receipt_lookup_failure_is_unavailable_not_a_partial_list():
    result = _run(_Reader([_row(1)]), _Owns({_job(1)}, error=RuntimeError("db")))
    assert result["status"] == "unavailable" and "jobs" not in result


def test_non_list_queue_answer_is_unavailable():
    class _Odd(_Reader):
        async def list_recent_pc_command_dispatches(self, **kwargs):
            return {"unexpected": True}

    assert _run(_Odd(), _Owns([]))["status"] == "unavailable"


def test_admin_cursor_resumes_after_last_visited_queue_row(monkeypatch):
    async def admin(*, user_id):
        return True

    monkeypatch.setattr("app.platform_admin_authority.platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=admin))

    class Paged(_Reader):
        async def page_recent_pc_command_dispatches(self, *, user_id, device_id, before, limit):
            assert (user_id, device_id) == (USER, DEVICE)
            matching = [row for row in self.rows if before is None or row["admission_id"] < before]
            return {"rows": matching[:limit], "has_more": len(matching) > limit}

    reader = Paged([_row(n, admission_id=n) for n in range(9, 0, -1)])
    owns = _Owns({_job(9), _job(6), _job(4), _job(3), _job(1)})
    first = _run(reader, owns, {"limit": 2})
    assert [job["job_id"] for job in first["jobs"]] == [_job(9), _job(6)]
    assert first["eof"] is False
    args = normalize_pc_jobs_recent_arguments({"limit": 2, "cursor": first["next_cursor"]})
    assert args["cursor"] == first["next_cursor"]
    second = _run(reader, owns, args)
    assert [job["job_id"] for job in second["jobs"]] == [_job(4), _job(3)]
    assert second["eof"] is False and first["next_cursor"] != second["next_cursor"]
    assert "total" not in first and "total" not in second
    last = _run(reader, owns, {"limit": 2, "cursor": second["next_cursor"]})
    assert [job["job_id"] for job in last["jobs"]] == [_job(1)]
    assert last["eof"] is True and last["next_cursor"] is None
    assert last["total"] == 5

    sparse = _Owns({_job(1)})
    page = _run(reader, sparse, {"limit": 2})
    assert page["jobs"] == [] and page["eof"] is False
    page = _run(reader, sparse, {"limit": 2, "cursor": page["next_cursor"]})
    assert page["jobs"] == [] and page["eof"] is False
    page = _run(reader, sparse, {"limit": 2, "cursor": page["next_cursor"]})
    assert [row["job_id"] for row in page["jobs"]] == [_job(1)]
    assert page["eof"] and page["next_cursor"] is None
    assert page["total"] == 1


@pytest.mark.parametrize("field", ["user_id", "device_id", "token_id"])
def test_another_scope_cannot_reuse_the_recent_cursor(monkeypatch, field):
    from app.pc_jobs_cursor import encode_recent_jobs_cursor

    async def admin(*, user_id):
        return True

    monkeypatch.setattr("app.platform_admin_authority.platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=admin))

    class Paged(_Reader):
        async def page_recent_pc_command_dispatches(self, **kwargs):
            pytest.fail("a foreign cursor must never reach the queue")

    request = _request(Paged(), _Owns([]))
    denied = asyncio.run(execute_pc_jobs_recent(
        request, identity={**IDENTITY, field: "different"},
        arguments={"cursor": encode_recent_jobs_cursor(3, 0, IDENTITY, TEST_KEY)},
    ))
    assert denied["status"] == "denied" and denied["code"] == "pc_jobs_cursor_invalid"


def test_uncertain_grade_cannot_use_admin_cursor():
    from app.pc_jobs_cursor import encode_recent_jobs_cursor

    reader = _Reader([])
    denied = _run(reader, _Owns([]),
                  {"cursor": encode_recent_jobs_cursor(3, 0, IDENTITY, TEST_KEY)})
    assert denied["status"] == "denied" and denied["code"] == "pc_jobs_cursor_admin_required"
    assert not reader.calls


def test_member_first_page_keeps_the_original_shape():
    result = _run(_Reader([_row(1)]), _Owns({_job(1)}))
    assert set(result) == {"status", "jobs", "answer"}


def _admin(monkeypatch):
    async def is_admin(*, user_id):
        return True

    monkeypatch.setattr("app.platform_admin_authority.platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=is_admin))


def test_tampered_cursor_is_refused_before_the_queue(monkeypatch):
    from app.pc_jobs_cursor import encode_recent_jobs_cursor, valid_recent_jobs_cursor_shape

    _admin(monkeypatch)
    cursor = encode_recent_jobs_cursor(3, 0, IDENTITY, TEST_KEY)
    at = -10
    replacement = "B" if cursor[at] != "B" else "C"
    tampered = cursor[:at] + replacement + cursor[at + 1:]
    assert valid_recent_jobs_cursor_shape(tampered)
    assert normalize_pc_jobs_recent_arguments({"cursor": tampered}) == {
        "limit": PC_JOBS_RECENT_DEFAULT_LIMIT, "cursor": tampered}

    class Paged(_Reader):
        async def page_recent_pc_command_dispatches(self, **kwargs):
            pytest.fail("a tampered cursor must never reach the queue")

    denied = asyncio.run(execute_pc_jobs_recent(
        _request(Paged(), _Owns([])), identity=IDENTITY,
        arguments={"cursor": tampered},
    ))
    assert denied["status"] == "denied" and denied["code"] == "pc_jobs_cursor_invalid"


def test_disabling_scope_binding_would_accept_a_foreign_cursor(monkeypatch):
    """변형: 범위 검사를 상수로 바꾸면 다른 계정 커서가 통과한다."""
    import app.pc_jobs_cursor as cursor_module

    _admin(monkeypatch)
    cursor = cursor_module.encode_recent_jobs_cursor(3, 0, IDENTITY, TEST_KEY)
    original_scope = cursor_module._scope
    monkeypatch.setattr(cursor_module, "_scope", lambda identity: original_scope(IDENTITY))

    class Paged(_Reader):
        def __init__(self):
            super().__init__([])
            self.reached = 0

        async def page_recent_pc_command_dispatches(self, **kwargs):
            self.reached += 1
            return {"rows": [], "has_more": False}

    reader = Paged()
    result = asyncio.run(execute_pc_jobs_recent(
        _request(reader, _Owns([])), identity={**IDENTITY, "user_id": "usr_" + "e" * 32},
        arguments={"cursor": cursor},
    ))
    # The disabled check lets the foreign cursor through to the queue.
    assert reader.reached == 1
    assert result["status"] == "completed"


def test_an_unstable_reader_is_caught_by_the_admission_boundary(monkeypatch):
    """변형: 큐가 before를 무시하면 같은 행이 반복되므로 경계 검사가 거절한다."""
    _admin(monkeypatch)
    row = _row(1, admission_id=5)

    class Unstable(_Reader):
        async def page_recent_pc_command_dispatches(self, **kwargs):
            return {"rows": [row], "has_more": True}

    reader = Unstable()
    first = _run(reader, _Owns({_job(1)}), {"limit": 1})
    assert first["status"] == "completed" and first["next_cursor"]
    second = asyncio.run(execute_pc_jobs_recent(
        _request(reader, _Owns({_job(1)})), identity=IDENTITY,
        arguments={"limit": 1, "cursor": first["next_cursor"]},
    ))
    assert second["status"] == "unavailable"
