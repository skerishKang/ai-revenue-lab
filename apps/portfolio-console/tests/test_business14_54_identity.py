from __future__ import annotations

import re
import unittest
from pathlib import Path


PORTFOLIO_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PORTFOLIO_DIR.parents[1]
MANIFEST = PORTFOLIO_DIR / "business-manifest.js"
APPS_README = REPO_ROOT / "apps" / "README.md"
BACKLOG = REPO_ROOT / "docs" / "portfolio" / "BUSINESS_CANDIDATE_BACKLOG.md"
VERTICAL_STACK = REPO_ROOT / "docs" / "architecture" / "PADIEM_AI_VERTICAL_STACK.md"


class Business14And54IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = MANIFEST.read_text(encoding="utf-8")
        cls.apps_readme = APPS_README.read_text(encoding="utf-8")
        cls.backlog = BACKLOG.read_text(encoding="utf-8")
        cls.vertical_stack = VERTICAL_STACK.read_text(encoding="utf-8")

    def test_manifest_has_current_b14_and_b54_identity(self) -> None:
        self.assertRegex(
            self.manifest,
            re.compile(
                r'n:14,\s*s:"korean-ai-platform",\s*t:"Korean AI Platform",'
                r'\s*k:"한국형 AI 모델 플랫폼"'
            ),
        )
        self.assertRegex(
            self.manifest,
            re.compile(
                r'n:54,\s*s:"korean-ai-code-agent",\s*t:"Korean AI Code Agent",'
                r'\s*k:"한국형 AI 코드 에이전트"'
            ),
        )

    def test_manifest_keeps_b54_proposed_while_integrated_workspace_is_current(self) -> None:
        match = re.search(r'identity\(\{[^\n]*n:54,[^\n]*\}\)', self.manifest)
        self.assertIsNotNone(match)
        entry = match.group(0)
        self.assertIn('a:NA.PROPOSED', entry)
        self.assertIn('l:"mvp_vertical_slice"', entry)
        self.assertIn('st:"review"', entry)
        self.assertIn('w:"apps/korean-ai-code-agent/"', entry)

    def test_apps_readme_keeps_router_inside_b14_and_integrated_b54_as_client(self) -> None:
        # The stable workspace index replaced the older product narrative; the same
        # facts now live at their current authority (workspace index, vertical stack).
        self.assertIn(
            "B14 Korean AI Platform remains a numbered Business and the Provider/model execution authority.",
            self.apps_readme,
        )
        self.assertIn("B54 Padiem Claw / Korean AI Code Agent", self.apps_readme)
        self.assertIn("canonical B54 source", self.apps_readme)
        # Products reach B14 through the adapter path; the Router stays a B14 capability.
        self.assertIn("Product / Business adapter", self.apps_readme)
        self.assertIn(" -> B14\n", self.apps_readme)
        self.assertIn(" -> Provider / Model\n", self.apps_readme)
        self.assertIn("## 4. B14 Router and Provider rule", self.vertical_stack)
        self.assertIn("general AI Router Platform", self.vertical_stack)

    def test_candidate_backlog_is_archived_and_identity_moved_to_the_manifest(self) -> None:
        # Public business terms were deliberately withdrawn from the source head
        # (private governance retains them), so the archived copy is asserted as
        # an archive, and B54's current slug is asserted where it now lives.
        self.assertIn("DOC_STATUS = PRIVATE_BUSINESS_REFERENCE", self.backlog)
        self.assertIn("BUSINESS TERMS WITHDRAWN FROM CURRENT HEAD", self.backlog)
        self.assertIn("private Governance", self.backlog)
        self.assertNotRegex(
            self.backlog,
            re.compile(r'\| 54 \| `ai-model-router` \|'),
        )
        self.assertRegex(
            self.manifest,
            re.compile(r'n:54,\s*s:"korean-ai-code-agent"'),
        )


if __name__ == "__main__":
    unittest.main()
