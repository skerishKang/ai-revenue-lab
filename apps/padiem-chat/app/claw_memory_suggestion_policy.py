"""Conservative direct-user memory suggestion policy; never a model inference.

Only a first-person declaration from an authenticated, stored user message can
qualify. Text from an answer, a tool, an attachment or a quoted webpage is not
a source. Recognized secrets/sensitive categories are skipped, not masked into
a misleading 'safe' memory.
"""
from __future__ import annotations

import re

from padiem_ai_core.sensitive_redaction import redact_skill_text

from .approved_memory import (
    ApprovedMemoryError, MAX_MEMORY_NOTE_CHARS, canonicalize_proposal,
)
from .history_constants import CONNECTOR_REQUEST_PREFIX

_DIRECT = (
    ("preference", re.compile(
        r"^(?:저는|나는|제가)\s+.+?(?:을|를)\s+(?:좋아합니다|좋아해요|선호합니다|선호해요)[.!]?\s*$"
    )),
    ("response_style", re.compile(
        r"^(?:앞으로|다음부터)\s+.+?\s+(?:답해\s*주세요|말해\s*주세요|해\s*주세요)[.!]?\s*$"
    )),
    ("work", re.compile(
        r"^(?:저는|나는|제가)\s+.+?(?:에서|로)\s+(?:일합니다|일해요|근무합니다|근무해요)[.!]?\s*$"
    )),
    ("work", re.compile(
        r"^(?:제|저의)\s+(?:직업|업무|일)은?\s+.+?(?:입니다|이에요)[.!]?\s*$"
    )),
    ("preference", re.compile(r"^I\s+(?:prefer|like)\s+.+?[.!]?\s*$", re.I)),
    ("work", re.compile(r"^I\s+work\s+(?:as|at|in)\s+.+?[.!]?\s*$", re.I)),
    ("response_style", re.compile(r"^Please\s+(?:always\s+)?answer\s+.+?[.!]?\s*$", re.I)),
)

# The scope intentionally errs toward exclusion. This is NOT intended as
# a comprehensive classifier of all possible private information.
_PRIVATE = re.compile(
    r"(?:비밀번호|비밀|암호|패스워드|인증|토큰|열쇠|계좌|계정번호|은행|카드|"
    r"주민등록|주민번호|여권|휴대폰|전화번호|연락처|주소|생년월일|"
    r"건강|진료|의료|질병|병원|약물|처방|혈압|당뇨|중성지방|"
    r"종교|교회|목사|신앙|예배|선교|기도|불교|기독교|"
    r"정치|정당|선거|대통령|의원|투표|사상|성별|성적\s*지향|"
    r"password|passcode|secret|token|api[_ -]?key|credit|debit|bank|account\s+number|"
    r"health|medical|diagnos|medicat|religion|church|politic|party\s+affiliation|"
    r"election|passport|social\s+security|birth\s*date|phone|address)",
    re.IGNORECASE,
)
_EXTERNAL = re.compile(
    r"(?:https?://|www\.|\b(?:출처|인용|붙여넣기|복사한\s*글|웹페이지|"
    r"기사에\s*따르면|문서에\s*따르면|첨부파일|코드블록|"
    r"quoted\s+text|copied\s+from|web\s*page|according\s+to)\b|"
    r"^\s*(?:>|\`\`\`|\x22|\x27|[\[{]))",
    re.IGNORECASE,
)
_LABELS = {
    "preference": "직접 말한 선호",
    "response_style": "원하는 답변 방식",
    "work": "직접 말한 업무",
}


def candidate_from_user_text(value: object) -> dict | None:
    """Only verbatim explicit claims; no summarization or inference."""
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        return None
    if value.startswith(CONNECTOR_REQUEST_PREFIX):
        return None
    text = " ".join(value.split())
    if not text or len(text) > MAX_MEMORY_NOTE_CHARS:
        return None
    if _PRIVATE.search(text) or _EXTERNAL.search(text) or any(ch.isdigit() for ch in text):
        return None
    if redact_skill_text(text) != text:
        return None
    for kind, pattern in _DIRECT:
        if pattern.fullmatch(text):
            proposal = {
                "type": kind, "name": _LABELS[kind],
                "note": text, "source_channel": "web",
            }
            try:
                canonicalize_proposal(proposal)
            except ApprovedMemoryError:
                return None
            return proposal
    return None


def candidate_from_owner_rows(rows: list[dict]) -> dict | None:
    """Newest valid direct user utterance; all other roles are excluded."""
    for row in rows:
        if row.get("role") != "user":
            continue
        candidate = candidate_from_user_text(row.get("content"))
        if candidate is not None:
            return candidate
    return None
