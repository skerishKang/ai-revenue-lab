"""Carry the admin route's verified tier only while its upstream call is running."""
from contextlib import contextmanager
from contextvars import ContextVar

from padiem_ai_core.tier_limits import MEMBER_LIMITS, TierLimits

current_limits = ContextVar("model_admin_source_limits", default=MEMBER_LIMITS)


@contextmanager
def use_source_limits(limits: TierLimits):
    token = current_limits.set(limits)
    try:
        yield
    finally:
        current_limits.reset(token)
