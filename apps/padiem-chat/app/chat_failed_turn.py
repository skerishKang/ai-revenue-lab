"""#9632 후속: 실패로 끝난 채팅 턴을 저장하고, 다시 열 때 실패로 표시한다.

스트림이 멈추거나 오류로 끝난 턴은 종전에는 저장되지 않아 새로고침하면
사용자 질문까지 사라졌다. 이제 실패 턴도 사용자 메시지와 함께 저장한다.
답이 없을 자리의 문장은 원인 구분 문구 자체이며, 대화 상세 읽기는 그
문장을 실패 턴으로 표시한다. 성공한 답변으로는 실패 턴의 답변 자리를
바꿔 채우므로, 다시 시도가 성공해도 같은 질문이 두 번 남지 않는다.
"""
from __future__ import annotations

from .history_constants import PRODUCT_SCOPE_CHAT, _require_product_scope
from .history_ids import validate_conversation_id
from .history_text import _bounded_text, _now_iso

COPY_STALLED = "모델 응답이 멈췄습니다. 다시 시도해 주세요."
COPY_LATE = "응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요."
COPY_MODEL_GONE = "선택한 모델이 없어 등급 기본 모델로 바꿨습니다. 다시 시도해 주세요."
COPY_GENERIC = "답변을 불러오지 못했습니다. 다시 시도해 주세요."

_CATEGORIES: dict[str, str] = {
    COPY_STALLED: "model_stalled",
    COPY_LATE: "response_late",
    COPY_MODEL_GONE: "model_unavailable",
    COPY_GENERIC: "failed",
}

FAILED_CONTENTS: tuple[str, ...] = tuple(_CATEGORIES)


def category_for_copy(content: object) -> str | None:
    """저장 문구가 실패 안내 문구면 그 원인 구분을 돌려준다."""
    if not isinstance(content, str):
        return None
    return _CATEGORIES.get(content)


def failure_copy_for(code: str, *, started: bool) -> tuple[str, str, bool]:
    """(프레임 오류 코드, 저장 문구, 저장 문구를 프레임 메시지로 쓸지)"""
    if code == "model_unavailable":
        return code, COPY_MODEL_GONE, True
    if code == "upstream_timeout":
        return code, (COPY_STALLED if started else COPY_LATE), True
    if code == "empty_upstream_answer":
        return code, COPY_LATE, True
    return code, COPY_GENERIC, False


async def save_failed_exchange(
    store, uid, conversation_id, user_text, copy: str, *, project_id=None,
) -> str | None:
    """실패 턴 1건을 저장한다. 저장 실패는 흐름 오류를 가리지 않는다.

    자동 재시도(#9643)가 같은 턴을 한 번 더 보내 실패해도 마지막 교환이
    이미 같은 질문의 실패 턴이면 중복으로 저장하지 않는다.
    """
    if store is None or not uid or not user_text:
        return None
    if conversation_id:
        try:
            existing = await store.get_conversation(
                uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT,
            )
        except Exception:
            existing = None
        messages = (existing or {}).get("messages") or []
        tail = iter(reversed(messages))
        last = next(tail, {})
        previous = next(tail, {})
        if (
            last.get("role") == "assistant"
            and last.get("content") in _CATEGORIES
            and previous.get("role") == "user"
            and str(previous.get("content", "")).strip() == str(user_text).strip()
        ):
            return conversation_id
    try:
        if project_id is None:
            return await store.append_exchange(
                uid, conversation_id, user_text, copy,
                product_scope=PRODUCT_SCOPE_CHAT,
            )
        return await store.append_exchange(
            uid, conversation_id, user_text, copy,
            project_id=project_id, product_scope=PRODUCT_SCOPE_CHAT,
        )
    except Exception:
        return None


async def _replace_failed_last(
    store, uid, conversation_id, user_text, answer, *, project_id=None,
) -> bool:
    """#9632 후속: 마지막 교환이 실패 문구면 그 답변 자리를 성공 답변으로 바꾼다.

    스토어에 메서드를 늘리지 않고 기존 원시 연산만으로 교체한다(#7809).
    소유권·스코프·프로젝트가 어긋나거나 마지막 교환이 실패 턴이 아니면
    아무것도 바꾸지 않고 False를 돌려준다.
    """
    scope = _require_product_scope(PRODUCT_SCOPE_CHAT)
    cid = validate_conversation_id(conversation_id)
    if cid is None or not isinstance(uid, str) or not uid:
        return False
    owned = await store._first(
        "SELECT project_id FROM conversations WHERE id=? AND user_id=? AND product_scope=? "
        "AND deleted_at IS NULL",
        cid, uid, scope,
    )
    if not owned:
        return False
    stored_project = str(owned.get("project_id")) if owned.get("project_id") is not None else None
    if stored_project != project_id:
        return False
    message_chars = await store._history_message_limit(uid, scope)
    try:
        user_content = _bounded_text(user_text, "user_text", max_chars=message_chars)
        assistant_content = _bounded_text(
            answer, "assistant_text", max_chars=message_chars,
        )
    except Exception:
        return False
    rows = await store._all(
        "SELECT id, role, content FROM messages WHERE conversation_id=? "
        "ORDER BY sequence_number DESC LIMIT 2",
        cid,
    )
    if len(rows) != 2:
        return False
    last, previous = rows[0], rows[1]
    if str(last.get("role", "")) != "assistant" or str(previous.get("role", "")) != "user":
        return False
    if str(last.get("content", "")) not in FAILED_CONTENTS:
        return False
    if str(previous.get("content", "")) != user_content:
        return False
    answer_id = str(last.get("id", ""))
    await store._put_full_message(
        cid, answer_id, answer.strip(), preview_limit=message_chars,
    )
    await store._run(
        "UPDATE messages SET content=? WHERE id=? AND conversation_id=?",
        assistant_content, answer_id, cid,
    )
    await store._run(
        "UPDATE conversations SET updated_at=? WHERE id=? AND user_id=?",
        _now_iso(), cid, uid,
    )
    return True


async def save_success_exchange(
    store, uid, conversation_id, user_text, answer, *, project_id=None,
) -> str | None:
    """성공 답변을 저장한다. 바로 앞 실패 턴이 있으면 그 자리를 바꾼다.

    실패 턴 교체가 소유권 등에서 맞지 않으면 종전처럼 새 교환으로 저장한다
    (소유권 오류는 기존 계약대로 호출자에게 올린다).
    """
    if conversation_id:
        try:
            replaced = await _replace_failed_last(
                store, uid, conversation_id, user_text, answer, project_id=project_id,
            )
        except Exception:
            replaced = False
        if replaced:
            return conversation_id
    if project_id is None:
        return await store.append_exchange(
            uid, conversation_id, user_text, answer,
            product_scope=PRODUCT_SCOPE_CHAT,
        )
    return await store.append_exchange(
        uid, conversation_id, user_text, answer,
        project_id=project_id, product_scope=PRODUCT_SCOPE_CHAT,
    )


def annotate_failed_messages(conversation: dict) -> dict:
    """대화 상세의 실패 문구 답변에 failed/error_code 표시를 붙인다."""
    messages = conversation.get("messages")
    if not isinstance(messages, list):
        return conversation
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        category = _CATEGORIES.get(message.get("content"))
        if category is not None:
            message["failed"] = True
            message["error_code"] = category
    return conversation
