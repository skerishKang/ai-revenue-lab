"""#9632 후속: 실패로 끝난 채팅 턴을 저장하고, 다시 열 때 실패로 표시한다.

스트림이 멈추거나 오류로 끝난 턴은 종전에는 저장되지 않아 새로고침하면
사용자 질문까지 사라졌다. 이제 실패 턴도 사용자 메시지와 함께 저장한다.
답이 없을 자리의 문장은 원인 구분 문구 자체이며, 대화 상세 읽기는 그
문장을 실패 턴으로 표시한다. 성공한 답변으로는 실패 턴의 답변 자리를
바꿔 채우므로, 다시 시도가 성공해도 같은 질문이 두 번 남지 않는다.
"""
from __future__ import annotations

import asyncio
import inspect
import logging

from starlette.background import BackgroundTask

from .chat_attachment_links import keep_saved_turn
from .harness_tool_rules import strip_turn_status_footer
from .history_constants import PRODUCT_SCOPE_CHAT, _require_product_scope
from .history_ids import _message_reference, validate_conversation_id
from .history_sources import dump_assistant_sources
from .history_text import _bounded_text, _now_iso
from .swallowed_failure_log import log_swallowed_failure
from .turn_save_recovery import (
    REFUSAL_CODES, finish_save, same_question, save_with_one_retry, unfinished_conversation,
)

_LOG = logging.getLogger(__name__)

# #9781: 부분 답 저장의 shield 대기 상한(초). DB가 멈추면 서비스 종료가 이만큼만 늦어진다.
SAVE_WAIT_CAP_SECONDS = 10  # tier-limit-keep: 4 부분 답 저장 대기 상한(초) #9781

COPY_STALLED = "모델 응답이 멈췄습니다. 다시 시도해 주세요."
COPY_LATE = "응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요."
COPY_MODEL_GONE = "선택한 모델이 없어 등급 기본 모델로 바꿨습니다. 다시 시도해 주세요."
COPY_GENERIC = "답변을 불러오지 못했습니다. 다시 시도해 주세요."
# #9673: 답을 받는 도중 연결이 끊긴 턴. 브라우저가 떠난 경우와 중지 버튼을
# 누른 경우를 서버는 구분할 수 없으므로 두 경우 모두에 맞는 문장으로 남긴다.
COPY_INTERRUPTED = "답변을 끝까지 받지 못했습니다. 다시 시도해 주세요."

_CATEGORIES: dict[str, str] = {
    COPY_STALLED: "model_stalled",
    COPY_LATE: "response_late",
    COPY_MODEL_GONE: "model_unavailable",
    COPY_GENERIC: "failed",
    COPY_INTERRUPTED: "interrupted",
}

FAILED_CONTENTS: tuple[str, ...] = tuple(_CATEGORIES)

#: #10034: a completed answer or failed turn could not be stored. The browser
#: shows the localized sentence only when the note actually rides the response.
SAVE_FAILED_NOTICE_TEXTS = {
    "ko": "이 답은 저장되지 않았습니다. 복사해 두세요.",
    "en": "This answer was not saved. Please copy it.",
}


def save_failed_notice_fields(*, language: str | None = None, request=None) -> dict[str, str]:
    """Return the notice fields for the request's Korean/English locale."""
    if language not in SAVE_FAILED_NOTICE_TEXTS:
        if request is not None:
            from .pc_dispatch_wait_window import request_language

            language = request_language(request)
        else:
            language = "ko"
    if language not in SAVE_FAILED_NOTICE_TEXTS:
        language = "ko"
    return {"save_notice": SAVE_FAILED_NOTICE_TEXTS[language]}


async def fail_turn(guard, code: str, *, started: bool, partial: str = "") -> None:
    """코드에 맞는 실패로 턴을 남긴다. 답을 만들기 전에 돌려보낸 요청은 남기지 않는다."""
    if code in REFUSAL_CODES and not partial.strip():
        guard.settled = True
        return
    await guard.fail(failure_copy_for(code, started=started)[1], partial=partial)


