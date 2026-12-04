"""Executable PR3 reference UI tests; no raw static-text assertions."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "apps/padiem-chat/tests/skill_reference_runtime_8981.mjs"


def test_auto_match_ambiguity_exclusion_and_per_account_opt_out():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable in this environment")
    result = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT,
        capture_output=True, text=True, timeout=40, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
