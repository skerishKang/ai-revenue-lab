"""#9101: the verified administrator keeps every extraction fact the model sent.

The member row mirrors the deployed browser contract; the administrator row has
no item-count, text, memo or warning bound of ours. The adapter still validates
the shape and the reserved sentinel, and it still refuses computed totals.
"""
from __future__ import annotations

import unittest

from app.extraction_routing import normalize_model_output
from padiem_ai_core import tier_limits

ADMIN = tier_limits.limits_for_admin(True)
MEMBER = tier_limits.limits_for_admin(False)

LONG = "가" * 3_000


def _normalize(raw, limits=MEMBER):
    return normalize_model_output(
        raw, source_kind="text", filename="quote.pdf", limits=limits,
    )


def _member_rejections():
    """One over-bound payload per rule, each over by one unit."""
    return {
        "too_many_items": {"items": [{"name": "품명"} for _ in range(101)]},
        "too_many_warnings": {"warnings": [f"w{i}" for i in range(51)]},
        "invalid_sender_company": {"sender": {"company": "가" * 2_001}},
        "invalid_quote_number": {"quote": {"quoteNo": "Q" * 2_001}},
        "invalid_item_name": {"items": [{"name": "가" * 2_001}]},
        "invalid_memo": {"memo": "가" * 8_001},
        "invalid_evidence_field": {"evidence": [{"field": "가" * 2_001}]},
        "invalid_warning": {"warnings": ["가" * 2_001]},
    }


class QuoteGradeLimitsTest(unittest.TestCase):
    def test_members_and_the_default_keep_todays_rejections(self):
        for code, raw in _member_rejections().items():
            with self.subTest(code=code):
                self.assertEqual(_normalize(raw), {"ok": False, "code": code})
                self.assertEqual(
                    normalize_model_output(
                        raw, source_kind="text", filename="quote.pdf",
                    ),
                    {"ok": False, "code": code},
                )

    def test_the_administrator_keeps_every_fact_the_model_sent(self):
        raw = {
            "sender": {"company": LONG},
            "recipient": {"company": "나"},
            "quote": {"quoteNo": "Q" * 3_000},
            "items": [{"name": LONG, "qty": 1, "unitPrice": 1000} for _ in range(102)],
            "tax": {"mode": "EXCLUSIVE"},
            "memo": "가" * 9_000,
            "evidence": [{"field": LONG, "page": 1, "snippet": "s", "confidence": 0.5}],
            "warnings": [f"경고-{i}" * 300 for i in range(51)],
        }
        result = _normalize(raw, ADMIN)
        self.assertTrue(result["ok"], result)
        extraction = result["extraction"]
        self.assertEqual(len(extraction["items"]), 102)
        self.assertEqual(len(extraction["warnings"]), 51)
        self.assertEqual(extraction["sender"]["company"], LONG)
        self.assertEqual(extraction["memo"], "가" * 9_000)
        self.assertEqual(len(extraction["evidence"][0]["field"]), 3_000)

    def test_the_shape_rules_still_fail_closed_for_the_administrator(self):
        for raw in (
            {"items": "not-a-list"},
            {"sender": {"company": "UNKNOWN"}},
            {"items": [{"name": "품명", "totals": 1}]},
        ):
            with self.subTest(raw=raw):
                self.assertFalse(_normalize(raw, ADMIN)["ok"])

    def test_the_member_row_values_are_unchanged(self):
        self.assertEqual(
            (
                MEMBER.quote_item_count,
                MEMBER.quote_text_chars,
                MEMBER.quote_memo_chars,
                MEMBER.quote_warning_count,
            ),
            (100, 2_000, 8_000, 50),
        )
        self.assertEqual(
            [getattr(ADMIN, name) for name in (
                "quote_item_count", "quote_text_chars",
                "quote_memo_chars", "quote_warning_count",
            )],
            [None, None, None, None],
        )
