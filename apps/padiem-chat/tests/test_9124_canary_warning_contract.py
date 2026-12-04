"""#9124: execute the scheduled summary warning branch, not its source text."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def _workflow_warning_branch() -> str:
    workflow = (
        Path(__file__).resolve().parents[3]
        / ".github" / "workflows" / "pc-connector-canary.yml"
    )
    lines = workflow.read_text(encoding="utf-8").splitlines()
    start = next(
        i for i, line in enumerate(lines)
        if line.strip().startswith("if grep -Fxq ")
        and "PC_CANARY_DELAYED_RESULT=1" in line
    )
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "fi")
    return "\n".join(lines[start:end + 1])


@pytest.mark.parametrize("delayed", [False, True])
def test_ci_warning_only_when_verified_pass_was_delayed(tmp_path: Path, delayed: bool):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("No local bash available for the workflow shell contract")
    runner = tmp_path / "runner"
    runner.mkdir()
    log = runner / "pc-connector-canary.log"
    log.write_text(
        "CANARY=PASS items=2 elapsed_seconds=16 code=none\n"
        + ("PC_CANARY_DELAYED_RESULT=1\n" if delayed else ""),
        encoding="utf-8",
    )
    summary = tmp_path / "summary.txt"
    env = os.environ.copy()
    env["RUNNER_TEMP"] = runner.as_posix()
    env["GITHUB_STEP_SUMMARY"] = summary.as_posix()
    completed = subprocess.run(
        [bash, "-c", _workflow_warning_branch()],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    outcome = summary.read_text(encoding="utf-8") if summary.exists() else ""
    assert ("PC_CANARY_DELAYED_RESULT=1" in outcome) is delayed
    assert ("::warning::" in completed.stdout) is delayed
