"""The staged fixture registry copy every mock server reads.

The checked-in fixture is world-readable on POSIX and the loader refuses
such a document, so tests stage it through ``copy_fixture_registry``
instead of pointing a server at the repository file. The staged copy must
stay byte-identical to the fixture and carry owner-only mode where modes
are enforced.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from _registry_switch_default import FIXTURE_PATH, copy_fixture_registry  # noqa: E402


def test_staged_copy_is_byte_identical_to_the_fixture(tmp_path):
    destination = tmp_path / "registry.json"

    staged = copy_fixture_registry(destination)

    assert staged == destination
    assert staged.read_bytes() == FIXTURE_PATH.read_bytes()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes; the deployment is Linux")
def test_staged_copy_is_owner_only_on_posix(tmp_path):
    staged = copy_fixture_registry(tmp_path / "registry.json")

    assert stat.S_IMODE(staged.stat().st_mode) == 0o600
