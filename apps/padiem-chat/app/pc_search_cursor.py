"""#106: a search page or a stop names only its cursor; the search itself is recovered from the record.

The first call of a search is recorded under its owner and tool call ref when it is dispatched.
The PC answer that names next_cursor attaches that cursor to the record, and so does the search_id
the same answer names when it is another id (a walk answer's search_id is the id the search started
with; its next_cursor is new on every page; a stop is given the search_id). A later page, or a
stop, that names only the cursor is filled from that record, for the same owner only. The PC keeps
its own binding check, so anything that does not match its state is still refused there.

A search started with a retry key has no call ref in the queue: the key is kept in the dispatch's
tool_request_ref and tool_call_ref stays empty. One retry key is one run and one call, so such a
search is recorded under its run, and its result finds the record by the same run.
"""
from __future__ import annotations

import json
import re
from typing import Any

from padiem_ai_core.pc_file_receipts import keyed_file_job_id
from padiem_ai_core.pc_walk_arguments import SEARCH_CURSOR

#: The MCP search tools that page. A name search pages as the recursive tool; a content search as its own.
SEARCH_PAGE_TOOLS = ("pc_search", "pc_search_contents")
_MODE_BY_TOOL = {"pc_search": "name", "pc_search_contents": "content"}
_CONTINUATION_KEYS = frozenset({"cursor", "cancel", "page_size", "path", "recursive"})
_REFUSED = "Invalid MCP PC arguments"


def history_of(request) -> Any:
    return getattr(getattr(getattr(request, "app", None), "state", None), "history_store", None)


def continuation_named(arguments) -> bool:
    """A page or a stop that names its cursor and no query: the record supplies the search."""
    return (isinstance(arguments, dict) and "cursor" in arguments and "query" not in arguments
            and "job_id" not in arguments)


def _folder(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().replace("\\", "/")
    return "." if text in ("", ".", "./") else text


async def resolve_search_continuation(history, *, uid, arguments, tool_name) -> dict:
    """The arguments with the recorded query, folder and recursive flag, or ValueError."""
    read = getattr(history, "read_pc_search_cursor", None)
    stored = None
    if read is not None and isinstance(uid, str) and uid:
        try:
            stored = await read(user_id=uid, cursor=arguments["cursor"])
        except Exception:
            stored = None  # a queue that cannot answer is the same refusal as no record
    if not isinstance(stored, dict) or stored.get("search_mode") != _MODE_BY_TOOL.get(tool_name):
        raise ValueError(_REFUSED)
    stored_path = _folder(stored.get("search_path")) or "."
    if "path" in arguments and _folder(arguments["path"]) != stored_path:
        raise ValueError(_REFUSED)
    if tool_name == "pc_search" and arguments.get("recursive") is False:
        raise ValueError(_REFUSED)
    filled = {key: value for key, value in arguments.items() if key != "path"}
    filled["query"] = stored["search_query"]
    filled["path"] = stored_path
    if tool_name == "pc_search":
        filled["recursive"] = True
    if arguments.get("cancel") is True:
        # A stopped search needs no record; a failed removal never fails the stop.
        await forget_search(history, uid=uid, cursor=arguments["cursor"])
    return filled


def search_record_ref(*, tool_call_ref, keyed_run_id=None):
    """The name a search call is recorded under: its run when it carries a retry key, else its call ref."""
    return keyed_run_id if isinstance(keyed_run_id, str) and keyed_run_id else tool_call_ref


def dispatched_search_ref(dispatch) -> str | None:
    """The name a result finds its record by: the dispatch's call ref, or the run of a keyed search."""
    if not isinstance(dispatch, dict):
        return None
    ref = dispatch.get("tool_call_ref")
    if isinstance(ref, str) and ref:
        return ref
    run = dispatch.get("run_id")
    try:
        keyed_file_job_id(run)  # only a keyed file run has no call ref and still carries a search record
    except ValueError:
        return None
    return run


async def remember_search_call(history, *, uid, tool_call_ref, query, path, mode, keyed_run_id=None) -> None:
    """Record a dispatched search call. Bookkeeping never fails the search itself."""
    remember = getattr(history, "remember_search_call", None)
    tool_call_ref = search_record_ref(tool_call_ref=tool_call_ref, keyed_run_id=keyed_run_id)
    if remember is None or not isinstance(uid, str) or not uid or not tool_call_ref or not query:
        return
    try:
        await remember(user_id=uid, tool_call_ref=tool_call_ref, search_query=query,
                       search_path=path if isinstance(path, str) else ".", search_mode=mode)
    except Exception:
        return


async def forget_search(history, *, uid, tool_ref=None, cursor=None) -> None:
    """Drop the records of a search that is over. Bookkeeping never fails the search itself."""
    forget = getattr(history, "forget_search", None)
    if forget is None or not isinstance(uid, str) or not uid or (tool_ref is None and cursor is None):
        return
    try:
        await forget(user_id=uid, tool_call_ref=tool_ref, cursor=cursor)
    except Exception:
        return


async def attach_search_cursor(history, *, uid, tool_call_ref, raw) -> None:
    """Link the cursor the PC answered with to the recorded call; drop the records of a search that ended."""
    attach = getattr(history, "attach_search_cursor", None)
    ended = search_ended_id(raw)
    if ended is not None:
        if isinstance(tool_call_ref, str) and tool_call_ref:
            await forget_search(history, uid=uid, tool_ref=tool_call_ref, cursor=ended or None)
        return
    cursor = next_cursor_of(raw)
    if attach is None or cursor is None or not isinstance(uid, str) or not uid or not tool_call_ref:
        return
    search_id = search_id_of(raw)
    try:
        if search_id is None or search_id == cursor:
            await attach(user_id=uid, tool_call_ref=tool_call_ref, cursor=cursor)
        else:
            await attach(user_id=uid, tool_call_ref=tool_call_ref, cursor=cursor, search_id=search_id)
    except Exception:
        return


def search_ended_id(raw) -> str | None:
    """"" for a paged search answer that cannot continue (finished or cut), its search_id when it names one, else None."""
    for body in _bodies(raw):
        if body.get("continuation_allowed") is False and body.get("next_cursor") is None:
            value = body.get("search_id")
            return value if isinstance(value, str) and SEARCH_CURSOR.fullmatch(value) else ""
    return None


def search_id_of(raw) -> str | None:
    """The id of the whole search an answer names (its start id), when it is well formed."""
    for body in _bodies(raw):
        value = body.get("search_id")
        if isinstance(value, str) and SEARCH_CURSOR.fullmatch(value):
            return value
    return None


def next_cursor_of(raw) -> str | None:
    """The search cursor an answer names, read from the answer or from its output text."""
    for body in _bodies(raw):
        for key in ("next_cursor", "search_id"):
            value = body.get(key)
            if isinstance(value, str) and SEARCH_CURSOR.fullmatch(value):
                return value
    return None


def _bodies(raw) -> list[dict]:
    """The answer, and the JSON its output text carries, as dicts."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    bodies = [parsed]
    if isinstance(parsed, dict) and isinstance(parsed.get("output"), str):
        try:
            bodies.append(json.loads(parsed["output"]))
        except ValueError:
            pass
    return [body for body in bodies if isinstance(body, dict)]
