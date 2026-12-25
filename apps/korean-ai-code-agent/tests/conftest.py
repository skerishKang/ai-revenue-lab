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
# what it writes is looked at first. The guard is kept with the connector's tests and is loaded here by its path
# (apps/claw-connect/tests/_support): this folder's tests do not import that app. A tree that does not hold those
# files has nothing installed to guard, and nothing to load.
def _load_real_pc_guard(folder) -> None:
    import importlib.util

    for name in ("real_pc_gate", "real_pc_guard", "install_sandbox"):
        path = folder / (name + ".py")
        if name in sys.modules or not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    if "real_pc_guard" in sys.modules:
        sys.modules["real_pc_guard"].install()


_load_real_pc_guard(_TESTS_DIR.parents[2] / "apps" / "claw-connect" / "tests" / "_support")

from tests._registry_switch_default import ensure_default_registry_switch

ensure_default_registry_switch()
