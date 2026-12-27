"""회원의 말에 적힌 PC 이름을 이 회원의 연결된 PC에서만 찾는다.

파일 자리와 따옴표 안의 글자는 이름으로 보지 않는다. 다른 낱말의 일부도 이름이 아니다. 비슷한 이름을 짐작해
고르지 않는다. 이름은 어느 PC인지만 정하고 권한은 주지 않는다.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from padiem_ai_core.search_decision import NOUN_PARTICLES

_QUOTED = re.compile(r"`[^`]*`|\"[^\"\n]*\"|“[^”]*”|‘[^’]*’")
#: 드라이브나 빗금, 확장자가 있는 덩어리. 폴더와 파일의 이름이다.
_PLACE = re.compile(r"\S*[\\/]\S*|\S+\.[a-z0-9]{1,12}(?![a-z0-9])", re.IGNORECASE)
_HANGUL = "가-힣"
_PARTICLES = "|".join(NOUN_PARTICLES)


def _said(token: str, words: str) -> bool:
    left = rf"(?<![\w{_HANGUL}-])"
    # 한글로 끝난 이름 뒤에 한글이 붙어 있으면 조사일 때만 이름이다. "집에서"는 이름이고 "집계"는 아니다.
    right = (rf"(?:{_PARTICLES})*(?![{_HANGUL}])" if re.search(rf"[{_HANGUL}]$", token) else r"(?![a-z0-9_-])")
    return re.search(left + re.escape(token) + right, words) is not None


def pcs_in_words(text: Any, links: Any) -> tuple[list[str], list[str]]:
    """(이름이 분명히 적힌 PC들, 이름이 다른 낱말에 섞인 PC들). 파일 자리에 적힌 글자는 어느 쪽도 아니다."""
    from .pc_device_pairing_store import name_tokens

    if not isinstance(text, str) or not isinstance(links, (list, tuple)):
        return [], []
    # 이름 자체에 따옴표를 친 것은 이름이다. 그 밖의 따옴표 안은 자료다.
    names = {token for link in links if isinstance(link, Mapping) for token in name_tokens(link.get("label"))}
    plain = _QUOTED.sub(lambda found: found[0][1:-1] if _key(found[0][1:-1]) in names else " ", text)  # tier-limit-keep: 1 이름에 친 따옴표를 벗기는 자리, 사용량 상한 아님
    words = _key(_PLACE.sub(lambda found: found[0] if _key(found[0]) in names else " ", plain))
    clear: list[str] = []
    near: list[str] = []
    for link in links:
        node = link.get("mesh_node_id") if isinstance(link, Mapping) else None
        if not isinstance(node, str) or not node or node in clear:
            continue
        tokens = name_tokens(link.get("label"))
        if any(_said(token, words) for token in tokens):
            clear.append(node)
        elif any(token in words for token in tokens):
            near.append(node)
    return clear, [node for node in near if node not in clear]


def unclear(clear: list[str], near: list[str]) -> bool:
    """이름을 적기는 했지만 어느 PC인지 하나로 정해지지 않는가."""
    return len(clear) > 1 or (not clear and bool(near))  # tier-limit-keep: 1 PC가 둘 이상과 맞으면 묻는 조건, 사용량 상한 아님


def _key(value: str) -> str:
    return " ".join(value.casefold().split())


__all__ = ["pcs_in_words", "unclear"]