async def failed_stream_turn_payload(
    guard, code: str, *, started: bool, answer_parts: list[str], message=None,
) -> dict:
    """Build one failed-turn SSE error payload after saving the failed turn."""
    frame_code, copy, use_copy = failure_copy_for(code, started=started)
    await fail_turn(
        guard, code, started=started, partial=strip_turn_status_footer("".join(answer_parts)))
    payload = {
        "error": {
            "code": frame_code,
            "message": copy if use_copy or message is None else message,
        },
    }
    payload.update(guard.failure_fields)
    return payload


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
    failure_sink: dict[str, bool] | None = None,
) -> str | None:
    """실패 턴 1건을 저장한다. 저장 실패는 흐름 오류를 가리지 않는다.

    자동 재시도(#9643)가 같은 턴을 한 번 더 보내 실패해도 마지막 교환이
    이미 같은 질문의 실패 턴이면 중복으로 저장하지 않는다.
    #10034: 저장 예외는 기록하고 한 번 다시 시도한다. 두 번 실패하면
    failure_sink에 표시해 호출자가 사용자 안내를 실을 수 있게 한다.
    """
    if store is None or not uid or not user_text:
        return None
    if not conversation_id:
        conversation_id = await unfinished_conversation(store, uid, user_text, project_id)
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
            and _row_is_unfinished(last)
            and previous.get("role") == "user"
            and same_question(previous.get("content"), user_text)
        ):
            if last.get("status") != "partial" and last.get("content") != copy:
                # 이번에 실패한 까닭으로 안내를 바꾼다. 받아 둔 일부 답은 그대로 둔다.
                await _refresh_last_partial(store, conversation_id, copy)
            return conversation_id
    saved_id = None
    for attempt in range(2):
        try:
            if project_id is None:
                saved_id = await store.append_exchange(
                    uid, conversation_id, user_text, copy,
                    product_scope=PRODUCT_SCOPE_CHAT,
                )
            else:
                saved_id = await store.append_exchange(
                    uid, conversation_id, user_text, copy,
                    project_id=project_id, product_scope=PRODUCT_SCOPE_CHAT,
                )
        except Exception as exc:
            if attempt == 1:
                log_swallowed_failure(
                    _LOG, event="chat_failed_turn",
                    stage="save_failed_exchange", exc=exc)
                if failure_sink is not None:
                    failure_sink["failed"] = True
                return None
            continue
        break
    await _mark_last_assistant_status(store, saved_id, "failed")
    return saved_id


def _row_is_unfinished(message: dict) -> bool:
    """#9591: 상태 칸(신규) 또는 예전 행의 실패 문구(레거시)로 미완성 턴을 판정."""
    return (
        message.get("status") in ("failed", "partial")
        or message.get("content") in _CATEGORIES
    )


async def _refresh_last_partial(store, conversation_id, partial_text: str) -> bool:
    """#9591 2단계: 마지막 부분 답 행의 본문을 늘어난 일부 답으로 바꾼다.

    상태 칸이 없는 DB에서는 본문만 바꾸고, 실패 문구 대조가 계속 권위이다(#9849).
    #10034: 한 번 다시 시도하고, 끝내 실패하면 기록하고 False를 돌려준다.
    """
    if store is None or not conversation_id:
        return False
    for attempt in range(2):
        try:
            row = await store._first(
                "SELECT id FROM messages WHERE conversation_id=? AND role='assistant' "
                "ORDER BY sequence_number DESC LIMIT 1",
                conversation_id,
            )
            if row:
                await store._run(
                    "UPDATE messages SET content=? WHERE id=? AND conversation_id=?",
                    partial_text, str(row.get("id", "")), conversation_id,
                )
            return True
        except Exception as exc:
            if attempt == 1:
                log_swallowed_failure(
                    _LOG, event="chat_failed_turn", stage="refresh_last_partial", exc=exc)
    return False


async def _mark_last_assistant_status(store, conversation_id, status: str) -> bool:
    """방금 저장된 마지막 assistant 행에 상태를 찍는다.

    상태 칸이 아직 없는 DB(마이그레이션 전)에서는 실패 문구 대조가 계속
    권위이므로 조용히 지나간다. #10034: 한 번 다시 시도하고, 끝내 실패하면
    기록하고 False를 돌려준다.
    """
    if store is None or not conversation_id:
        return False
    for attempt in range(2):
        try:
            row = await store._first(
                "SELECT id FROM messages WHERE conversation_id=? AND role='assistant' "
                "ORDER BY sequence_number DESC LIMIT 1",
                conversation_id,
            )
            if row:
                await store._run(
                    "UPDATE messages SET status=? WHERE id=? AND conversation_id=?",
                    status, str(row.get("id", "")), conversation_id,
                )
            return True
        except Exception as exc:
            if attempt == 1:
                log_swallowed_failure(
                    _LOG, event="chat_failed_turn", stage="mark_last_assistant_status", exc=exc)
    return False


