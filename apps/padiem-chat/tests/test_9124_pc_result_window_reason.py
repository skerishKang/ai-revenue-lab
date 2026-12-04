"""#9124: owner result read distinguishes absent dispatch from failed PC."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import claw_routes


RUN_ID = "chat_pcq_" + "a" * 32


class _History:
    def __init__(self, summary: str) -> None:
        self.summary = summary

    async def get_claw_run(self, user_id, run_id):
        assert user_id == "owner_1" and run_id == RUN_ID
        return {
            "run_id": RUN_ID, "conversation_id": "chat_" + "c" * 32,
            "status": "failed", "action": "pc_drive_query",
            "result_summary": self.summary,
        }

    async def get_pc_run_scope_notice(self, *, user_id, run_id):
        return None


@pytest.mark.parametrize("summary,expected", [
    ("pc_result_window_expired", "pc_result_window_expired"),
    ("pc_read_failed", None),
])
async def test_owner_run_reports_expiry_reason_without_disclosing_work(
    monkeypatch, summary, expected,
):
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: "owner_1")
    history = _History(summary)
    request = SimpleNamespace(
        path_params={"run_id": RUN_ID},
        app=SimpleNamespace(state=SimpleNamespace(history_store=history)),
    )
    response = await claw_routes.claw_pending_result(request)
    assert response.status_code == 200
    payload = json.loads(response.body)["result"]
    assert payload["status"] == "failed"
    assert payload.get("reason") == expected
    assert "answer" not in payload


async def test_canonical_verdict_preserves_existing_real_failures():
    from pathlib import Path
    source = Path(__file__).resolve().parents[1] / "app" / "claw_routes.py"
    text = source.read_text(encoding="utf-8")
    assert 'row.get("result_summary") == "pc_read_failed"' in text
