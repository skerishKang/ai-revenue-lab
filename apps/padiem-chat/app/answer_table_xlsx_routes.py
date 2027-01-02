"""Owner-scoped download of a table from a stored assistant answer."""
from __future__ import annotations

import json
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
_A2UI_FENCE = re.compile(r"```a2ui\s*([\s\S]*?)```", re.I)
_SCHEDULE_COLUMNS = ["완료", "날짜", "시간", "제목"]


def _a2ui_messages(block: str) -> list:
    """The a2ui block's messages: one JSON value, or JSON lines."""
    text = block.strip()
    if not text:
        return []
    try:
        value = json.loads(text)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="answer_table_xlsx", stage="a2ui_json", exc=exc)
        value = None
        try:
            value = [json.loads(line) for line in text.splitlines() if line.strip()]
        except Exception as lines_exc:
            log_swallowed_failure(_LOG, event="answer_table_xlsx", stage="a2ui_json_lines", exc=lines_exc)
            return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _as_table(columns, rows) -> tuple[list[str], list[list[str]]] | None:
    if not isinstance(columns, list) or not isinstance(rows, list) or not columns:
        return None
    header = [str(cell) for cell in columns]
    body: list[list[str]] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        body.append([str(cell) if cell is not None else "" for cell in row])
    return (header, body)


def _a2ui_tables(block: str) -> list[tuple[list[str], list[list[str]]]]:
    """Tables inside one fenced a2ui block, in the order the card shows them."""
    tables: list[tuple[list[str], list[list[str]]]] = []
    for message in _a2ui_messages(block):
        card = message.get("card")
        if card == "table":
            found = _as_table(message.get("columns"), message.get("rows"))
        elif card == "schedule":
            found = _as_table(_SCHEDULE_COLUMNS, message.get("rows"))
        else:
            found = None
            surface = message.get("createSurface")
            components = surface.get("components") if isinstance(surface, dict) else None
            if isinstance(components, list):
                for item in components:
                    if isinstance(item, dict) and item.get("component") == "Table":
                        found = _as_table(item.get("columns"), item.get("rows"))
                        if found:
                            break
                    found = None
        if found:
            tables.append(found)
    return tables


def _answer_tables(content: str) -> list[tuple[list[str], list[list[str]]]]:
    """Every table in the stored answer, in reading order: markdown and a2ui.

    The screen numbers its tables in that same order, so a table number picks
    the table the member saw. Nothing comes from the browser: only the stored
    answer text is read.
    """
    from .markdown_xlsx import _parse_tables

    text = content if isinstance(content, str) else ""
    tables: list[tuple[list[str], list[list[str]]]] = []
    cursor = 0
    for match in _A2UI_FENCE.finditer(text):
        segment = text[cursor:match.start()]
        try:
            tables.extend(_parse_tables(segment))
        except MarkdownTableError:
            pass
        tables.extend(_a2ui_tables(match.group(1)))
        cursor = match.end()
    try:
        tables.extend(_parse_tables(text[cursor:]))
    except MarkdownTableError:
        pass
    return tables


def _table_markdown(header: list[str], rows: list[list[str]]) -> str:
    def line(cells: list[str]) -> str:
        return "|" + "|".join(str(cell).replace("|", "\\|").replace("\n", " ") for cell in cells) + "|"

    return "\n".join([line(header), line(["---"] * len(header))] + [line(row) for row in rows])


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
        # Markdown tables and a2ui tables are both taken from the stored answer.
        picked = _answer_tables(message.get("content", ""))
        if table_number > len(picked):
            raise MarkdownTableError("no_table", "표가 없습니다.")
        header, rows = picked[table_number - 1]
        all_bytes = markdown_tables_to_xlsx(_table_markdown(header, rows))
    except MarkdownTableError as exc:
        status = 404 if exc.code == "no_table" else 422
        return Response(str(exc), status_code=status, media_type="text/plain; charset=utf-8")
    except Exception as exc:
        log_swallowed_failure(_LOG, event="answer_table_xlsx", stage="convert", exc=exc)
        return Response("엑셀 파일을 만들지 못했습니다.", status_code=500)
    # The converter already received only the table the member asked for.
    payload = all_bytes
    title = _BAD_FILENAME.sub("", str(conversation.get("title") or "")).strip().strip(".") or "표"
    filename = f"{title}.xlsx"
    return Response(payload, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


__all__ = ["ANSWER_TABLE_XLSX_PATH", "answer_table_xlsx"]
