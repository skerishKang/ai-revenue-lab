"""PC에서 무엇을 보고 싶다는 회원의 말. Chat과 엔진이 같은 낱말을 쓴다."""
from __future__ import annotations

import re

LOOK_WORD = re.compile(
    r"(목록|나열|리스트|보여|찾아|검색|열어|열람|확인|읽어|조회"
    r"|\b(list|show|open|find|search|read|display|browse|enumerate)\b)",
    re.IGNORECASE,
)

__all__ = ["LOOK_WORD"]
