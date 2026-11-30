"""Keep 17 original B62 scenarios observable and independently fail-closed."""
from __future__ import annotations
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
WORKFLOW=ROOT/".github/workflows/b62-browser-qa-unified.yml"
FANIN=ROOT/".github/scripts/b62_browser_qa_group_fanin.py"
spec=importlib.util.spec_from_file_location("group_fanin",FANIN)
fanin=importlib.util.module_from_spec(spec)
spec.loader.exec_module(fanin)
EXPECTED={
"accessibility-browser-qa":10,"auth-history-browser-qa":9,
"browser-qa":17,"browser-contract-qa":4,
"conversation-delete-browser-qa":8,"conversation-export-browser-qa":9,
"deep-research-browser-qa":8,"document-browser-qa":7,
"error-retry-browser-qa":9,"image-browser-qa":7,
"mobile-touch-target-qa":8,"project-delete-browser-qa":9,
"project-files-browser-qa":8,"projects-browser-qa":8,
"saved-outputs-browser-qa":8,"structured-answer-browser-qa":8,
"web-search-browser-qa":7,
}

class BrowserGroupFanInContract(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.previous=fanin.REPORT_DIR
        fanin.REPORT_DIR=Path(self.temp.name)
        self.addCleanup(setattr,fanin,"REPORT_DIR",self.previous)

    def run_member(self,*,selected=True,primary="success",extra="success"):
        env={
            "B62_MEMBER_SELECTED":"true" if selected else "false",
            "B62_MEMBER_STEPS":"s_primary s_extra",
            "B62_SUBSTANTIVE_STEPS":"s_primary",
            "S_PRIMARY":primary,"S_EXTRA":extra,
        }
        with patch.dict(os.environ,env,clear=True):
            self.assertEqual(fanin.record("test-lane"),0)
        return json.loads((fanin.REPORT_DIR/"test-lane.json").read_text(encoding="utf-8"))

    def test_preserves_exactly_17_original_scenarios_and_all_144_steps(self):
        workflow=WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(sum(EXPECTED.values()),144)
        self.assertEqual(workflow.count("Cache pinned Playwright Chromium"),5)
        for lane,count in EXPECTED.items():
            with self.subTest(lane=lane):
                prefix=lane.replace("-","_")
                self.assertEqual(len(re.findall(r"(?m)^      id: s_"+prefix+r"_\d+$",workflow)),count)
                self.assertEqual(workflow.count("Record scenario: "+lane),1)
                self.assertIn("needs.plan.outputs."+prefix,workflow)
        self.assertEqual(workflow.count("Fail closed on original QA member failures"),5)
        self.assertEqual(workflow.count("Upload original scenario status evidence"),5)

    def test_selected_full_success_is_green_and_evidenced(self):
        data=self.run_member()
        self.assertEqual(data["status"],"PASS")
        self.assertEqual(data["failure_class"],"PRODUCT_QA_PASSED")
        self.assertEqual(fanin.gate(["test-lane"]),0)

    def test_unselected_is_recorded_skip_not_pretend_pass(self):
        data=self.run_member(selected=False,primary="skipped",extra="skipped")
        self.assertEqual(data["status"],"SKIP")
        self.assertEqual(fanin.gate(["test-lane"]),1)

    def test_selected_but_browser_not_executed_fails_closed(self):
        data=self.run_member(primary="skipped")
        self.assertEqual(data["status"],"FAIL")
        self.assertEqual(data["failure_class"],"QA_NOT_EXECUTED")
        self.assertEqual(fanin.gate(["test-lane"]),1)

    def test_assertion_failure_is_product_failure(self):
        data=self.run_member(primary="failure")
        self.assertEqual(data["status"],"FAIL")
        self.assertEqual(data["failure_class"],"PRODUCT_QA_FAILURE")
        self.assertEqual(fanin.gate(["test-lane"]),1)

    def test_install_exit_100_is_infra_failure_not_green(self):
        (fanin.REPORT_DIR/"install_failure_class.txt").write_text("INFRA_DEP_INSTALL_100\n",encoding="utf-8")
        data=self.run_member(primary="skipped",extra="skipped")
        self.assertEqual(data["status"],"FAIL")
        self.assertEqual(data["failure_class"],"INFRA_DEP_INSTALL_100")
        self.assertEqual(fanin.gate(["test-lane"]),1)

    def test_missing_report_is_failure(self):
        self.assertEqual(fanin.gate(["missing-lane"]),1)

if __name__=="__main__":
    unittest.main()
