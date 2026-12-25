"""Claw (kagent) test-suite defaults (#6828 3단계)."""
from __future__ import annotations

import sys
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
for _rel in ("../../src", "../../packages/padiem-control-plane", "../../packages/padiem-ai-core"):
    _p = str((_TESTS_DIR / _rel).resolve())
    if _p not in sys.path:
        sys.path.insert(0, _p)

if str(_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(_TESTS_DIR))

# No test may change a real scheduled task, service or install folder of the PC it runs on: what a test starts and
# what it writes is looked at first (apps/claw-connect/tests/_support/real_pc_guard.py).
_real_pc_guard = str(_TESTS_DIR.parents[2] / "apps" / "claw-connect" / "tests" / "_support")
if _real_pc_guard not in sys.path:
    sys.path.append(_real_pc_guard)

import real_pc_guard  # noqa: E402

real_pc_guard.install()

from tests._registry_switch_default import ensure_default_registry_switch

ensure_default_registry_switch()