def continuation_capable(store) -> bool:
    """#9591 2단계: 이어서 받기를 줄 수 있는지 저장소 능력으로 본다.

    능력 확인은 #9849와 같은 방식으로 한다. 부분 답 저장을 받는 저장소만
    이어 쓰기 완성본으로 같은 턴을 교체할 수 있다.
    """
    append = getattr(store, "append_exchange", None) if store is not None else None
    return append is not None and _accepts_assistant_partial(append)


def continuation_turn(messages: object) -> tuple[str, str] | None:
    """이어 받기 가능한 마지막 질문과 부분 답을 돌려준다."""
    if not isinstance(messages, list) or len(messages) < 2:
        return None
    previous, last = messages[-2:]
    if (
        not isinstance(last, dict) or not isinstance(previous, dict)
        or last.get("role") != "assistant" or last.get("status") != "partial"
        or previous.get("role") != "user"
    ):
        return None
    question = str(previous.get("content") or "")
    partial_text = strip_turn_status_footer(str(last.get("content") or ""))
    if not question.strip() or not partial_text.strip():
        return None
    return question, partial_text


def continuation_tail(text: object) -> str:
    """#9591 2단계: 이어 쓰기 요청에 실을 일부 답의 끝(4,096자 이내)."""
    from padiem_ai_core.b14_execution import MAX_CONTINUATION_CHARS

    value = str(text or "")
    if len(value) > MAX_CONTINUATION_CHARS:
        return value[-MAX_CONTINUATION_CHARS:]
    return value


def _accepts_assistant_sources(append) -> bool:
    """저장소의 append_exchange가 assistant_sources 인자를 받는지 본다.

    받지 못하는 저장소에 넘기면 TypeError가 저장 실패로 삼켜지므로
    (_accepts_assistant_partial와 같은 이유), 호출 전에 능력을 확인한다.
    """
    try:
        parameters = inspect.signature(append).parameters
    except (TypeError, ValueError):
        return False
    if "assistant_sources" in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


async def append_exchange_with_sources(store, *args, sources=None, **kwargs):
    """출처를 받을 수 있는 저장소에만 실어 append_exchange를 호출한다."""
    if sources and _accepts_assistant_sources(store.append_exchange):
        kwargs["assistant_sources"] = sources
    return await store.append_exchange(*args, **kwargs)


def _accepts_assistant_partial(append) -> bool:
    """저장소의 append_exchange가 assistant_partial 인자를 받는지 본다.

    받지 못하는 저장소에 그 인자를 넘기면 TypeError가 저장 실패로 삼켜져
    부분 답이 실패 문구로 바뀌므로(#9834 회귀), 호출 전에 능력을 확인한다.
    """
    try:
        parameters = inspect.signature(append).parameters
    except (TypeError, ValueError):
        return False
    if "assistant_partial" in parameters:
        return True
    for parameter in parameters.values():
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            return True
    return False


