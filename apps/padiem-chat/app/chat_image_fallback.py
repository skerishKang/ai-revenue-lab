"""#10261: free-grade photo fallback decided by the current model order."""

from __future__ import annotations

from typing import Any

from . import tier_order_runtime
from .attachments import ImageAttachment
from .model_policy import current_free_model_id, current_free_order, model_supports


async def resolve_free_image_fallback(request: Any, selected_model: str, attachments: Any) -> str:
    """Refresh the grade order for this request, then apply main's photo swap.

    The swap keeps main's rule: only when the selected model is the free
    primary without image support and the current order's first fallback reads
    images. The refresh runs for every request that reaches this point.
    """
    await tier_order_runtime.refresh_from_request(request)
    if selected_model != current_free_model_id():
        return selected_model
    if not any(isinstance(item, ImageAttachment) for item in attachments):
        return selected_model
    if model_supports(selected_model, "image"):
        return selected_model
    fallback = next(iter(current_free_order()[1:]), None)
    if fallback and model_supports(fallback, "image"):
        return fallback
    return selected_model
