"""#9097: the pilot's text total is the member row; a row without a bound takes any total."""
import base64

import pytest
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS

from app.pilot.multimodal_contract import MultimodalContractError, validate_user_multimodal_content

PNG_URL = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 8).decode()
IMAGE_PART = {"type": "image_url", "image_url": {"url": PNG_URL}}


def _content(text_chars):
    return [{"type": "text", "text": "a" * text_chars}, IMAGE_PART]


def test_the_member_row_holds_the_32000_character_total():
    assert MEMBER_LIMITS.multimodal_text_chars == 32_000
    assert ADMIN_LIMITS.multimodal_text_chars is None
    validate_user_multimodal_content(_content(32_000))
    with pytest.raises(MultimodalContractError, match="must not exceed 32000 characters"):
        validate_user_multimodal_content(_content(32_001))


def test_a_row_without_a_bound_takes_any_text_total():
    validate_user_multimodal_content(_content(40_000), text_chars_limit=None)