async def save_partial_exchange(
    store, uid, conversation_id, user_text, partial_text, *, project_id=None,
    sources=None, failure_sink: dict[str, bool] | None = None,
) -> str | None:
    """#9591 1단계: 도중 끊긴 답을 받은 내용 그대로 상태 partial로 저장한다."""
    if store is None or not uid or not user_text or not str(partial_text or "").strip():
        return None
    if not conversation_id:
        conversation_id = await unfinished_conversation(store, uid, user_text, project_id)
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
            and _row_is_unfinished(last)
            and previous.get("role") == "user"
            and same_question(previous.get("content"), user_text)
        ):
            # #9591 2단계: 이어 받기가 다시 끊기면 늘어난 일부 답으로 갱신한다.
            landed = True
            if str(last.get("content", "")) != str(partial_text):
                # The older partial stays partial; tell the caller the newer
                # text did not land so the screen can carry the save notice.
                landed = await _refresh_last_partial(store, conversation_id, partial_text)
            if landed and last.get("status") != "partial":
                # 다시 보낸 질문의 답이 잘렸다: 실패 자리가 이어 받을 수 있는 일부 답이 된다.
                landed = await _mark_last_assistant_status(store, conversation_id, "partial")
                if not landed:
                    # 새로 넣을 때와 같다: 상태를 못 적은 일부 답은 완성된 답으로 읽히지 않게 한다.
                    await _refresh_last_partial(store, conversation_id, COPY_INTERRUPTED)
            if not landed and failure_sink is not None:
                failure_sink["failed"] = True
            return conversation_id
    # #9673: orchestration 경로는 근거를 스트림 전에 아므로 부분 답에도 출처를 싣는다.
    insert_kwargs: dict = {}
    if _accepts_assistant_partial(store.append_exchange):
        # Store the status in the same insert so no reader or concurrent turn
        # can mistake these bytes for a complete answer.
        insert_kwargs["assistant_partial"] = True
    if sources and _accepts_assistant_sources(store.append_exchange):
        insert_kwargs["assistant_sources"] = sources
    try:
        saved_id = await store.append_exchange(
            uid, conversation_id, user_text, partial_text,
            project_id=project_id, product_scope=PRODUCT_SCOPE_CHAT, **insert_kwargs,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="chat_failed_turn", stage="save_partial_exchange", exc=exc)
        if failure_sink is not None:
            failure_sink["failed"] = True
        return None
    if "assistant_partial" not in insert_kwargs:
        # 종전 두 단계 저장: 먼저 넣고 상태를 찍는다.
        if not await _mark_last_assistant_status(store, saved_id, "partial"):
            # The row was inserted as complete. Replace the cut-off text with
            # the failure copy so a reader can never present it as a complete
            # answer when the status column could not be written.
            await _refresh_last_partial(store, saved_id, COPY_INTERRUPTED)
            if failure_sink is not None:
                failure_sink["failed"] = True
    return saved_id


