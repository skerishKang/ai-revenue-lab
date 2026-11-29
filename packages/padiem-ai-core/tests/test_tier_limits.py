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
