"""#9422: the staged failover units and their installer never act on their own."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BUNDLE = ROOT / "deploy" / "host-oracle" / "mesh-failover"
INSTALLER = BUNDLE / "install_failover_units.sh"
SUPERVISOR_UNIT = BUNDLE / "padiem-mesh-failover.service"
TIMER_UNIT = BUNDLE / "padiem-mesh-failover.timer"
EXECUTOR_UNIT = BUNDLE / "padiem-oracle-mesh-executor.service"
ENV_EXAMPLE = BUNDLE / "failover.env.example"

def bash_executable():
    if sys.platform != "win32":
        return shutil.which("bash")
    # A bare "bash" on Windows can be the WSL launcher, which cannot see these paths.
    git = shutil.which("git")
    for relative in ("../bin/bash.exe", "../../bin/bash.exe"):
        candidate = (Path(git).parent / relative).resolve() if git else None
        if candidate is not None and candidate.is_file():
            return str(candidate)
    return None


BASH = bash_executable()
needs_bash = pytest.mark.skipif(BASH is None, reason="bash is required")


def posix(path: Path) -> str:
    text = str(path)
    if sys.platform == "win32":
        drive, rest = text[0].lower(), text[2:].replace("\\", "/")
        return f"/{drive}{rest}"
    return text


def run_installer(*args: str, env: dict | None = None):
    import os

    merged = dict(os.environ)
    merged.pop("PADIEM_FAILOVER_INSTALL_CONFIRM", None)
    merged.update(env or {})
    return subprocess.run(
        [BASH, posix(INSTALLER), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60, env=merged,
    )


@pytest.fixture
def layout(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    base = [
        "--release-root", posix(tmp_path / "release"),
        "--env-dir", posix(tmp_path / "env"),
        "--log-dir", posix(tmp_path / "log"),
        "--user", "svc", "--unit-dir", posix(units),
    ]
    return tmp_path, units, base


def sections(path: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = found.setdefault(line, [])
        else:
            assert current is not None, f"line outside a section: {line}"
            current.append(line)
    return found


def test_supervisor_unit_is_one_pass_with_both_switches_off():
    body = sections(SUPERVISOR_UNIT)["[Service]"]
    assert "Type=oneshot" in body
    assert any(x.endswith("-m kagent.local_agent_mesh_failover") for x in body)
    assert "Environment=PADIEM_MESH_FAILOVER_ROUTE_DELIVERY=0" in body
    assert "Environment=PADIEM_MESH_FAILOVER_WIRING=0" in body
    assert "EnvironmentFile=@ENV_DIR@/failover.env" in body


def test_timer_repeats_the_supervisor_every_minute_and_names_its_unit():
    timer = sections(TIMER_UNIT)
    assert "OnUnitActiveSec=60" in timer["[Timer]"]
    assert "Unit=padiem-mesh-failover.service" in timer["[Timer]"]
    assert "WantedBy=timers.target" in timer["[Install]"]


def test_standby_executor_unit_cannot_start_without_the_claim_gate():
    body = sections(EXECUTOR_UNIT)["[Service]"]
    assert "Environment=PADIEM_MESH_FAILOVER_WIRING=1" in body
    assert "Environment=MESH_FAILOVER_LOCAL_TARGET=oracle" in body
    guard = next(x for x in body if x.startswith("ExecStartPre="))
    assert 'test "$PADIEM_MESH_FAILOVER_WIRING" = 1' in guard
    assert 'test -n "$MESH_FAILOVER_STATE_PATH"' in guard
    assert any(x.endswith("-m kagent.local_agent_oracle_mesh_executor") for x in body)


def test_units_carry_only_placeholders_and_no_secret_or_address():
    for path in (SUPERVISOR_UNIT, TIMER_UNIT, EXECUTOR_UNIT, ENV_EXAMPLE, INSTALLER):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text), path.name
        assert "/home/" not in text and "/Users/" not in text, path.name
        assert not re.search(r"(?i)(--token|password=|secret=|token=)\S", text), path.name


def test_env_example_keeps_every_switch_off_and_every_value_private():
    values = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key] = value
    assert values["PADIEM_MESH_FAILOVER_WIRING"] == "0"
    assert values["PADIEM_MESH_FAILOVER_ROUTE_DELIVERY"] == "0"
    assert values["PADIEM_MESH_FAILOVER_STABILITY"] == "0"
    assert values["MESH_FAILOVER_LOCAL_TARGET"] == "oracle"
    filled = {k for k, v in values.items() if v}
    assert filled == {"PADIEM_MESH_FAILOVER_WIRING", "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY",
                      "PADIEM_MESH_FAILOVER_STABILITY", "MESH_FAILOVER_LOCAL_TARGET"}


def test_installer_never_calls_the_service_manager():
    lines = INSTALLER.read_text(encoding="utf-8").splitlines()
    code = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    assert "systemctl" not in code
    assert "enable --now" not in code


@needs_bash
def test_check_mode_writes_nothing_and_reports_the_plan(layout):
    tmp_path, units, base = layout
    result = run_installer("--check", *base)
    assert result.returncode == 0, result.stderr
    assert "NEW     padiem-mesh-failover.service" in result.stdout
    assert "NEW     padiem-mesh-failover.timer" in result.stdout
    assert "CHECK_ONLY: nothing was written" in result.stdout
    assert list(units.iterdir()) == []
    assert not (tmp_path / "release").exists()


@needs_bash
def test_check_mode_shows_a_difference_for_an_existing_unit_and_keeps_it(layout):
    _, units, base = layout
    existing = units / "padiem-mesh-failover.service"
    existing.write_text("[Service]\nExecStart=/bin/true\n", encoding="utf-8")
    result = run_installer(*base)
    assert result.returncode == 0, result.stderr
    assert "EXISTS  padiem-mesh-failover.service" in result.stdout
    assert "-ExecStart=/bin/true" in result.stdout
    assert existing.read_text(encoding="utf-8") == "[Service]\nExecStart=/bin/true\n"


@needs_bash
def test_stage_renders_every_placeholder(layout):
    tmp_path, _, base = layout
    out = tmp_path / "staged"
    result = run_installer("--stage", posix(out), "--units", "both", *base)
    assert result.returncode == 0, result.stderr
    names = sorted(p.name for p in out.iterdir())
    assert names == ["padiem-mesh-failover.service", "padiem-mesh-failover.timer",
                     "padiem-oracle-mesh-executor.service"]
    for path in out.iterdir():
        assert "@" not in path.read_text(encoding="utf-8").replace("%", ""), path.name
    supervisor = (out / "padiem-mesh-failover.service").read_text(encoding="utf-8")
    assert f"User=svc" in supervisor
    assert posix(tmp_path / "release") + "/venv/bin/python -m kagent.local_agent_mesh_failover" in supervisor
    assert "EnvironmentFile=" + posix(tmp_path / "env") + "/failover.env" in supervisor
    again = run_installer("--stage", posix(out), *base)
    assert again.returncode == 3


@needs_bash
def test_apply_needs_the_confirmation_and_never_overwrites(layout):
    _, units, base = layout
    refused = run_installer("--apply", *base)
    assert refused.returncode == 4
    assert list(units.iterdir()) == []
    env = {"PADIEM_FAILOVER_INSTALL_CONFIRM": "I-HAVE-APPROVAL"}
    placed = run_installer("--apply", *base, env=env)
    assert placed.returncode == 0, placed.stderr
    assert "NOT DONE" in placed.stdout
    assert sorted(p.name for p in units.iterdir()) == [
        "padiem-mesh-failover.service", "padiem-mesh-failover.timer"]
    kept = (units / "padiem-mesh-failover.timer").read_text(encoding="utf-8")
    second = run_installer("--apply", *base, env=env)
    assert second.returncode == 3
    assert (units / "padiem-mesh-failover.timer").read_text(encoding="utf-8") == kept


@needs_bash
def test_bad_inputs_are_refused_before_anything_is_rendered(layout):
    tmp_path, units, base = layout
    for args in (
        ["--release-root", "relative/dir", "--env-dir", "/e", "--log-dir", "/l", "--user", "svc"],
        ["--release-root", "/r/../x", "--env-dir", "/e", "--log-dir", "/l", "--user", "svc"],
        ["--release-root", "/r s", "--env-dir", "/e", "--log-dir", "/l", "--user", "svc"],
        ["--release-root", "/r", "--env-dir", "/e", "--log-dir", "/l", "--user", "Bad User"],
        base + ["--units", "everything"],
        base + ["--surprise"],
    ):
        result = run_installer(*args)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
    assert list(units.iterdir()) == []
