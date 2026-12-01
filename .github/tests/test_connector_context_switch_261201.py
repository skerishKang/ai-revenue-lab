"""#261201: the connector context ensure switch is on in production and named off in staging.

Only this switch is enabled. The account-keyed write switch stays off in both
environments, and the read switches are not touched here. The switch's name is
read from the authority code, so the config and the code cannot drift apart.
Lives outside the package because the package gate forbids the Worker config
name inside its own Python.
"""

from __future__ import annotations

import json
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "packages" / "padiem-control-plane"
SWITCH = "CONTROL_PLANE_CONNECTOR_CONTEXT_ENSURE_RPC_ENABLED"
ACCOUNT_KEY_WRITE = "CONTROL_PLANE_CONNECTOR_ACCOUNT_KEY_WRITE_RPC_ENABLED"


def _config() -> dict:
    return json.loads((PACKAGE_ROOT / "wrangler.identity-authority.jsonc").read_text(encoding="utf-8"))


def test_production_enables_the_context_ensure_switch_and_keeps_account_writes_off() -> None:
    variables = _config()["vars"]
    assert variables[SWITCH] == "true"
    assert variables[ACCOUNT_KEY_WRITE] == "false"


def test_staging_names_the_context_ensure_switch_off_explicitly() -> None:
    variables = _config()["env"]["staging"]["vars"]
    assert variables[SWITCH] == "false"
    assert variables[ACCOUNT_KEY_WRITE] == "false"


def test_the_switch_name_is_the_one_the_authority_reads() -> None:
    source = (PACKAGE_ROOT / "canonical_connector_account_write_rpc.py").read_text(encoding="utf-8")
    assert f'CONNECTOR_CONTEXT_ENSURE_SWITCH = "{SWITCH}"' in source
