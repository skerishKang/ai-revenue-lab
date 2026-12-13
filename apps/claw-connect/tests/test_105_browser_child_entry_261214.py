"""#105: the user helper EXE entry carries the browser-child mode.

The paired helper is the one verified component every paired PC receives
through install/update. Its entrypoint therefore answers one browser step
on stdin/stdout (``--pc-browser-child``) so the server command never needs
an ambient ``kagent`` import on the PC. The freeze spec must put the agent
and core sources on the user build's path and name the child module, or
the shipped EXE has no browser child to run.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
AGENT = ROOT / "apps" / "korean-ai-code-agent" / "src"
CORE = ROOT / "packages" / "padiem-ai-core"
CONNECT = ROOT / "apps" / "claw-connect"
ENTRY = CONNECT / "user_helper_entry.py"
SPEC = CONNECT / "padiem-user-helper.spec"


def test_entry_browser_mode_answers_one_json_on_stdout():
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join((str(CONNECT), str(AGENT), str(CORE)))
    proc = subprocess.run(
        [sys.executable, str(ENTRY), "--pc-browser-child"],
        input=b"{}",
        capture_output=True,
        timeout=60,
        env=env,
        cwd=str(CONNECT),
    )
    lines = [line for line in proc.stdout.decode("utf-8", "replace").splitlines() if line.strip()]
    assert len(lines) == 1, proc.stdout[:500]
    answer = json.loads(lines[0])
    assert answer["ok"] == "false"
    assert answer["code"]
    assert answer["request_id"]
    assert proc.returncode == 1


def test_freeze_spec_bundles_the_browser_child_for_the_user_build():
    spec = SPEC.read_text(encoding="utf-8")
    assert '"kagent.pc_browser_child"' in spec
    # The agent/core import roots are on the path before the SYSTEM-only
    # conditional, so the one-file user build can freeze the child too.
    head = spec.split("if SYSTEM_BUILD:")[0]
    assert '"korean-ai-code-agent"' in head
    assert '"padiem-ai-core"' in head
