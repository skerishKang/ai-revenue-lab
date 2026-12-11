"""Shared test-time default for the mandatory model registry switch (#6828 3단계).

The repository ships no model or provider value, so a test process that never
sets ``PADIEM_MODELS_REGISTRY`` would fail closed everywhere. Unless a test
( or the operator) already chose a registry, every suite runs as a switched
host against the placeholder fixture: a private-v1 document with
``example-provider`` rows only. Tests that exercise the switch itself delete
or override the variable with monkeypatch, which wins over this default.
"""
from __future__ import annotations

import atexit
import os
import tempfile
from pathlib import Path

FIXTURE_PATH = Path(__file__).resolve().parent / "tests" / "fixtures" / "models_private_fixture.json"


def copy_fixture_registry(destination: Path) -> Path:
    """Stage the placeholder fixture at *destination* with owner-only mode.

    A checked-in fixture is world-readable on POSIX, and the loader refuses
    such a document before parsing it, so a server a test launches must read
    a staged copy instead of the repository file. The copy is byte-identical
    to the fixture; the checked-in file keeps its mode and content.
    """
    destination.write_bytes(FIXTURE_PATH.read_bytes())
    os.chmod(destination, 0o600)
    return destination


def ensure_default_registry_switch() -> str | None:
    """Point an unconfigured process at the placeholder fixture, once."""
    if (os.environ.get("PADIEM_MODELS_REGISTRY", "").strip()
            or os.environ.get("PADIEM_MODELS_REGISTRY_OVERRIDE", "").strip()):
        return None
    if not FIXTURE_PATH.is_file():
        return None
    handle = tempfile.NamedTemporaryFile(
        prefix="padiem-models-fixture-", suffix=".json", delete=False)
    handle.close()
    staged = copy_fixture_registry(Path(handle.name))
    os.environ["PADIEM_MODELS_REGISTRY"] = str(staged)
    atexit.register(os.unlink, staged)
    return str(staged)
