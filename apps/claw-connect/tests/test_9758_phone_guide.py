"""#9758 guide check - the phone guide's commands must be real commands.

The guide (`docs/help/phone-connector-guide.md`) is written for a person on
a phone with no developer at hand, so every `python -m ...` command it tells
the reader to run has to resolve, and the entry point's own flags have to
be the ones the guide names. Anything that only a real phone can prove is
marked in the guide itself, not asserted here.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

from claw_connect import phone_connector

GUIDE = Path(__file__).resolve().parents[3] / "docs" / "help" / "phone-connector-guide.md"


def test_phone_connector_help_names_the_registration_flags(capsys):
    with pytest.raises(SystemExit) as exited:
        phone_connector.main(["--help"])
    assert exited.value.code == 0
    out = capsys.readouterr().out
    assert "--code" in out
    assert "--install-token" in out
    assert "--allowed-dir" in out


def test_every_module_command_in_the_guide_resolves():
    text = GUIDE.read_text(encoding="utf-8")
    modules = sorted(set(re.findall(r"python -m (claw_connect\.[\w.]+)", text)))
    assert modules == ["claw_connect.phone_connector"]
    for module in modules:
        assert importlib.util.find_spec(module) is not None, module


def test_guide_marks_what_only_a_phone_can_prove():
    text = GUIDE.read_text(encoding="utf-8")
    assert "휴대폰에서 확인 필요" in text
    # Secret examples stay fake: the token shape is the documented fake one,
    # and no pairing code is presented as a real value to copy.
    assert "pt_0123456789abcdef0123456789abcdef" in text
    assert "막히는 곳" not in text
    assert "휴대폰 연결 코드" in text