class TurnSaveGuard:
    """#9673: 한 턴의 저장 결과를 추적해, 결과가 정해지기 전에 끊긴 턴도 남긴다.

    성공 답 저장·실패 프레임·PC 레인 중 하나로 턴이 정해지면 settled 가 켜진다.
    정해지기 전에 응답 생성기가 취소(CancelledError)되거나 닫히면(GeneratorExit)
    질문과 함께, 받은 답이 있으면 부분 답을, 없으면 실패 표시를 저장한다.
    새 태스크도 전역 상태도 두지 않는다.

    * 운영 런타임은 브라우저가 떠나면 응답 생성기만이 아니라 앱 작업 자체를
      취소한다. background 만 맡기면 그 취소에 함께 죽어 아무것도 남지 않으므로,
      저장은 취소가 전달되는 그 자리에서 shield 로 끝까지 수행하고 background 는
      남은 경우를 위한 안전망으로 둔다.
    * 같은 턴의 실패가 이미 저장돼 있으면 save_failed_exchange 가 중복을 막는다.
    """

    def __init__(self, store, uid, conversation_id, user_text, project_id=None,
                 assistant_sources=None, attachments=None, notice_language=None) -> None:
        self.store = store
        # #10018: 저장한 턴(성공·실패·부분 답)의 첨부를 그 대화에 잇는다.
        self.attachments = attachments
        self.uid = uid
        self.conversation_id = conversation_id
        self.user_text = user_text
        self.project_id = project_id
        self.assistant_sources = assistant_sources
        self.notice_language = notice_language
        self.save_notice_fields: dict[str, str] = {}
        self.attachment_fields: dict[str, str] = {}
        #: 실패를 남긴 대화. 오류 응답에 실어 다시 보낸 질문이 같은 대화로 온다.
        self.kept_conversation_id: str | None = None
        self.settled = False
        self._partial = ""
        self._interrupted = False
        self._saved = False

    @property
    def failure_fields(self) -> dict[str, str]:
        """오류 응답에 덧붙일 것: 질문이 남은 대화와 저장 실패 안내."""
        fields = {**self.attachment_fields, **self.save_notice_fields}
        if self.kept_conversation_id:
            fields["conversation_id"] = self.kept_conversation_id
        return fields

    async def fail(self, copy: str, partial: str = "") -> str | None:
        """실패를 남긴다. 남기는 도중 끊겨도 저장은 끝까지 하고 취소를 올린다."""
        return await finish_save(self._save_failure(copy, partial))

    async def _save_failure(self, copy: str, partial: str) -> str | None:
        self.save_notice_fields = {}
        saved = None
        partial_failure: dict[str, bool] = {}
        if partial and str(partial).strip():
            saved = await save_partial_exchange(
                self.store, self.uid, self.conversation_id, self.user_text, partial,
                project_id=self.project_id, sources=self.assistant_sources,
                failure_sink=partial_failure,
            )
        if saved is None:
            failure: dict[str, bool] = {}
            saved = await save_failed_exchange(
                self.store, self.uid, self.conversation_id, self.user_text, copy,
                project_id=self.project_id, failure_sink=failure,
            )
            if failure.get("failed") or partial_failure.get("failed"):
                self.save_notice_fields = save_failed_notice_fields(
                    language=self.notice_language,
                )
        elif partial_failure.get("failed"):
            self.save_notice_fields = save_failed_notice_fields(
                language=self.notice_language,
            )
        self.settled = True
        self.kept_conversation_id = saved
        await keep_saved_turn(self.attachment_fields, self.store, saved, self.attachments)
        return saved

    async def success(self, answer: str, assistant_sources=None, *, retry: bool = False) -> str | None:
        """성공 답을 저장한다. 저장 도중 끊겨도 저장은 끝까지 하고 취소를 올린다.

        ``retry``면 저장이 실패했을 때 한 번 더 한다(채팅 길).
        """
        self.settled = True
        return await finish_save(self._save_success(answer, assistant_sources, retry))

    async def _save_success(self, answer: str, assistant_sources, retry: bool) -> str | None:
        """저장 작업 자체가 취소되면 턴은 아직 정해지지 않은 것으로 둔다."""
        async def save(**named) -> str | None:
            return await save_success_exchange(
                self.store, self.uid, self.conversation_id, self.user_text, answer,
                project_id=self.project_id, assistant_sources=assistant_sources, **named,
            )

        try:
            saved = await (save_with_one_retry(self.store, self.uid, save) if retry else save())
        except asyncio.CancelledError:
            self.settled = False
            raise
        await keep_saved_turn(self.attachment_fields, self.store, saved, self.attachments)
        return saved

    async def interrupt(self, exc: BaseException, partial: str = "") -> None:
        """응답 생성기가 취소되거나 닫힐 때 부른다. 정해진 턴이면 아무것도 하지 않는다."""
        if partial:
            self._partial = partial
        if self.settled:
            return
        self._interrupted = True
        await self._save_shielded()

    async def _save_shielded(self) -> None:
        """취소가 반복해 전달돼도 저장 작업이 끝날 때까지 기다린다.

        #9781: 대기는 SAVE_WAIT_CAP_SECONDS를 넘기지 않는다. 상한을 넘기면
        저장 작업은 취소하지 않고 그대로 둔 채 경고 한 줄만 남기고 돌아간다.
        원래 취소를 다시 올리는 흐름은 호출부 그대로다.
        """
        try:
            task = asyncio.ensure_future(self.save_interrupted())
        except RuntimeError:
            await self.save_interrupted()
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SAVE_WAIT_CAP_SECONDS
        while not task.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                _LOG.warning("부분 답 저장 대기가 상한을 넘어 돌아갑니다")
                return
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
            except asyncio.TimeoutError:
                _LOG.warning("부분 답 저장 대기가 상한을 넘어 돌아갑니다")
                return
            except asyncio.CancelledError:
                continue

    async def save_interrupted(self) -> None:
        if not self._interrupted or self._saved or self.settled:
            return
        self._saved = True
        await self.fail(COPY_INTERRUPTED, self._partial)

    def background(self) -> BackgroundTask:
        """취소 범위가 끝난 뒤 요청 작업 안에서 끊긴 턴을 저장한다(정해진 턴은 그냥 지나간다)."""
        return BackgroundTask(self.save_interrupted)


