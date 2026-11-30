"""Server-selected Personal Edition tier bounds.

Only the authenticated admin route may select ADMIN_LIMITS. All lower-level
callers use MEMBER_LIMITS by default; no request parameter can select a tier.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PersonalEditionTierLimits:
    max_input_words: int | None
    max_segments: int | None
    max_title_chars: int | None
    max_deck_chars: int | None
    max_question_chars: int | None
    max_paragraphs_per_section: int | None
    max_paragraph_chars: int | None


MEMBER_LIMITS = PersonalEditionTierLimits(  # tier-limit-keep: 5 existing member bounds, not an administrator cap
    max_input_words=5000,  # tier-limit-keep: 5 existing member input limit
    max_segments=32,  # tier-limit-keep: 5 existing member segmentation limit
    max_title_chars=80,  # tier-limit-keep: 5 existing member title limit
    max_deck_chars=180,  # tier-limit-keep: 5 existing member deck limit
    max_question_chars=200,  # tier-limit-keep: 5 existing member question limit
    max_paragraphs_per_section=4,  # tier-limit-keep: 5 existing member paragraph limit
    max_paragraph_chars=1200,  # tier-limit-keep: 5 existing member paragraph size
)

ADMIN_LIMITS = PersonalEditionTierLimits(
    max_input_words=None,
    max_segments=None,
    max_title_chars=None,
    max_deck_chars=None,
    max_question_chars=None,
    max_paragraphs_per_section=None,
    max_paragraph_chars=None,
)
