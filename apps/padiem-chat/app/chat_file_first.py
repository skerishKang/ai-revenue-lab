"""이 대화에 읽을 수 있는 파일이 있으면, 웹 검색과 PC 도구를 미리 정하는 자리가 그것을 알게 한다.

모델이 답하기 전에 서버가 질문의 글자만 보고 웹 검색을 하거나 PC 도구를 꼭 부르게 하던 것이, 붙인 파일에 대한
질문도 웹과 PC로 보냈다. 파일이 있으면 그 추측을 거두고, 파일 본문을 함께 받은 모델이 정한다. 회원이 웹에서 찾아
달라고 하거나 PC에서 할 일을 시킨 때는 그대로 둔다. 모델을 더 부르지 않고, 파일이 없는 대화는 아무것도 바뀌지 않는다.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from padiem_ai_core.search_decision import SearchDecision, SearchDisposition

from .chat_attachment_followup import followup_context
from .documents import DocumentAttachment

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
    """이 검색을 하지 않고 파일로 먼저 답하는가.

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


__all__ = ["cites_web", "file_at_hand", "file_before_search", "pc_tool_choice"]
