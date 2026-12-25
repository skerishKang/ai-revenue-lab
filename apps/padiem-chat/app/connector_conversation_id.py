"""The conversation id of one connector: one account, one token, one UTC day.

The history store files a connector's PC work under it, and an Engine callback is
matched to its connector by it (``connector_run_account``). Both must agree to the
letter, so the rule lives here once.
"""
from __future__ import annotations

import hashlib

from .history_ids import validate_conversation_id


def connector_conversation_id(user_id: str, scope_key: str, day: str) -> str:
    digest = hashlib.sha256(
        ("chat-pc-drive-conversation:" + user_id + ":" + scope_key + ":" + day).encode("utf-8")
    ).hexdigest()
    return validate_conversation_id("chat_" + digest[:32])  # tier-limit-keep: 3 받는 쪽 한계 - 대화 번호 모양이 32자
