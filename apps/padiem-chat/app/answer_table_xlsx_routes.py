"""Owner-scoped download of a table from a stored assistant answer."""
from __future__ import annotations

import re
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import Response

from .auth_routes import auth_ready, current_user_id
from .conversation_routes import _conversation_not_found, _history_unavailable
from .history import validate_conversation_id
from .history_constants import PRODUCT_SCOPE_CHAT
from .markdown_xlsx import MarkdownTableError, markdown_tables_to_xlsx
from .swallowed_failure_log import log_swallowed_failure
import logging

_LOG = logging.getLogger(__name__)
ANSWER_TABLE_XLSX_PATH = "/api/conversations/{conversation_id}/messages/{message_number}/tables/{table_number}/xlsx"
_BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


async def answer_table_xlsx(request: Request) -> Response:
    if not auth_ready(request):
        return _history_unavailable()
    uid = current_user_id(request)
    if uid is None:
        return Response("로그인이 필요합니다.", status_code=401)
    try:
        cid = validate_conversation_id(request.path_params.get("conversation_id"))
        message_number = int(request.path_params.get("message_number", ""))
        table_number = int(request.path_params.get("table_number", ""))
        if message_number < 1 or table_number < 1:
            raise ValueError
    except (ValueError, TypeError):
        return _conversation_not_found()
    store = request.app.state.history_store
    try:
        conversation = await store.get_conversation(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="answer_table_xlsx", stage="load_conversation", exc=exc)
        return _history_unavailable()
    if conversation is None:
        return _conversation_not_found()
    messages = conversation.get("messages") or []
    if message_number > len(messages):
        return _conversation_not_found()
    message = messages[message_number - 1]
    if message.get("role") != "assistant" or message.get("status", "complete") != "complete":
        return _conversation_not_found()
    try:
        all_bytes = markdown_tables_to_xlsx(message.get("content", ""))
    except MarkdownTableError as exc:
        status = 404 if exc.code == "no_table" else 422
        return Response(str(exc), status_code=status, media_type="text/plain; charset=utf-8")
    except Exception as exc:
        log_swallowed_failure(_LOG, event="answer_table_xlsx", stage="convert", exc=exc)
        return Response("엑셀 파일을 만들지 못했습니다.", status_code=500)
    # Generate just the requested sheet while using the shared converter as authority.
    try:
        from io import BytesIO
        from openpyxl import load_workbook
        workbook = load_workbook(BytesIO(all_bytes))
        if table_number > len(workbook.worksheets):
            workbook.close()
            return Response("표가 없습니다.", status_code=404)
        selected = workbook.worksheets[table_number - 1]
        result = BytesIO()
        single = __import__("openpyxl").Workbook()
        sheet = single.active
        for row in selected.iter_rows():
            for cell in row:
                sheet.cell(cell.row, cell.column, cell.value)
        single.save(result)
        single.close()
        workbook.close()
        payload = result.getvalue()
    except Exception as exc:
        log_swallowed_failure(_LOG, event="answer_table_xlsx", stage="select_table", exc=exc)
        return Response("엑셀 파일을 만들지 못했습니다.", status_code=500)
    title = _BAD_FILENAME.sub("", str(conversation.get("title") or "")).strip().strip(".") or "표"
    filename = f"{title}.xlsx"
    return Response(payload, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


__all__ = ["ANSWER_TABLE_XLSX_PATH", "answer_table_xlsx"]
