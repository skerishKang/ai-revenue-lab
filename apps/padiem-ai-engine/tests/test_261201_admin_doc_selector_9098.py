"""#9098: Engine keeps verified administrator large selectors but bounded replies."""
from __future__ import annotations
import json

import pytest

from padiem_ai_core.pc_chunk_result import pc_chunk_projection, valid_chunk_selectors
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from padiem_ai_core.tool_runtime import ToolHandlerError
from app import claw_pc_query_step_driver as driver
from app import pc_file_chunk
from tests.test_6460_pc_chunk_read import _install_wire, _chunk_handler, SUBJECT, RUN_ID, PRODUCT, DEVICE


@pytest.fixture(autouse=True)
def _owner():
    owner = driver._PC_QUERY_OWNER.set((SUBJECT, RUN_ID, PRODUCT, DEVICE))
    try:
        yield
    finally:
        driver._PC_QUERY_OWNER.reset(owner)


def _pdf_page(first=1, limit=23):
    selected = list(range(first, min(first + 10, limit + 1)))
    has_more = selected[-1] != limit
    entries = [{"page": n, "text": f"PAGE_{n}"} for n in selected]
    return json.dumps({
        "ok": True, "unit": "pages", "size_bytes": 3400,
        "page": first, "page_count": len(entries), "total_pages": limit,
        "pages": entries,
        "text": "\n\n".join(f"[page {n}]\nPAGE_{n}" for n in selected),
        "eof": not has_more, "partial": False,
        "truncated": has_more, "has_more": has_more,
        "truncation_reason": "page_count_limit" if has_more else None,
        "next_cursor": selected[-1] + 1 if has_more else None,
        "source_complete": True,
    })


def test_grade_selector_validation_defaults_to_member():
    for selectors in ({"page": 1, "page_count": 11},
                      {"sheet": "Data", "range": "A1:D1001"}):
        assert not valid_chunk_selectors(selectors)
        assert not valid_chunk_selectors(selectors, limits=MEMBER_LIMITS)
        assert valid_chunk_selectors(selectors, limits=ADMIN_LIMITS)


def test_admin_pdf_response_is_still_physically_ten_pages():
    first = pc_chunk_projection(_pdf_page(), page=1, page_count=23, limits=ADMIN_LIMITS)
    assert first["page_count"] == 10 and first["next_cursor"] == 11
    assert first["has_more"] is True
    with pytest.raises(ToolHandlerError):
        pc_chunk_projection(_pdf_page(), page=1, page_count=23, limits=MEMBER_LIMITS)


@pytest.mark.asyncio
async def test_engine_admits_large_verified_admin_and_projects_signed_result(monkeypatch):
    outgoing = []
    _install_wire(monkeypatch, [_pdf_page()], captured=outgoing)
    original_call = pc_file_chunk._signed_files_call

    async def verified_call(**kwargs):
        reply = await original_call(**kwargs)
        if kwargs.get("mode") == "result":
            reply["dispatch"]["read_unbounded"] = True
        return reply

    monkeypatch.setattr(pc_file_chunk, "_signed_files_call", verified_call)
    token = driver.PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True})
    try:
        result = await _chunk_handler()(
            {"path": "selection.pdf", "page": 1, "page_count": 23})
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(token)
    assert outgoing[0]["page_count"] == 23
    assert outgoing[0]["op"] == "read_chunk"
    assert result["next_cursor"] == 11 and result["has_more"] is True
    assert json.loads(result["output"])["page_count"] == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [None, {}, {"unbounded_wait": False},
                                   {"unbounded_wait": "true"}])
async def test_engine_does_not_admit_member_or_forged_admin(scope):
    token = driver.PC_QUERY_RUN_SCOPE.set(scope)
    try:
        with pytest.raises(ToolHandlerError) as caught:
            await _chunk_handler()(
                {"path": "selection.pdf", "page": 1, "page_count": 23})
        assert caught.value.code == "pc_chunk_arguments_invalid"
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(token)


@pytest.mark.asyncio
async def test_engine_requires_independently_signed_admin_result(monkeypatch):
    _install_wire(monkeypatch, [_pdf_page()])
    token = driver.PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True})
    try:
        with pytest.raises(ToolHandlerError) as caught:
            await _chunk_handler()(
                {"path": "selection.pdf", "page": 1, "page_count": 23})
        assert caught.value.code == "pc_chunk_output_invalid"
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(token)
