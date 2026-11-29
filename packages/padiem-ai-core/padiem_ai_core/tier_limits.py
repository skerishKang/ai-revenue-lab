"""Product limits shared by applications. Pass the server's verified grade decision."""
from __future__ import annotations

from dataclasses import dataclass

from . import pc_tool_limits


@dataclass(frozen=True)
class TierLimits:
    custom_answer_chars: int | None
    custom_model_count: int | None
    custom_request_seconds: float | None
    provider_first_byte_seconds: float | None = None
    provider_attempt_seconds: float | None = None
    provider_idle_seconds: float | None = None
    provider_chain_seconds: float | None = None
    provider_write_seconds: float | None = None
    provider_pool_seconds: float | None = None
    scan_read_seconds: float | None = None
    scan_first_byte_seconds: float | None = None
    model_audit_page_rows: int | None = None
    ledger_page_rows: int | None = None
    ledger_default_page_rows: int | None = None
    custom_model_chars: int | None = None
    custom_endpoint_chars: int | None = None
    attachment_count: int | None = None
    attachment_count_ceiling: int | None = None
    image_name_chars: int | None = None
    model_ops_seconds: float | None = None
    slot_status_seconds: float | None = None
    catalog_models: int | None = None
    preview_targets: int | None = None


MEMBER_LIMITS = TierLimits(
    custom_answer_chars=200_000, custom_model_count=500, custom_request_seconds=120.0,
    provider_first_byte_seconds=15.0, provider_attempt_seconds=40.0,
    provider_idle_seconds=20.0, provider_chain_seconds=55.0,
    provider_write_seconds=120.0, provider_pool_seconds=60.0,
    scan_read_seconds=120.0, scan_first_byte_seconds=60.0,
    ledger_page_rows=200, ledger_default_page_rows=50, model_audit_page_rows=50,
    custom_model_chars=200, custom_endpoint_chars=2048,
    attachment_count=5, attachment_count_ceiling=10, image_name_chars=120,
    catalog_models=256, preview_targets=20, model_ops_seconds=20.0, slot_status_seconds=10.0,
)
ADMIN_LIMITS = TierLimits(custom_answer_chars=None, custom_model_count=None, custom_request_seconds=None)


def for_pc_limits(verified: pc_tool_limits.PcToolLimits) -> TierLimits:
    """Project the existing verified row. An unknown row keeps member limits."""
    return ADMIN_LIMITS if verified is pc_tool_limits.ADMIN_LIMITS else MEMBER_LIMITS


def limits_for_admin(is_admin: bool) -> TierLimits:
    return for_pc_limits(pc_tool_limits.limits_for_admin(is_admin))
