"""Host apt steps must disable the Microsoft prod source before apt runs.

Playwright OS dependency installs (install-deps / --with-deps) and the apt
steps beside them run an update over every configured source. If the hosted
image's Microsoft prod repo answers 403, the whole update fails (exit 100)
before any dependency installs. The shared script disables only that source
for the job; nothing these jobs install comes from that repo.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SCRIPT = ROOT / ".github" / "scripts" / "playwright_apt_disable_microsoft_prod.sh"
SCRIPT_NAME = SCRIPT.name
APT_STEP = re.compile(r"install-deps|--with-deps|apt-get update|apt update")


def _runs(target: str) -> re.Pattern[str]:
    # A line runs `target` when it is the command itself or the operand of
    # bash/sh/source/. -- not when the step only assigns, copies or tests it.
    return re.compile(
        r"""(?:^|[;&|(]\s*|(?:^|\s)(?:bash|sh|source|\.)\s+(?:-\S+\s+)*)["']?[^\s"'=;&|]*"""
        + target
    )


RUNS_SCRIPT = _runs(re.escape(SCRIPT_NAME))
NAMES_SCRIPT = re.compile(r"""\b(\w+)=["']?[^\s"']*""" + re.escape(SCRIPT_NAME))


def script_runs(run: str) -> list[str]:
    """Lines that execute the shared script, directly or through a variable naming it."""
    runners = [RUNS_SCRIPT] + [_runs(r"\$\{?" + name + r"\b") for name in NAMES_SCRIPT.findall(run)]
    return [line.strip() for line in run.splitlines() if any(p.search(line.strip()) for p in runners)]


def host_apt_jobs():
    found = []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_name, job in (document.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            steps = job.get("steps") or []
            for index, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                run = str(step.get("run", ""))
                if "RUN apt-get" in run:
                    continue  # apt inside a container build, not the runner host
                if APT_STEP.search(run):
                    found.append((path.name, job_name, steps, index))
                    break
    return found


def test_shared_script_exists_and_never_swallows_failure():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    assert "packages.microsoft.com/ubuntu/" in text
    assert "PLAYWRIGHT_APT_MS_PROD=FAILED" in text
    assert "exit 1" in text


def test_every_host_apt_job_disables_microsoft_prod_before_first_apt_step():
    jobs = host_apt_jobs()
    # 36 -> 35: b62-padiem-chat-react-ci.yml (react-clone) was removed with the
    # React clone in #10369, so one host apt job no longer exists.
    assert len(jobs) >= 35, jobs
    for file_name, job_name, steps, first_apt in jobs:
        before = [step for step in steps[:first_apt] if isinstance(step, dict)]
        # Only lines that execute the script count; a step that merely names it
        # (the nightly baseline step copies it into an older checkout) does not.
        runs = [line for step in before for line in script_runs(str(step.get("run", "")))]
        assert runs, (file_name, job_name, "shared disable step missing before first apt step")
        for line in runs:
            # Workspace-absolute path only: jobs differ in working-directory,
            # and a relative ../../ prefix resolves wrongly in some of them.
            assert '$GITHUB_WORKSPACE/.github/scripts/' + SCRIPT_NAME in line, (
                file_name, job_name, line, "shared disable step must use the $GITHUB_WORKSPACE path")
        for step in before:
            if SCRIPT_NAME in str(step.get("run", "")):
                assert "|| true" not in str(step.get("run", "")), (file_name, job_name)


@pytest.mark.parametrize(("run", "executes"), [
    ('bash "$GITHUB_WORKSPACE/.github/scripts/NAME"', True),
    ("bash ../../.github/scripts/NAME", True),
    ("sudo bash -e .github/scripts/NAME", True),
    ("./.github/scripts/NAME", True),
    ("set -e && . .github/scripts/NAME", True),
    ('helper=.github/scripts/NAME\nbash "$helper"', True),
    ('helper=.github/scripts/NAME\n"$GITHUB_WORKSPACE/${helper}"', True),
    ('helper=.github/scripts/NAME\n'
     'if [[ ! -f "$GITHUB_WORKSPACE/$helper" ]]; then\n'
     '  cp "$GITHUB_WORKSPACE/.tools/$helper" "$GITHUB_WORKSPACE/$helper"\nfi', False),
    ("test -f .github/scripts/NAME || cp a.sh .github/scripts/NAME", False),
    ("echo .github/scripts/NAME", False),
])
def test_script_runs_tells_executing_lines_from_lines_that_only_name_it(run, executes):
    assert bool(script_runs(run.replace("NAME", SCRIPT_NAME))) is executes


def _run_disable_script(root: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PLAYWRIGHT_APT_ROOT"] = str(root)
    env["PLAYWRIGHT_APT_SUDO"] = ""
    return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, check=True)


MS_LINE = "deb [arch=amd64] https://packages.microsoft.com/ubuntu/24.04/prod noble main\n"
UBUNTU_LINE = "deb http://archive.ubuntu.com/ubuntu noble main\n"


@pytest.mark.skipif(sys.platform != "linux", reason="apt source layout is Linux-specific")
def test_dedicated_microsoft_source_file_is_moved_aside(tmp_path):
    sources = tmp_path / "etc/apt/sources.list.d"
    sources.mkdir(parents=True)
    (sources / "microsoft-prod.list").write_text(MS_LINE, encoding="utf-8")
    (sources / "ubuntu.list").write_text(UBUNTU_LINE, encoding="utf-8")

    first = _run_disable_script(tmp_path)
    assert "PLAYWRIGHT_APT_MS_PROD=DISABLED sources=1" in first.stdout
    assert not (sources / "microsoft-prod.list").exists()
    assert (sources / "microsoft-prod.list.disabled-by-playwright-apt").read_text(encoding="utf-8") == MS_LINE
    assert (sources / "ubuntu.list").read_text(encoding="utf-8") == UBUNTU_LINE

    second = _run_disable_script(tmp_path)
    assert "PLAYWRIGHT_APT_MS_PROD=ABSENT" in second.stdout


@pytest.mark.skipif(sys.platform != "linux", reason="apt source layout is Linux-specific")
def test_mixed_source_file_keeps_other_lines_active(tmp_path):
    sources = tmp_path / "etc/apt/sources.list.d"
    sources.mkdir(parents=True)
    (sources / "mixed.list").write_text(UBUNTU_LINE + MS_LINE, encoding="utf-8")
    main_list = tmp_path / "etc/apt/sources.list"
    main_list.write_text(UBUNTU_LINE + MS_LINE, encoding="utf-8")

    result = _run_disable_script(tmp_path)
    assert "PLAYWRIGHT_APT_MS_PROD=DISABLED sources=2" in result.stdout
    mixed = (sources / "mixed.list").read_text(encoding="utf-8").splitlines()
    assert mixed[0] == UBUNTU_LINE.strip()
    assert mixed[1].startswith("# disabled-by-playwright-apt ")
    main = main_list.read_text(encoding="utf-8").splitlines()
    assert main[0] == UBUNTU_LINE.strip()
    assert main[1].startswith("# disabled-by-playwright-apt ")


MS_STANZA = (
    "Types: deb\n"
    "URIs: https://packages.microsoft.com/ubuntu/24.04/prod\n"
    "Suites: noble\n"
    "Components: main\n"
)
UBUNTU_STANZA = (
    "Types: deb\n"
    "URIs: http://archive.ubuntu.com/ubuntu\n"
    "Suites: noble\n"
    "Components: main\n"
)


@pytest.mark.skipif(sys.platform != "linux", reason="apt source layout is Linux-specific")
def test_dedicated_microsoft_sources_file_is_moved_aside(tmp_path):
    sources = tmp_path / "etc/apt/sources.list.d"
    sources.mkdir(parents=True)
    (sources / "microsoft-prod.sources").write_text(MS_STANZA, encoding="utf-8")
    (sources / "ubuntu.sources").write_text(UBUNTU_STANZA, encoding="utf-8")

    result = _run_disable_script(tmp_path)
    assert "PLAYWRIGHT_APT_MS_PROD=DISABLED sources=1" in result.stdout
    assert not (sources / "microsoft-prod.sources").exists()
    assert (sources / "microsoft-prod.sources.disabled-by-playwright-apt").read_text(encoding="utf-8") == MS_STANZA
    assert (sources / "ubuntu.sources").read_text(encoding="utf-8") == UBUNTU_STANZA


@pytest.mark.skipif(sys.platform != "linux", reason="apt source layout is Linux-specific")
def test_mixed_sources_file_comments_the_whole_microsoft_stanza(tmp_path):
    sources = tmp_path / "etc/apt/sources.list.d"
    sources.mkdir(parents=True)
    target = sources / "mixed.sources"
    target.write_text(UBUNTU_STANZA + "\n" + MS_STANZA, encoding="utf-8")

    result = _run_disable_script(tmp_path)
    assert "PLAYWRIGHT_APT_MS_PROD=DISABLED sources=1" in result.stdout
    text = target.read_text(encoding="utf-8")
    assert "URIs: http://archive.ubuntu.com/ubuntu" in text
    for line in MS_STANZA.splitlines():
        assert f"# disabled-by-playwright-apt {line}" in text


@pytest.mark.skipif(sys.platform != "linux", reason="apt source layout is Linux-specific")
def test_absent_microsoft_source_is_a_noop(tmp_path):
    sources = tmp_path / "etc/apt/sources.list.d"
    sources.mkdir(parents=True)
    (sources / "ubuntu.list").write_text(UBUNTU_LINE, encoding="utf-8")

    result = _run_disable_script(tmp_path)
    assert "PLAYWRIGHT_APT_MS_PROD=ABSENT" in result.stdout
    assert (sources / "ubuntu.list").read_text(encoding="utf-8") == UBUNTU_LINE
