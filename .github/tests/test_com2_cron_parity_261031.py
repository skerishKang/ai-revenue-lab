"""Cloudflare Chat crons versus the COM2 systemd timer package.

The cutover replaces the Worker's scheduled lane with a host timer, so the two
sides must stay matched. This test reads only what the repository declares --

* the ``crons`` entries of the Chat wrangler configs,
* the Worker's ``scheduled()`` dispatch,
* the mapping and units under ``deploy/host-com2/cron/``,

-- and fails when any of them drifts. The deployed trigger is still confirmed
against the dashboard at cutover; ``cron_parity.json`` records the mapping and
the installer still refuses to render without the period supplied at install
time.

No host is contacted, nothing is installed and no timer is started.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHAT = ROOT / "apps" / "padiem-chat"
CRON = ROOT / "deploy" / "host-com2" / "cron"
MANIFEST = json.loads((CRON / "cron_parity.json").read_text(encoding="utf-8"))
JOBS = MANIFEST["jobs"]
WORKER_TASKS = MANIFEST["worker_tasks"]


def worker_crons() -> list[tuple[str, str]]:
    """Every ``crons = [...]`` value in the Chat wrangler configs."""

    found: list[tuple[str, str]] = []
    for config in sorted(CHAT.glob("wrangler*.toml")):
        text = config.read_text(encoding="utf-8")
        # Matches multi-line arrays: [^\]] spans newlines on purpose.
        match = re.search(r"^crons\s*=\s*\[(.*?)\]", text, re.M | re.S)
        if match is None:
            continue
        found.extend(
            (config.name, value) for value in re.findall(r'"([^"]+)"', match.group(1))
        )
    return found


def scheduled_calls() -> set[str]:
    """The functions ``Default.scheduled()`` actually dispatches to."""

    text = (CHAT / "worker.py").read_text(encoding="utf-8")
    body = re.search(r"async def scheduled\(.*?\n\n", text, re.S)
    assert body, "worker.py has no scheduled handler"
    return set(re.findall(r"await\s+(\w+)\(", body.group(0)))


def job_entries(job: dict) -> dict[str, str]:
    """Every local entry and its command in one timer job."""

    entries = {job["local_entry"]: job["command"]}
    for extra in job.get("also_runs", []):
        entries[extra["local_entry"]] = extra["command"]
    return entries


def test_the_manifest_is_one_job_per_timer():
    timers = {path.name for path in CRON.glob("*.timer.template")}
    services = {path.name for path in CRON.glob("*.service.template")}

    assert {job["timer_template"] for job in JOBS} == timers
    assert {job["service_template"] for job in JOBS} == services
    assert len({job["unit_prefix"] for job in JOBS}) == len(JOBS)


def test_every_source_declared_worker_cron_maps_to_a_timer():
    declared = [cron for _name, cron in worker_crons()]
    jobs = {job["id"]: job for job in JOBS}
    task_crons = [task["cron"] for task in WORKER_TASKS]

    # Each source declaration is recorded once; a task may share the daily
    # trigger, but every task must name a real COM2 timer job and command.
    assert len(declared) == len(set(declared))
    assert sorted(set(declared)) == sorted(set(task_crons)), (
        f"declared={declared} mapped={task_crons}"
    )
    for task in WORKER_TASKS:
        assert task["com2_job"] in jobs, task
        entries = job_entries(jobs[task["com2_job"]])
        assert entries.get(task["com2_entry"]) == task["com2_command"], task


def test_the_scheduled_handler_dispatches_only_mapped_jobs():
    handlers = {task["handler"] for task in WORKER_TASKS}
    assert scheduled_calls() == handlers


def test_com2_only_entries_have_no_cloudflare_side():
    mapped = {
        (task["com2_job"], task["com2_entry"])
        for task in WORKER_TASKS
    }
    com2_only_count = 0
    for job in JOBS:
        entries = job_entries(job)
        claimed = {entry for job_id, entry in mapped if job_id == job["id"]}
        com2_only = set(job.get("com2_only_entries", []))
        assert com2_only <= set(entries), job["id"]
        assert com2_only.isdisjoint(claimed), job["id"]
        assert set(entries) - claimed == com2_only, job["id"]
        com2_only_count += len(com2_only)
    assert com2_only_count, "the expired purge entry stays COM2-only"


def test_the_timer_reads_the_expression_as_utc():
    assert MANIFEST["timezone"] == "UTC"
    for job in JOBS:
        timer = (CRON / job["timer_template"]).read_text(encoding="utf-8")
        # Cloudflare cron expressions are UTC. Without this, systemd evaluates
        # the same expression in the host's local time (KST, +9h).
        assert "Timezone=UTC" in timer
        calendars = [
            line for line in timer.splitlines() if line.startswith("OnCalendar=")
        ]
        # The period is dashboard-owned, so no literal may be baked in.
        assert calendars == ["OnCalendar=@CRON_SCHEDULE@"]


def test_the_profiles_use_the_manifest_unit_prefix():
    units = {}
    for profile in ("staging", "production"):
        text = (CRON / "profiles" / f"{profile}.conf").read_text(encoding="utf-8")
        match = re.search(r"^UNIT_NAME=(\S+)$", text, re.M)
        assert match, profile
        units[profile] = match.group(1)
        assert units[profile].startswith(tuple(job["unit_prefix"] for job in JOBS))
    assert units["staging"] != units["production"]


def test_the_service_runs_the_same_local_entry():
    source = (CHAT / "app" / "local_cron.py").read_text(encoding="utf-8")
    assert "def run_once" in source and "def main(" in source

    runner = (CRON / "run-cron.sh").read_text(encoding="utf-8")
    assert "-m app.local_cron --once" in runner
    automation = next(job for job in JOBS if job["id"] == "automation_tick")
    assert automation["local_entry"] == "app.local_cron"
    for entry, command in job_entries(automation).items():
        assert entry in command


def test_the_expired_purge_job_runs_its_own_local_entries():
    purge = next(job for job in JOBS if job["id"] == "expired_purge")
    entries = job_entries(purge)
    assert entries == {
        "app.expired_purge": "python -m app.expired_purge --once",
        "app.retention_purge": "python -m app.retention_purge --once",
    }
    assert purge["local_entry"] == "app.expired_purge"
    assert purge["command"] == "python -m app.expired_purge --once"

    source = (CHAT / "app" / "expired_purge.py").read_text(encoding="utf-8")
    assert "def run_once" in source and "def main(" in source
    # The purge carries its own target list; it must not infer it.
    assert "PURGE_TARGETS" in source
    retention = (CHAT / "app" / "retention_purge.py").read_text(encoding="utf-8")
    assert "def run_once" in retention and "def main(" in retention
    assert "RETENTION_TARGETS" in retention

    runner = (CRON / "run-expired-purge.sh").read_text(encoding="utf-8")
    assert "-m app.expired_purge --once" in runner
    assert "-m app.retention_purge --once" in runner
    assert "-m app.local_cron" not in runner

    installer = (CRON / "install-cron.sh").read_text(encoding="utf-8")
    assert "run-expired-purge.sh" in installer
    assert "padiem-chat-expired-purge.service.template" in installer
    assert "padiem-chat-expired-purge.timer.template" in installer

    readme = (CRON / "README.md").read_text(encoding="utf-8")
    assert "expired_purge" in readme
    assert "not installed" in readme.lower()


def test_the_package_states_the_utc_rule():
    readme = (CRON / "README.md").read_text(encoding="utf-8")
    assert "Timezone=UTC" in readme
    assert "dashboard" in readme
