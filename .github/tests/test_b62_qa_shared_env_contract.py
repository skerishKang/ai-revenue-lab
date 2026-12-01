"""The self-hosted browser QA cache holds external tools only, never repo code."""
from __future__ import annotations

from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PREPARE = ROOT / '.github/scripts/b62_qa_prepare.sh'
WORKFLOW = ROOT / '.github/workflows/b62-browser-qa-unified.yml'


class SharedEnvContract(unittest.TestCase):
    def test_prepare_script_keeps_repository_packages_out_of_shared_cache(self):
        text = PREPARE.read_text(encoding='utf-8')
        self.assertNotIn('UV_PROJECT_ENVIRONMENT', text)
        self.assertNotIn('UV_NO_SYNC', text)
        self.assertNotIn('uv sync', text)
        self.assertIn('PLAYWRIGHT_BROWSERS_PATH', text)
        self.assertIn("version='1.55.0'", text)
        self.assertIn('playwright==${version}', text)

    def test_prepare_script_creates_cache_dir_before_opening_lock(self):
        lines = [line.strip() for line in PREPARE.read_text(encoding='utf-8').splitlines()]
        mkdir = next(i for i, line in enumerate(lines) if line.startswith('mkdir -p'))
        lock = next(i for i, line in enumerate(lines) if line.startswith('exec 9>'))
        self.assertLess(mkdir, lock)

    def test_every_browser_group_is_hosted_and_self_hosted_only_steps_are_guarded(self):
        doc=yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        browser_jobs=[name for name in doc['jobs'] if name!='plan']
        self.assertEqual(len(browser_jobs),5)
        for name in browser_jobs:
            job=doc['jobs'][name]
            self.assertEqual(job['runs-on'],'ubuntu-24.04',name)
            steps=job['steps']
            for marker in ('Resolve B62','Install pinned Playwright'):
                selected=[s for s in steps if s.get('name')==marker]
                self.assertEqual(len(selected),1,name)
                self.assertNotIn('if',selected[0],name)
            proofs=[s for s in steps if s.get('name')=='Prove repository packages come from this checkout']
            preps=[s for s in steps if s.get('name')=='Prepare reusable QA environment (self-hosted)']
            self.assertEqual(len(proofs),len(preps),name)
            for proof in proofs:
                self.assertIn("runner.environment == 'self-hosted'",proof.get('if',''),name)
                for token in ('padiem_ai_core','padiem_control_plane','GITHUB_WORKSPACE'):
                    self.assertIn(token,proof['run'])
            for prep in preps:
                self.assertIn("runner.environment == 'self-hosted'",prep.get('if',''),name)


if __name__ == '__main__':
    unittest.main()
