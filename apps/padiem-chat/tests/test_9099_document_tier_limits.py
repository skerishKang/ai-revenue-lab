"""#9099 document and spreadsheet caps: only a verified admin is unbounded."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.datastructures import QueryParams

from padiem_ai_core import pc_tool_limits, tier_limits
from app import document_convert_routes as docs
from app.saved_outputs import MAX_OUTPUT_LIST, MAX_OUTPUT_TITLE_CHARS


def test_document_limit_table_provenance():
    member = tier_limits.for_pc_limits(pc_tool_limits.MEMBER_LIMITS)
    unknown = tier_limits.for_pc_limits(object())
    admin = tier_limits.for_pc_limits(pc_tool_limits.ADMIN_LIMITS)
    for row in (member, unknown):
        assert (row.document_jobs_page, row.excel_review_sheets, row.excel_goal_chars, row.saved_output_list) == (50, 12, 500, 100)
    assert (admin.document_jobs_page, admin.excel_review_sheets, admin.excel_goal_chars, admin.saved_output_list) == (None, None, None, None)
    # These are cursor-pagination and DB schema constraints, not storage quotas.
    assert (MAX_OUTPUT_LIST, MAX_OUTPUT_TITLE_CHARS) == (100, 100)


@pytest.mark.parametrize("is_admin,requested,expected_status,expected_limit", [
    (False, None, 200, 50),
    (False, "51", 400, None),
    (True, None, 200, 50),
    (True, "51", 200, 51),
    (True, "250", 200, 250),
    (False, "0", 400, None),
])
def test_document_job_page_authority(monkeypatch, is_admin, requested, expected_status, expected_limit):
    received = []
    class Ledger:
        async def list_jobs(self, uid, *, limit):
            received.append((uid, limit))
            return []

    async def identity(request):
        return "owner", Ledger(), None, None

    async def verified(request, uid):
        return pc_tool_limits.ADMIN_LIMITS if is_admin else pc_tool_limits.MEMBER_LIMITS

    monkeypatch.setattr(docs, "_identity", identity)
    monkeypatch.setattr(docs, "verified_pc_tool_limits", verified)
    request = SimpleNamespace(
        method="GET",
        query_params=QueryParams("" if requested is None else "limit=" + requested),
        app=SimpleNamespace(state=SimpleNamespace(pdfmd_com2_ready=False)),
    )
    response = asyncio.run(docs.convert_jobs_collection(request))
    assert response.status_code == expected_status
    if expected_status == 200:
        assert received == [("owner", expected_limit)]
        assert json.loads(response.body)["limit"] == expected_limit
    else:
        assert received == []

@pytest.mark.parametrize("authority,expected_sheets,expected_goal", [
    ("member", 12, 500),
    ("admin", 13, 501),
    ("unknown", 12, 500),
])
def test_excel_review_grade_without_truncating_admin(monkeypatch, authority, expected_sheets, expected_goal):
    import io
    from contextlib import asynccontextmanager
    from urllib.parse import quote
    from app import util_excel_routes as excel
    from padiem_ai_core.document_normalization import DocumentNormalizationError

    async def verify(request, uid):
        if authority == "unknown":
            raise RuntimeError("authority not ready")
        return (pc_tool_limits.ADMIN_LIMITS if authority == "admin"
                else pc_tool_limits.MEMBER_LIMITS)

    @asynccontextmanager
    async def uploaded(request, *, max_bytes):
        yield io.BytesIO(b"fake XLSX content")

    def read_sheet(*, sheet_index, **kwargs):
        if sheet_index >= 13:
            raise DocumentNormalizationError("xlsx_sheet_missing", "out of range")
        return SimpleNamespace(
            sheet_title=f"S{sheet_index}", total_rows_seen=1,
            headers=("A",), truncated=False, rows=(("x",),),
        )

    monkeypatch.setattr(excel, "auth_ready", lambda request: True)
    monkeypatch.setattr(excel, "current_user_id", lambda request: "owner")
    monkeypatch.setattr(excel, "verified_pc_tool_limits", verify)
    monkeypatch.setattr(excel, "open_bounded_spooled_request", uploaded)
    monkeypatch.setattr(excel, "read_xlsx_table", read_sheet)
    request = SimpleNamespace(
        query_params=QueryParams("goal=" + "g" * 501),
        headers={
            "content-type": "application/octet-stream",
            "x-padiem-media-type": excel.XLSX_MEDIA_TYPE,
            "x-padiem-filename": quote("test.xlsx"),
        },
        app=SimpleNamespace(state=SimpleNamespace(settings=None, usage_gate=None)),
    )
    response = asyncio.run(excel.util_excel_review(request))
    assert response.status_code == 200
    result = json.loads(response.body)["review"]
    assert len(result["sheets"]) == expected_sheets
    assert len(result["summary"]["review_note"]) == expected_goal
    assert result["sheet_list_truncated"] is (authority != "admin")


@pytest.mark.parametrize("is_admin,requested,expected_limit", [
    (False, 150, 100),
    (True, 150, 150),
    (True, 1001, 1001),
])
def test_saved_outputs_route_page_authority(monkeypatch, is_admin, requested, expected_limit):
    from app import saved_output_routes as outputs

    calls = []
    class OutputStore:
        async def list_outputs_page(self, uid, *, limit, cursor, max_limit=100):
            calls.append((uid, limit, max_limit))
            return [], None

    async def verified(request, uid):
        return pc_tool_limits.ADMIN_LIMITS if is_admin else pc_tool_limits.MEMBER_LIMITS

    monkeypatch.setattr(outputs, "auth_ready", lambda request: True)
    monkeypatch.setattr(outputs, "current_user_id", lambda request: "owner")
    monkeypatch.setattr(outputs, "_stores", lambda request: (object(), OutputStore()))
    monkeypatch.setattr(outputs, "verified_pc_tool_limits", verified)
    request = SimpleNamespace(method="GET", query_params=QueryParams(f"limit={requested}"))
    response = asyncio.run(outputs.outputs_collection(request))
    assert response.status_code == 200
    assert calls == [("owner", expected_limit, None if is_admin else 100)]


def test_saved_output_store_no_admin_cap_when_caller_is_verified():
    import sqlite3
    from app.saved_outputs import D1SavedOutputStore

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE saved_outputs (id TEXT, user_id TEXT, title TEXT, content_text TEXT,"
        " conversation_id TEXT, project_id TEXT, created_at TEXT, updated_at TEXT)"
    )
    conn.executemany(
        "INSERT INTO saved_outputs VALUES (?, 'owner', 'title', 'text', NULL, NULL, ?, ?)",
        [(f"out_{i:032x}", f"2026-11-30T00:00:{i%60:02d}", f"2026-11-30T00:{i//60:02d}:{i%60:02d}")
         for i in range(151)],
    )

    class Statement:
        def __init__(self, query, values=()):
            self.query = query
            self.values = values

        def bind(self, *values):
            return Statement(self.query, values)

        async def run(self):
            rows = conn.execute(self.query, self.values).fetchall()
            return {"results": [dict(row) for row in rows]}

    class DB:
        def prepare(self, query):
            return Statement(query)

    store = D1SavedOutputStore(DB())
    member, member_cursor = asyncio.run(store.list_outputs_page("owner", limit=151))
    admin, admin_cursor = asyncio.run(store.list_outputs_page("owner", limit=151, max_limit=None))
    assert len(member) == 100 and member_cursor
    assert len(admin) == 151 and admin_cursor is None
