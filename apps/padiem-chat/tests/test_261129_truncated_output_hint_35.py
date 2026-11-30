"""#35 — 잘린 PC 출력에는 이어 읽기 안내를 도구 결과(answer)에만 붙인다.

pc_shell·pc_shell_read는 출력이 크면 output_ref(handle)와 next_offset으로
이어 읽는다. 그런데 잘렸다는 사실이 필드로만 있어 레인이 한 페이지가 전부인
줄 안다. 이 시험은 잘렸을 때 answer에 한 줄 안내가 붙고, 다 읽었을 때는
문구가 그대로이며, 출력 칸(output)·필드 모양이 바뀌지 않음을 고정한다.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app import mcp_gateway_shell as shell

USER = "usr_" + "b" * 32
DEVICE = "dev_" + "d" * 24
TOKEN = "mcp_" + "e" * 32
JOB = "dsp_" + "1" * 32
RUN = "run_" + "2" * 32
HANDLE = "outh_" + "3" * 32
PLAIN = "PC 작업 출력을 읽었습니다."


class _History:
    def __init__(self, content, size):
        self.content = content
        self.size = size
        self.reads = []

    async def get_claw_run(self, user_id, run_id):
        return {"run_id": run_id}

    async def read_pc_output(self, *, user_id, subject_id, run_id, device_id, handle,
                             offset, length):
        self.reads.append({"handle": handle, "offset": offset, "length": length})
        count = len(self.content.encode("utf-8"))
        end = offset + count
        return {"content": self.content, "offset": offset, "bytes_returned": count,
                "next_offset": end, "committed_bytes": self.size, "eof": end == self.size}


def _install(monkeypatch, *, content, size, truncated):
    async def authorize(request, **kwargs):
        return {"run_id": RUN, "device_id": DEVICE}

    async def dispatch_row(request, **kwargs):
        return {"dispatch_id": JOB, "run_id": RUN, "state": "done",
                "termination": "exited", "exit_code": 1}

    async def output_ref(request, **kwargs):
        return {"handle": HANDLE, "size": size, "truncated": truncated}

    monkeypatch.setattr(shell, "_authorize_job", authorize)
    monkeypatch.setattr(shell, "_dispatch_row", dispatch_row)
    monkeypatch.setattr(shell, "_output_reference", output_ref)
    history = _History(content, size)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=history)))
    return request, history


def _snapshot(request, *, offset=0, length=64):
    return asyncio.run(shell._job_snapshot(
        request, identity={"user_id": USER, "device_id": DEVICE, "token_id": TOKEN},
        subject_id="sub_test", job_id=JOB, offset=offset, length=length))


def test_truncated_page_points_at_the_handle_and_next_offset(monkeypatch):
    request, history = _install(monkeypatch, content="0123456789", size=100, truncated=True)
    result = _snapshot(request)
    assert result["next_offset"] == 10
    assert result["output"] == "0123456789"
    assert result["answer"].startswith(PLAIN)
    hint = result["answer"][len(PLAIN):]
    assert "출력이 잘렸습니다" in hint
    assert HANDLE in hint
    assert "next_offset(10)" in hint
    assert "pc_shell_read" in hint
    assert history.reads == [{"handle": HANDLE, "offset": 0, "length": 64}]


def test_a_later_page_reports_its_own_next_offset(monkeypatch):
    request, _ = _install(monkeypatch, content="abcdefghij", size=100, truncated=True)
    result = _snapshot(request, offset=50)
    assert result["next_offset"] == 60
    assert "next_offset(60)" in result["answer"]


def test_full_page_keeps_the_plain_answer(monkeypatch):
    request, _ = _install(monkeypatch, content="0123456789", size=10, truncated=False)
    result = _snapshot(request)
    assert result["next_offset"] == 10
    assert result["answer"] == PLAIN
    assert "잘렸" not in result["answer"]


def test_stored_preview_cut_gets_the_hint_too(monkeypatch):
    """저장된 미리보기 자체가 잘린 경우(truncated true)도 잘린 출력이다."""
    request, _ = _install(monkeypatch, content="0123456789", size=10, truncated=True)
    result = _snapshot(request)
    assert result["answer"].startswith(PLAIN)
    assert "이어 읽으세요" in result["answer"]


def test_the_hint_leaves_output_and_the_result_shape_alone(monkeypatch):
    request, _ = _install(monkeypatch, content="0123456789", size=100, truncated=True)
    result = _snapshot(request)
    assert set(result) == {"status", "job_id", "answer", "termination", "exit_code",
                           "output", "offset", "bytes_returned", "next_offset", "committed_bytes",
                           "eof", "output_ref", "audit", "_job_receipt"}
    assert (result["offset"], result["bytes_returned"], result["committed_bytes"], result["eof"]) == (
        0, 10, 100, False)
    assert result["output"] == "0123456789"
    assert result["output_ref"] == {"handle": HANDLE, "size": 100, "truncated": True}
    assert result["audit"] == {"exit_code": 1, "output_bytes": 100, "output_truncated": True}


def test_hint_is_empty_when_nothing_is_cut():
    assert shell._truncated_output_hint(
        {"handle": HANDLE, "size": 5, "truncated": False}, 5) == ""
    assert shell._truncated_output_hint(
        {"handle": HANDLE, "size": 5, "truncated": False}, 4) != ""
