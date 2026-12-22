"""계정 id 해석기 — 입양 화면이 필요한 한 가지 기능만 연다.

계정 표(users)는 Chat DB 에 있어서 큐를 쓰는 운영에서도 이 조회만은 Chat DB 저장소가
답한다. 그 저장소를 통째로 건네면 같은 객체로 Chat DB 의 빈 PC 연결 표까지 부를 수
있으므로, ``resolve_account_ref`` 하나만 가진 객체를 건넨다. 결과와 예외는 저장소의
것을 그대로 돌려준다(모르는 계정은 None, 잘못된 입력은 저장소의 거절).
"""
from __future__ import annotations

from typing import Any


class AccountRefResolver:
    """``resolve_account_ref`` 만 있는 좁은 객체. 저장소 자체는 들고 있지 않는다."""

    __slots__ = ("__resolve",)

    def __init__(self, store: Any):
        self.__resolve = store.resolve_account_ref

    async def resolve_account_ref(self, *, target: str) -> str | None:
        return await self.__resolve(target=target)


__all__ = ["AccountRefResolver"]
