"""Product limits shared by applications. Pass the server's verified grade decision."""
from __future__ import annotations

from dataclasses import dataclass

from . import pc_tool_limits

#: ERP item-master pilot (#9101). Each is a member row value kept as it was; the
#: administrator row has no bound of ours. A column, a row or a block that the
#: receiving ERP cannot take is reported by that ERP, not cut here.
ITEM_MASTER_TEXT_CHARS_MEMBER = 500
ITEM_MASTER_CODE_CHARS_MEMBER = 64
ITEM_MASTER_PRICE_CHARS_MEMBER = 40
ITEM_MASTER_SOURCE_ROWS_MEMBER = 50_000
ITEM_MASTER_SOURCE_COLUMNS_MEMBER = 64
ITEM_MASTER_HEADER_SEARCH_ROWS_MEMBER = 12
ITEM_MASTER_DUPLICATE_BLOCK_SIZE_MEMBER = 400


@dataclass(frozen=True)
class TierLimits:
    custom_answer_chars: int | None
    custom_model_count: int | None
    custom_request_seconds: float | None
    item_master_text_chars: int | None
    item_master_code_chars: int | None
    item_master_price_chars: int | None
    item_master_source_rows: int | None
    item_master_source_columns: int | None
    item_master_header_search_rows: int | None
    item_master_duplicate_block_size: int | None


MEMBER_LIMITS = TierLimits(
    custom_answer_chars=200_000,
    custom_model_count=500,
    custom_request_seconds=120.0,
    item_master_text_chars=ITEM_MASTER_TEXT_CHARS_MEMBER,
    item_master_code_chars=ITEM_MASTER_CODE_CHARS_MEMBER,
    item_master_price_chars=ITEM_MASTER_PRICE_CHARS_MEMBER,
    item_master_source_rows=ITEM_MASTER_SOURCE_ROWS_MEMBER,
    item_master_source_columns=ITEM_MASTER_SOURCE_COLUMNS_MEMBER,
    item_master_header_search_rows=ITEM_MASTER_HEADER_SEARCH_ROWS_MEMBER,
    item_master_duplicate_block_size=ITEM_MASTER_DUPLICATE_BLOCK_SIZE_MEMBER,
)
ADMIN_LIMITS = TierLimits(
    custom_answer_chars=None,
    custom_model_count=None,
    custom_request_seconds=None,
    item_master_text_chars=None,
    item_master_code_chars=None,
    item_master_price_chars=None,
    item_master_source_rows=None,
    item_master_source_columns=None,
    item_master_header_search_rows=None,
    item_master_duplicate_block_size=None,
)


def for_pc_limits(verified: pc_tool_limits.PcToolLimits) -> TierLimits:
    """Project the existing verified row. An unknown row keeps member limits."""
    return ADMIN_LIMITS if verified is pc_tool_limits.ADMIN_LIMITS else MEMBER_LIMITS


def limits_for_admin(is_admin: bool) -> TierLimits:
    return for_pc_limits(pc_tool_limits.limits_for_admin(is_admin))
