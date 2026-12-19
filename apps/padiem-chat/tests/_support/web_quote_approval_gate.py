"""공용 시험 준비 — 웹 견적 두 단계 승인(요청 → 결정) 합성 Engine 픽스처 (#10034).

test_3933_web_quote_two_phase_approval 이 시험 안에 들고 있는 합성 Engine·준비를
기록 줄 시험이 같이 쓰도록 여기에 둔다(시험끼리 import가 없게, #8061).
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _support.web_quote_write_gate import VALUES, api, prepared
from _support.web_xlsx_selection_routes import RealSQLiteD1
from app.claw_web_xlsx_quote_write_owner_decision import D1WebQuoteWriteOwnerDecisionStore
from app.claw_web_xlsx_quote_write_pause_store import D1WebQuoteWritePauseStore

PAUSE = "pause:" + "b" * 32
CONTINUATION = "cont_" + "c" * 32
FAILURE = "synthetic-private-failure-marker"


class PrivateCoreWrite:
    """합성 Engine. mode="start_unknown" 이면 일시 정지 요청이 예외로 끝난다."""

    def __init__(self, db, mode="approved"):
        self.db, self.mode = db, mode
        self.started, self.resumed, self.row = [], [], None

    async def start_pause(self, row):
        self.started.append(dict(row))
        self.row = dict(row)
        if self.mode == "start_unknown":
            raise RuntimeError(FAILURE)
        return {
            "status": "paused", "pause_id": PAUSE, "continuation_ref": CONTINUATION,
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        }

    async def resume_owner_decision(self, *, continuation_ref, submission):
        self.resumed.append((continuation_ref, dict(submission)))
        proof = {
            "ok": True, "core_tool_completed": True,
            "operation": "xlsx.quote.revise_workcopy",
            "owner_id": self.row["owner_id"],
            "workspace_id": self.row["workspace_id"], "run_id": self.row["run_id"],
            "source_document_id": self.row["source_document_id"],
            "source_sha256": self.row["source_sha256"],
            "workcopy_document_id": self.row["workcopy_document_id"],
            "workcopy_sha256": self.row["source_sha256"],
            "edit_sha256": self.row["edit_sha256"], "pdf_exported": False,
        }
        return {"ok": True, "status": "confirmed", "proof": proof}


async def setup(monkeypatch, mode="approved"):
    app, settings, meta, r2, db, history, sel, src, before, preview = await prepared(
        monkeypatch, enabled=False)
    directory = Path(__file__).resolve().parents[2] / "migrations"
    for name in ("033_claw_web_xlsx_quote_write_decisions.sql",
                 "034_claw_web_xlsx_quote_write_pauses.sql"):
        db.executescript((directory / name).read_text(encoding="utf-8"))
    app.state.web_xlsx_quote_write_pause_store = D1WebQuoteWritePauseStore(RealSQLiteD1(db))
    app.state.web_xlsx_quote_write_owner_decision_store = D1WebQuoteWriteOwnerDecisionStore(
        RealSQLiteD1(db))
    client = PrivateCoreWrite(db, mode)
    app.state.web_xlsx_quote_write_client = client
    app.state.web_xlsx_quote_write_enabled = True
    payload = {**VALUES, "edit_sha256": preview["edit_sha256"]}
    return app, settings, r2, db, sel, before, payload, client
