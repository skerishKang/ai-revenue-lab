"""답하기 전 준비 단계에서 회원의 연결된 PC 목록을 한 질문에 한 번만 읽는다.

목록은 다른 서버에 있어, 준비하는 자리마다 읽으면 PC와 관계없는 질문도 그만큼 늦어진다. 실행에 들어가면 읽어 둔
것을 버리고 그때부터는 매번 새로 읽는다. 준비하는 사이에 연결이 끊긴 PC에서 실행하지 않기 위해서다.
"""
from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

_KEPT = "_padiem_pc_links_while_preparing"
_STARTED = "_padiem_pc_work_started"


def begin_preparing(request: Any) -> None:
    """이 요청이 준비 단계에 들어간다. 실행을 시작한 요청은 다시 돌아오지 않는다."""
    if getattr(request, _KEPT, None) is None and not getattr(request, _STARTED, False):
        setattr(request, _KEPT, {})


def stop_preparing(request: Any) -> None:
    """실행을 시작한다. 이 뒤로는 언제나 새로 읽는다. 준비할 때 본 PC의 상태도 다시 쓰지 않는다."""
    if getattr(request, _KEPT, None) is not None:
        setattr(request, "_padiem_pc_work_context_reads", None)
        setattr(request, _KEPT, None)
        setattr(request, _STARTED, True)


async def read_links(request: Any, reader: Callable[..., Any], owner_id: str) -> Any:
    """``reader``가 주는 목록. 준비 단계이면 처음 읽은 것을 쓴다. 읽지 못한 것은 남겨 두지 않는다."""
    kept = getattr(request, _KEPT, None)
    if kept is not None and owner_id in kept:
        return list(kept[owner_id])
    links = reader(user_id=owner_id)
    if inspect.isawaitable(links):
        links = await links
    if kept is not None and isinstance(links, list):
        kept[owner_id] = links
        return list(links)
    return links


__all__ = ["begin_preparing", "read_links", "stop_preparing"]
