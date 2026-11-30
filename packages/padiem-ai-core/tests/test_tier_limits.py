from dataclasses import fields, replace
import unittest

from padiem_ai_core import pc_tool_limits, tier_limits


class TierLimitsTests(unittest.TestCase):
    def test_only_the_existing_verified_admin_row_has_unbounded_fields(self):
        admin = tier_limits.limits_for_admin(True)
        self.assertTrue(all(getattr(admin, field.name) is None for field in fields(admin)))
        self.assertIs(tier_limits.for_pc_limits(pc_tool_limits.limits_for_admin(True)), admin)
        self.assertIs(tier_limits.for_pc_limits(replace(pc_tool_limits.ADMIN_LIMITS)), tier_limits.MEMBER_LIMITS)

    def test_members_and_unknown_grades_keep_the_current_product_limits(self):
        for value in (False, None, 1, "admin", "free", "plus", "pro", "max"):
            with self.subTest(value=value):
                row = tier_limits.limits_for_admin(value)
                self.assertIs(row, tier_limits.MEMBER_LIMITS)
                self.assertEqual((row.catalog_models, row.preview_targets), (256, 20))
                self.assertEqual((row.model_ops_seconds, row.slot_status_seconds), (20.0, 10.0))
                self.assertEqual((row.custom_model_chars, row.custom_endpoint_chars), (200, 2048))
                self.assertEqual((row.attachment_count, row.attachment_count_ceiling, row.image_name_chars), (5, 10, 120))
                self.assertEqual(row.custom_request_seconds, 120.0)
                self.assertEqual((row.custom_answer_chars, row.custom_model_count), (200_000, 500))

    def test_members_keep_the_item_master_values_and_admin_has_none_of_them(self):
        member = tier_limits.limits_for_admin(False)
        self.assertEqual(
            (
                member.item_master_text_chars,
                member.item_master_code_chars,
                member.item_master_price_chars,
                member.item_master_source_rows,
                member.item_master_source_columns,
                member.item_master_header_search_rows,
                member.item_master_duplicate_block_size,
            ),
            (500, 64, 40, 50_000, 64, 12, 400),
        )
        admin = tier_limits.limits_for_admin(True)
        for name in (
            "item_master_text_chars",
            "item_master_code_chars",
            "item_master_price_chars",
            "item_master_source_rows",
            "item_master_source_columns",
            "item_master_header_search_rows",
            "item_master_duplicate_block_size",
        ):
            with self.subTest(name=name):
                self.assertIsNone(getattr(admin, name))

    def test_members_keep_the_designer_values_and_admin_has_none_of_them(self):
        names = (
            "designer_model_request_seconds",
            "designer_generated_html_chars",
            "designer_generated_css_chars",
            "designer_generated_js_chars",
            "designer_prompt_chars",
            "designer_state_value_chars",
            "designer_state_values",
        )
        member = tier_limits.limits_for_admin(False)
        self.assertEqual(
            tuple(getattr(member, name) for name in names),
            (120, 200_000, 120_000, 120_000, 8_000, 4_000, 200),
        )
        admin = tier_limits.limits_for_admin(True)
        for name in names:
            with self.subTest(name=name):
                self.assertIsNone(getattr(admin, name))

    def test_members_keep_the_quote_adapter_values_and_admin_has_none_of_them(self):
        names = (
            "quote_item_count",
            "quote_text_chars",
            "quote_memo_chars",
            "quote_warning_count",
        )
        member = tier_limits.limits_for_admin(False)
        self.assertEqual(
            tuple(getattr(member, name) for name in names),
            (100, 2_000, 8_000, 50),
        )
        admin = tier_limits.limits_for_admin(True)
        for name in names:
            with self.subTest(name=name):
                self.assertIsNone(getattr(admin, name))
