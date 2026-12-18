"""lovetree_assistant find 모드 ("말로 찾기"): 웹 검색으로 유튜브 영상 후보를 찾는다.

흐름: 모델이 검색어 1~3개를 만든다 → 웹 검색으로 후보를 모은다 → 모델이
후보 중 골라 이유를 단다 → 유튜브 영상 주소만 정규화·중복 제거·제외 목록을
반영해 돌려준다. 모델이 목록에 없는 주소를 지어내면 서버가 버린다.

계약 응답 모양은 이 모듈이 내부 답으로 돌려주고, 서비스가
{"ok":true,"results":[…],"queries_used":[…],"partial":bool}로 내보낸다.
창구 문제는 {"ok":false,"error":"find_unavailable"}로 변환된다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

LOVETREE_FIND_BUDGET_SECONDS = 25.0  # tier-limit-keep: 3 agreed whole-call budget for find
LOVETREE_FIND_QUERY_MAX_CHARS = 300  # tier-limit-keep: 3 caller query bound
LOVETREE_FIND_SEARCH_CALL_LIMIT = 3  # tier-limit-keep: 3 server cap on web search calls per find
LOVETREE_FIND_MAX_RESULTS_CAP = 8  # tier-limit-keep: 3 server cap on find results
LOVETREE_FIND_EXCLUDE_LIMIT = 50  # tier-limit-keep: 3 agreed exclusion list bound
LOVETREE_FIND_EXCLUDE_ID_MAX_CHARS = 64  # tier-limit-keep: 3 caller exclusion id bound
LOVETREE_FIND_SEARCH_RESULT_LIMIT = 10  # tier-limit-keep: 3 per-query candidate bound
LOVETREE_FIND_WHY_MAX_CHARS = 80  # tier-limit-keep: 3 receiving why bound
LOVETREE_FIND_MODEL_QUERY_MAX_CHARS = 200  # tier-limit-keep: 3 receiving model query bound
LOVETREE_FIND_CANDIDATE_TEXT_MAX_CHARS = 200  # tier-limit-keep: 3 public candidate text bound

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
logger = logging.getLogger("korean-ai-platform.pilot.lovetree-assistant")

_YOUTUBE_SHORT_HOST = "youtu.be"
_YOUTUBE_WATCH_PATH = "/watch"
_YOUTUBE_SHORTS_PREFIX = "/shorts/"


def youtube_video_id(url: Any) -> str | None:
    """유튜브 영상 주소(watch·youtu.be·shorts)에서 영상 id만 뽑는다. 그 외는 None."""
    if not isinstance(url, str) or not url.strip():
        return None
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"}:
        return None
    host = (parts.hostname or "").lower()
    path = parts.path or ""
    video_id: str | None = None
    if host == _YOUTUBE_SHORT_HOST or host.endswith("." + _YOUTUBE_SHORT_HOST):
        video_id = path.strip("/").split("/")[0] if path.strip("/") else None
    elif host == "youtube.com" or host.endswith(".youtube.com"):
        if path.rstrip("/") == _YOUTUBE_WATCH_PATH:
            video_id = parse_qs(parts.query).get("v", [""])[0] or None
        elif path.startswith(_YOUTUBE_SHORTS_PREFIX):
            rest = path[len(_YOUTUBE_SHORTS_PREFIX):]
            video_id = rest.split("/")[0] or None
    if video_id and _VIDEO_ID.fullmatch(video_id):
        return video_id
    return None


def canonical_youtube_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def normalize_exclude_ids(entries: Any) -> set[str]:
    """제외 목록 항목(영상 id 또는 유튜브 주소)을 영상 id 집합으로 정규화한다."""
    excluded: set[str] = set()
    if not isinstance(entries, list):
        return excluded
    for entry in entries:
        if not isinstance(entry, str):
            continue
        video_id = youtube_video_id(entry)
        if video_id is None and _VIDEO_ID.fullmatch(entry.strip()):
            video_id = entry.strip()
        if video_id:
            excluded.add(video_id)
    return excluded


def validate_find_input(value: dict[str, Any], locale: Any, tier: str) -> dict[str, Any]:
    """find 요청을 정규화한다. 검증 도우미는 계약 모듈에서 늦게 가져온다(순환 방지)."""
    from .lovetree_assistant import (
        LOVETREE_CONTEXT_TAG_MAX_CHARS,
        LOVETREE_DRAFT_TAG_LIMIT,
        LOVETREE_INTRO_TOP_TAG_LIMIT,
        LOVETREE_LOCALES,
        LOVETREE_TREE_NAME_MAX_CHARS,
        LOVETREE_VIDEO_TEXT_MAX_CHARS,
        USER_TIER_FIELD,
        LovetreeRequestError,
        _bounded_text,
        _checked_object,
        _string_list,
        _validated_user_hash,
    )

    user_hash = _validated_user_hash(value)
    find = _checked_object(
        value["find"], required=(),
        optional=("query", "locale", "context", "exclude_video_ids", "limits"),
        path="find", message="find fields are invalid")
    query_raw = find.get("query", "")
    if not isinstance(query_raw, str):
        raise LovetreeRequestError(
            "find query is invalid", field="find.query", reason="invalid_type")
    query = query_raw.strip()
    if len(query) > LOVETREE_FIND_QUERY_MAX_CHARS:
        raise LovetreeRequestError(
            "find query is invalid", field="find.query", reason="too_long")
    locale_raw = find.get("locale", locale)
    if locale_raw is None:
        locale_value = "ko"
    elif not isinstance(locale_raw, str) or locale_raw not in LOVETREE_LOCALES:
        raise LovetreeRequestError(
            "find locale is invalid", field="find.locale", reason="invalid_value")
    else:
        locale_value = locale_raw
    context_norm: dict[str, Any] = {}
    if "context" in find:
        context = _checked_object(
            find["context"], required=(), optional=("tree", "moment"),
            path="find.context", message="find context fields are invalid")
        if "tree" in context:
            tree = _checked_object(
                context["tree"], required=("name",), optional=("top_tags",),
                path="find.context.tree", message="find context tree fields are invalid")
            from .lovetree_assistant import _required_text

            context_norm["tree"] = {
                "name": _required_text(
                    tree["name"], maximum=LOVETREE_TREE_NAME_MAX_CHARS,
                    field="find.context.tree.name"),
                "top_tags": _string_list(
                    tree.get("top_tags", []), limit=LOVETREE_INTRO_TOP_TAG_LIMIT,
                    maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS,
                    field="find.context.tree.top_tags"),
            }
        if "moment" in context:
            moment = _checked_object(
                context["moment"], required=(),
                optional=("title", "video_title", "channel", "tags"),
                path="find.context.moment",
                message="find context moment fields are invalid")
            moment_norm = {
                "title": _bounded_text(
                    moment.get("title", ""), maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                    field="find.context.moment.title"),
                "video_title": _bounded_text(
                    moment.get("video_title", ""),
                    maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                    field="find.context.moment.video_title"),
                "channel": _bounded_text(
                    moment.get("channel", ""),
                    maximum=LOVETREE_VIDEO_TEXT_MAX_CHARS,
                    field="find.context.moment.channel"),
                "tags": _string_list(
                    moment.get("tags", []), limit=LOVETREE_DRAFT_TAG_LIMIT,
                    maximum=LOVETREE_CONTEXT_TAG_MAX_CHARS,
                    field="find.context.moment.tags"),
            }
            if not moment_norm["title"] and not moment_norm["video_title"]:
                raise LovetreeRequestError(
                    "find context moment is invalid",
                    field="find.context.moment", reason="invalid_value")
            context_norm["moment"] = moment_norm
    if not query and "tree" not in context_norm and "moment" not in context_norm:
        raise LovetreeRequestError(
            "find query or context is required",
            field="find.query", reason="invalid_value")
    exclude_ids = _string_list(
        find.get("exclude_video_ids", []), limit=LOVETREE_FIND_EXCLUDE_LIMIT,
        maximum=LOVETREE_FIND_EXCLUDE_ID_MAX_CHARS,
        field="find.exclude_video_ids")
    max_results = LOVETREE_FIND_MAX_RESULTS_CAP
    if "limits" in find:
        limits = _checked_object(
            find["limits"], required=(), optional=("max_results",),
            path="find.limits", message="find limits fields are invalid")
        if "max_results" in limits:
            raw_max = limits["max_results"]
            if isinstance(raw_max, bool) or not isinstance(raw_max, int):
                raise LovetreeRequestError(
                    "find max_results is invalid",
                    field="find.limits.max_results", reason="invalid_type")
            if raw_max < 1:
                raise LovetreeRequestError(
                    "find max_results is invalid",
                    field="find.limits.max_results", reason="invalid_value")
            max_results = min(raw_max, LOVETREE_FIND_MAX_RESULTS_CAP)
    result: dict[str, Any] = {
        "mode": "find",
        "find": {
            "query": query,
            "locale": locale_value,
            "context": context_norm,
            "exclude_video_ids": exclude_ids,
            "limits": {"max_results": max_results},
        },
        "user_hash": user_hash,
    }
    if "locale" in value:
        result["locale"] = locale
    if USER_TIER_FIELD in value:
        result[USER_TIER_FIELD] = tier
    return result


def _unavailable(reason: str, *, error_type: str | None = None,
                 http_status: int | None = None) -> dict[str, Any]:
    # Fixed reason codes, error type names and HTTP statuses only; search
    # queries, provider messages and credentials stay out.
    if error_type is not None:
        logger.warning(
            "lovetree_assistant_unavailable mode=find reason=%s "
            "error_type=%s http_status=%s",
            reason, error_type,
            http_status if http_status is not None else "none")
    else:
        logger.warning("lovetree_assistant_unavailable mode=find reason=%s", reason)
    return {"status": "unavailable", "results": [], "queries_used": [], "partial": False}


def _loads_first_object(text: Any) -> Any:
    if not isinstance(text, str):
        return None
    from .generic_task_shared import extract_first_json_object

    candidate = extract_first_json_object(text)
    if candidate is None:
        return None
    try:
        return json.loads(candidate)
    except (json.JSONDecodeError, TypeError):
        return None


def _clean_text(value: Any, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:maximum]


def render_find_queries_prompt(request: dict[str, Any]) -> tuple[str, str]:
    find = request["find"]
    system = (
        "너는 말로 찾기 검색어를 만드는 도우미다. 사용자 요청과 맥락(나무·순간 정보)을 보고 "
        "유튜브 영상을 찾는 검색어 1~3개를 만든다. 요청이 비어 있으면 이 노래의 다른 무대 "
        "영상을 찾는 검색어를 만든다. JSON만 출력한다: {\"queries\": [\"검색어\", ...]}"
    )
    user = json.dumps({
        "mode": "find",
        "query": find["query"],
        "locale": find["locale"],
        "context": find["context"],
    }, ensure_ascii=False)
    return system, user


def render_find_select_prompt(
    request: dict[str, Any], candidates: list[dict[str, Any]],
) -> tuple[str, str]:
    find = request["find"]
    system = (
        "너는 유튜브 영상 후보를 고르는 도우미다. 후보 목록에 있는 주소만 고르고 목록에 "
        "없는 주소를 지어내지 않는다. 요청과 맥락에 맞는 순으로 최대 "
        f"{find['limits']['max_results']}개를 고르고 각 영상에 맞는 이유를 80자 이내로 단다. "
        "JSON만 출력한다: {\"results\": [{\"url\": \"후보 주소\", \"why\": \"이유\"}]}"
    )
    user = json.dumps({
        "mode": "find",
        "query": find["query"],
        "locale": find["locale"],
        "context": find["context"],
        "candidates": candidates,
    }, ensure_ascii=False)
    return system, user


def _parse_queries(text: Any) -> list[str] | None:
    parsed = _loads_first_object(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("queries"), list):
        return None
    queries: list[str] = []
    for item in parsed["queries"]:
        cleaned = _clean_text(item, LOVETREE_FIND_MODEL_QUERY_MAX_CHARS)
        if cleaned and cleaned not in queries:
            queries.append(cleaned)
        if len(queries) >= LOVETREE_FIND_SEARCH_CALL_LIMIT:
            break
    return queries


def _field(item: Any, name: str) -> Any:
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def _candidate(item: Any, excluded: set[str]) -> tuple[str, dict[str, Any]] | None:
    video_id = youtube_video_id(_field(item, "url"))
    if video_id is None or video_id in excluded:
        return None
    candidate = {
        "url": canonical_youtube_url(video_id),
        "title": _clean_text(_field(item, "title"), LOVETREE_FIND_CANDIDATE_TEXT_MAX_CHARS),
        "channel": _clean_text(_field(item, "channel"), LOVETREE_FIND_CANDIDATE_TEXT_MAX_CHARS),
        "snippet": _clean_text(_field(item, "snippet"), LOVETREE_FIND_CANDIDATE_TEXT_MAX_CHARS),
    }
    return video_id, candidate


def _parse_selection(
    text: Any, candidates: dict[str, dict[str, Any]], max_results: int,
) -> list[dict[str, Any]] | None:
    parsed = _loads_first_object(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
        return None
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in parsed["results"]:
        if len(selected) >= max_results:
            break
        if not isinstance(item, dict):
            continue
        video_id = youtube_video_id(item.get("url"))
        candidate = candidates.get(video_id) if video_id else None
        if candidate is None or video_id in seen:
            continue
        seen.add(video_id)
        selected.append({
            "url": candidate["url"],
            "title": candidate["title"],
            "channel": candidate["channel"],
            "why": _clean_text(item.get("why"), LOVETREE_FIND_WHY_MAX_CHARS),
        })
    return selected


def _fallback_results(
    candidates: dict[str, dict[str, Any]], max_results: int,
) -> list[dict[str, Any]]:
    return [
        {"url": c["url"], "title": c["title"], "channel": c["channel"], "why": ""}
        for c in list(candidates.values())[:max_results]
    ]


async def _run_find(
    request: dict[str, Any], *, complete: Any, search: Any,
    stats: dict[str, int],
    budget_seconds: float | None = None, clock: Any = time.monotonic,
) -> dict[str, Any]:
    """검색어 생성 → 웹 검색 → 후보 선택을 시간 예산 안에서 잇는 내부 답."""
    if complete is None or search is None:
        return _unavailable("web_search_unavailable")
    budget = LOVETREE_FIND_BUDGET_SECONDS if budget_seconds is None else budget_seconds
    deadline = clock() + budget
    find = request["find"]
    user_query = find["query"]
    max_results = find["limits"]["max_results"]
    excluded = normalize_exclude_ids(find["exclude_video_ids"])
    partial = False

    def remaining() -> float:
        return deadline - clock()

    # 1) 모델이 검색어를 만든다. 실패하면 사용자 요청이 곧 검색어가 된다.
    queries: list[str] | None = None
    try:
        if remaining() <= 0:
            raise TimeoutError
        system, user = render_find_queries_prompt(request)
        text = await asyncio.wait_for(complete(system=system, user=user), timeout=remaining())
        queries = _parse_queries(text)
    except (asyncio.TimeoutError, TimeoutError):
        return {"status": "partial", "results": [], "queries_used": [], "partial": True}
    except Exception:
        queries = None
    if not queries:
        if not user_query:
            return _unavailable("no_queries")
        queries = [user_query]
    queries = queries[:LOVETREE_FIND_SEARCH_CALL_LIMIT]

    # 2) 검색으로 후보를 모은다. 개별 실패는 건너뛰고, 전부 실패하면 창구 문제.
    candidates: dict[str, dict[str, Any]] = {}
    queries_used: list[str] = []
    search_ok = 0
    search_error_type: str | None = None
    search_http_status: int | None = None
    for query in queries:
        if remaining() <= 0:
            partial = True
            break
        queries_used.append(query)
        stats["queries"] += 1
        try:
            items = await asyncio.wait_for(
                search(query, limit=LOVETREE_FIND_SEARCH_RESULT_LIMIT),
                timeout=remaining(),
            )
        except (asyncio.TimeoutError, TimeoutError):
            partial = True
            break
        except Exception as exc:
            # Only the safe type name and HTTP status survive for the
            # search_failed record below; the message never does.
            from .generic_task_shared import _error_fields

            search_error_type, _, _, search_http_status = _error_fields(exc)
            continue
        search_ok += 1
        stats["search_ok"] += 1
        for item in items or []:
            stats["docs"] += 1
            video_id = youtube_video_id(_field(item, "url"))
            if video_id is not None:
                stats["youtube"] += 1
                if video_id in excluded:
                    stats["excluded"] += 1
            found = _candidate(item, excluded)
            if found is not None:
                video_id, candidate = found
                candidates.setdefault(video_id, candidate)
    if search_ok == 0:
        if partial:
            return {"status": "partial", "results": [],
                    "queries_used": queries_used, "partial": True}
        return _unavailable(
            "search_failed", error_type=search_error_type,
            http_status=search_http_status)
    if not candidates:
        return {"status": "ok", "results": [], "queries_used": queries_used,
                "partial": partial}

    # 3) 모델이 후보 중 고른다. 선택 호출이 실패하면 찾은 후보를 그대로 쓴다.
    selected: list[dict[str, Any]] | None = None
    try:
        if remaining() <= 0:
            raise TimeoutError
        system, user = render_find_select_prompt(request, list(candidates.values()))
        text = await asyncio.wait_for(complete(system=system, user=user), timeout=remaining())
        selected = _parse_selection(text, candidates, max_results)
    except (asyncio.TimeoutError, TimeoutError):
        partial = True
        selected = None
    except Exception:
        selected = None
    if selected is None:
        selected = _fallback_results(candidates, max_results)
    return {
        "status": "partial" if partial else "ok",
        "results": selected[:max_results],
        "queries_used": queries_used,
        "partial": partial,
    }


async def run_find(
    request: dict[str, Any], *, complete: Any, search: Any,
    budget_seconds: float | None = None, clock: Any = time.monotonic,
) -> dict[str, Any]:
    stats = {"queries": 0, "search_ok": 0, "docs": 0, "youtube": 0, "excluded": 0, "selected": 0}
    try:
        result = await _run_find(
            request, complete=complete, search=search, stats=stats,
            budget_seconds=budget_seconds, clock=clock,
        )
        stats["selected"] = len(result["results"])
        return result
    finally:
        logger.info(
            "lovetree_find_search queries=%d search_ok=%d docs=%d youtube=%d excluded=%d selected=%d",
            stats["queries"], stats["search_ok"], stats["docs"], stats["youtube"],
            stats["excluded"], stats["selected"],
        )
