"""#105: the browser step must not depend on an ambient kagent import.

On a paired PC the verified helper bundle is the component the server can
count on. The console command first runs the bundle helper's browser-child
mode (only after the same manifest checks the document parser uses), and
only when no verified bundle answers does it fall back to the ambient
``python -m kagent.pc_browser_child`` path. Without the bundle branch a PC
whose console account cannot import kagent ends every step with
``browser_child_missing`` even though the helper on that PC was updated.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.claw_pc_browser_command import pc_browser_command  # noqa: E402


def _command() -> str:
    return pc_browser_command("browser_open", arguments={"url": "https://example.com"})


def test_command_tries_the_verified_helper_bundle_first():
    command = _command()
    assert "\n" not in command and "\r" not in command
    assert "--pc-browser-child" in command
    assert "pc-helper-manifest.json" in command
    assert "padiem-user-helper.exe" in command
    assert "helper-status.json" in command
    # The bundle attempt comes before the ambient interpreter is even sought.
    assert command.index("--pc-browser-child") < command.index("Get-Command python")


def test_command_keeps_the_closed_fallback_reasons():
    command = _command()
    for code in ("browser_runtime_missing", "browser_child_missing", "browser_child_no_answer"):
        assert code in command
    assert "kagent.pc_browser_child" in command


def test_command_checks_the_bundle_before_executing_it():
    command = _command()
    # Reparse points and digest mismatch refuse the bundle; execution of the
    # helper path only appears inside the verified branch.
    assert "ReparsePoint" in command
    assert "Get-FileHash" in command
    assert command.index("Get-FileHash") < command.index("--pc-browser-child")