async def _replace_failed_last(
    store, uid, conversation_id, user_text, answer, *, project_id=None, assistant_sources=None,
    assistant_message_id: str | None = None,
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
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="chat_failed_turn", stage="replace_failed_last_bounded_text", exc=exc)
        return False
    rows = await store._all(
        "SELECT * FROM messages WHERE conversation_id=? "
        "ORDER BY sequence_number DESC LIMIT 2",
        cid,
    )
    if len(rows) != 2:
        return False
    last, previous = rows[0], rows[1]
    if str(last.get("role", "")) != "assistant" or str(previous.get("role", "")) != "user":
        return False
    if str(last.get("content", "")) not in FAILED_CONTENTS and str(last.get("status") or "") not in ("failed", "partial"):
        return False
    if str(previous.get("content", "")) != user_content:
        return False
    answer_id = str(last.get("id", ""))
    # 실행 기록이 답을 찾는 이름(#5015)이 있으면 같은 문장에서 행의 이름도 바꾼다.
    new_id = _message_reference(assistant_message_id) if assistant_message_id else answer_id
    await store._put_full_message(
        cid, new_id, answer.strip(), preview_limit=message_chars,
    )
    try:
        await store._run(
            "UPDATE messages SET id=?, content=?, status='complete', sources=? WHERE id=? AND conversation_id=?",
            new_id, assistant_content, dump_assistant_sources(assistant_sources), answer_id, cid,
        )
    except Exception:
        try:
            # 출처 칸이 없는 DB에서는 상태까지만 바꾼다.
            await store._run(
                "UPDATE messages SET id=?, content=?, status='complete' WHERE id=? AND conversation_id=?",
                new_id, assistant_content, answer_id, cid,
            )
        except Exception:
            # 상태 칸이 없는 DB에서는 내용만 바꾼다(레거시 문구 판정이 계속 권위).
            await store._run(
                "UPDATE messages SET id=?, content=? WHERE id=? AND conversation_id=?",
                new_id, assistant_content, answer_id, cid,
            )
    await store._run(
        "UPDATE conversations SET updated_at=? WHERE id=? AND user_id=?",
        _now_iso(), cid, uid,
    )
    return True


async def replace_unfinished_turn(
    store, uid, conversation_id, user_text, answer, *, project_id=None, assistant_sources=None,
    assistant_message_id: str | None = None,
) -> str | None:
    """같은 질문이 답을 못 받고 남아 있으면 그 자리를 답으로 바꾸고 대화를 돌려준다.

    대화를 모르고 온 질문도 같은 규칙으로 찾는다. 바꿀 자리가 없으면 None이다.
    """
    if not conversation_id:
        conversation_id = await unfinished_conversation(store, uid, user_text, project_id)
    if not conversation_id:
        return None
    try:
        replaced = await _replace_failed_last(
            store, uid, conversation_id, user_text, answer, project_id=project_id,
            assistant_sources=assistant_sources, assistant_message_id=assistant_message_id,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="chat_failed_turn", stage="replace_unfinished_turn", exc=exc)
        return None
    return conversation_id if replaced else None


async def save_success_exchange(
    store, uid, conversation_id, user_text, answer, *, project_id=None, assistant_sources=None,
    assistant_message_id: str | None = None,
) -> str | None:
    """성공 답변을 저장한다. 바로 앞 실패 턴이 있으면 그 자리를 바꾼다.

    실패 턴 교체가 소유권 등에서 맞지 않으면 종전처럼 새 교환으로 저장한다
    (소유권 오류는 기존 계약대로 호출자에게 올린다).
    """
    replaced = await replace_unfinished_turn(
        store, uid, conversation_id, user_text, answer, project_id=project_id,
        assistant_sources=assistant_sources, assistant_message_id=assistant_message_id,
    )
    if replaced:
        return replaced
    named = {} if assistant_message_id is None else {"assistant_message_id": assistant_message_id}
    if project_id is None:
        return await append_exchange_with_sources(
            store, uid, conversation_id, user_text, answer,
            sources=assistant_sources, product_scope=PRODUCT_SCOPE_CHAT, **named,
        )
    return await append_exchange_with_sources(
        store, uid, conversation_id, user_text, answer,
        sources=assistant_sources, project_id=project_id, product_scope=PRODUCT_SCOPE_CHAT, **named,
    )


def annotate_failed_messages(conversation: dict, *, continuable: bool = False) -> dict:
    """대화 상세의 실패 문구 답변에 failed/error_code 표시를 붙인다."""
    messages = conversation.get("messages")
    if not isinstance(messages, list):
        return conversation
    eligible = continuable and continuation_turn(messages) is not None
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        if message.get("status") == "partial":
            message["partial"] = True
            if eligible and index == len(messages) - 1:
                message["continuable"] = True
            continue
        category = _CATEGORIES.get(message.get("content"))
        if category is not None or message.get("status") == "failed":
            message["failed"] = True
            message["error_code"] = category or "failed"
    return conversation
