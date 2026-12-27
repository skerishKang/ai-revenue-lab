"""이 대화에 읽을 수 있는 파일이 있으면, 웹 검색과 PC 도구를 서버가 글자로 미리 정하지 않고 모델이 정한다.

모델이 답하기 전에 서버가 질문의 글자만 보고 웹 검색을 하거나 PC 도구를 꼭 부르게 하던 것이, 붙인 파일에 대한
질문도 웹과 PC로 보냈다. 파일이 있으면 본문을 함께 받은 모델에게 웹 검색을 도구로 건넨다. 파일이 없는 대화에서도
서버 규칙이 먼저 검색하지 않는 차례에는 같은 도구를 건넨다. 모델이 부르면 서버가 하던 검색을 그대로 한 번 하고,
그 근거로 한 번 더 물어 답한다. 회원이 찾아 달라고 하거나 PC에서 할 일을 시킨 때, 서버가 미리 검색하는 때는
그대로 둔다.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from typing import Any

from padiem_ai_core.search_decision import SearchDecision, SearchDisposition
from padiem_ai_core.tool_channel import ToolDefinition

from .auto_grounding import EXPLICIT_SEARCH
from .chat_attachment_followup import followup_context
from .documents import DocumentAttachment
from .grounding import GroundingError, grounding_fallback_fields
from .history_constants import SEARCH_EVIDENCE_MARKER

#: 검색어를 받지 않는다. 서버는 전처럼 회원의 질문 그대로 찾으므로, 파일의 글이 검색하는 곳으로 나가지 않는다.
WEB_SEARCH_TOOL = ToolDefinition(
    name="web_search",
    description=(
        "Search the public web with the user's latest question. Call it when a good answer needs current outside "
        "facts or a real-world place recommendation, such as weather, prices, places, schedules or news. Do not "
        "call it for greetings, translation, writing, calculation, or a question an attached file already answers."
    ),
)
#: 도구를 건넬 수 없는 길에서 추측으로 하던 검색을 거둔 때에만 함께 간다.
NOT_SEARCHED_NOTE = (
    "[웹 검색] 이번 차례에는 웹에서 찾지 않았습니다. 파일에 없는 바깥 사실을 답할 때는 웹에서 확인하지 않았다고 "
    "밝히고, 웹에서 찾아 달라고 하면 찾을 수 있다고 알려 주세요."
)
SEARCH_USED_NOTE = (
    "[이전 검색] 표시된 앞선 답변은 검색으로 찾은 근거 자료를 사용해 작성했습니다. "
    "앞선 답변에서 검색하지 않았다고 말하지 마세요. 같은 근거를 다시 볼 수 없으면 필요할 때 새로 찾거나 출처를 확인하세요."
)

def search_history_note(messages: list) -> str | None:
    """Let the next turn know a prior answer came from a search, even without the evidence attached."""
    for message in messages:
        if (isinstance(message, dict) and message.get("role") == "assistant"
                and isinstance(message.get("content"), str)
                and SEARCH_EVIDENCE_MARKER in message["content"]):
            return SEARCH_USED_NOTE
    return None

_CITED = re.compile(r"\[\s*(\d+(?:\s*,\s*\d+)*)\s*\]")


async def file_at_hand(
    request: Any, uid: str | None, cid: str | None, project_id: str | None,
    messages: list, context: str | None, attachments: Sequence[Any] = (),
) -> bool:
    """이번 답에 본문까지 실릴 파일이 있는가. 꼭 알아야 하는 차례에만 묻고, 한 차례에 한 번만 읽는다."""
    known = getattr(request.state, "file_at_hand", None)
    if known is None:
        known = any(isinstance(item, DocumentAttachment) for item in attachments) or bool(
            (await followup_context(request, uid, cid, project_id, messages, context, attachments)).retry_ids)
        request.state.file_at_hand = known
    return known


async def file_before_search(
    request: Any, uid: str | None, decision: SearchDecision | None, messages: list, context: str | None,
    *, pressed: bool, scope: tuple[str | None, str | None] | None = None, attachments: Sequence[Any] = (),
) -> bool:
    """모델에게 검색을 맡길 수 없는 길에서, 이 검색을 하지 않고 파일로 먼저 답하는가.

    ``should_search``는 바깥 사실일지도 모른다는 추측이라 거둔다. 찾아 달라는 말과 날씨·시세처럼 지금의 사실을 묻는
    말(``must_search``)은 그대로 찾고, 답이 쓰지 않은 출처만 뒤에서 뗀다(``cites_web``).
    """
    if pressed or decision is None or not decision.requires_search:
        return False
    cid, project_id = scope or getattr(request.state, "attachment_followup_scope", (None, None))
    at_hand = await file_at_hand(request, uid, cid, project_id, messages, context, attachments)
    return at_hand and decision.disposition is SearchDisposition.SHOULD_SEARCH


async def pc_tool_choice(
    request: Any, uid: str | None, messages: list, context: str | None, user_text: str, choice: str,
) -> str:
    """"파일"이라는 말만으로 PC 도구를 꼭 부르게 하지 않는다. PC를 가리킨 말과 PC 질문의 "네"는 그대로 둔다."""
    from .chat_pc_note import pc_request_requires_pc
    from .pc_command_confirmation import is_affirmative_reply

    if choice != "required" or is_affirmative_reply(user_text) or pc_request_requires_pc(user_text):
        return choice
    cid, project_id = getattr(request.state, "attachment_followup_scope", (None, None))
    return "auto" if await file_at_hand(request, uid, cid, project_id, messages, context) else choice


def cites_web(request: Any, answer: str, evidence: Any, *, pressed: bool) -> bool:
    """찾은 웹 근거를 답과 함께 보일 것인가. 파일이 있는 대화에서는 답이 출처 번호를 단 때만이다."""
    if pressed or getattr(request.state, "file_at_hand", None) is not True:
        return True
    numbers = {int(number) for group in _CITED.findall(answer) for number in group.split(",")}
    return any(1 <= number <= len(evidence or ()) for number in numbers)


class ModelSearch:
    """모델이 부를 수 있는 웹 검색. 한 차례에 한 번이고, 찾는 일은 서버가 미리 찾을 때와 같은 함수가 한다."""

    def __init__(self, service: Any, messages: list, *, skill: Any) -> None:
        self._service, self._messages, self._skill = service, messages, skill
        self.prepared: Any = None
        self.notice: dict[str, Any] = {}
        #: 출처를 찾은 때 불린다. 부르는 쪽이 저장과 기록에 쓴다.
        self.found: Callable[[Any], None] = lambda plan: None

    async def _run(self, context: str | None) -> str | None:
        try:
            plan = await self._service.prepare(
                self._messages, skill=self._skill, additional_system_context=context, explicit_search=True)
        except GroundingError as exc:
            self.notice = grounding_fallback_fields(exc)
            return context
        if plan.prepared is None:
            self.notice = grounding_fallback_fields(plan.error) if plan.error is not None else {}
            return context
        self.prepared = plan.prepared
        self.found(plan)
        return plan.prepared.context

    async def through(
        self, stream: AsyncIterator[Any], *, context: str | None,
        answer: Callable[[str | None], AsyncIterator[Any]], close: Callable[[Any], Awaitable[None]],
    ) -> AsyncIterator[Any]:
        """답을 그대로 흘려보내다가 모델이 검색을 부르면 찾고, 찾은 것으로 만든 답을 잇는다. 그 답에는 도구가 없다."""
        try:
            async for event in stream:
                if getattr(getattr(event, "tool_call", None), "name", None) == WEB_SEARCH_TOOL.name:
                    break
                yield event
            else:
                return
            await close(stream)
            stream = answer(await self._run(context))
            async for event in stream:
                yield event
        finally:
            await close(stream)


async def model_search(
    request: Any, uid: str | None, raw: Mapping[str, Any], service: Any, messages: list, context: str | None,
    *, skill: Any, util_scope: str | None,
) -> ModelSearch | None:
    """서버가 미리 찾지 않고 모델에게 맡길 차례면 그 검색, 아니면 None(지금까지처럼 규칙이 정한다)."""
    from .auto_grounding import latest_user_question
    from .central_model_route_runtime import chat_request_tier_context
    from .chat_pc_drive import chat_pc_route_declares_tools
    from .chat_pc_note import pc_request_requires_pc
    from .model_policy import resolve_request_model_policy

    cid, project_id = getattr(request.state, "attachment_followup_scope", (None, None))
    if not uid or raw.get("web_search") or util_scope is not None:
        return None
    at_hand = await file_at_hand(request, uid, cid, project_id, messages, context)
    if pc_request_requires_pc(latest_user_question(messages)) or not service.can_search(messages):
        return None
    decision = service.decide(messages, skill=skill, util_scope=util_scope)
    if decision.reason == EXPLICIT_SEARCH:
        return None
    if not at_hand and decision.requires_search:
        return None
    async with chat_request_tier_context(request, raw.get("tier", "free")):
        model_id = resolve_request_model_policy(messages).model_id
    if not await chat_pc_route_declares_tools(request, model_id):
        return None
    return ModelSearch(service, messages, skill=skill)


__all__ = [
    "NOT_SEARCHED_NOTE", "SEARCH_USED_NOTE", "WEB_SEARCH_TOOL", "ModelSearch", "cites_web", "file_at_hand", "file_before_search",
    "model_search", "pc_tool_choice", "search_history_note",
]
