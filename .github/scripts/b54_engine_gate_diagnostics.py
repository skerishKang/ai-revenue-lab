"""Read-only, secret-free diagnostics for a completed B54 Engine gate run.

The trusted workflow_run watcher fetches job and step metadata for the original
run attempt. This module never reads raw deploy logs or calls any remote API.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
from typing import Any

SHA_PATTERN = re.compile(r"[a-f0-9]{40}\Z")
STEP_PATTERN = re.compile(r"[A-Za-z0-9 _.,:/()-]{1,120}\Z")
CONCLUSIONS = {
    "success", "failure", "cancelled", "skipped", "neutral",
    "timed_out", "action_required", "stale", "unknown",
}
BAD = {"failure", "cancelled", "timed_out", "action_required", "stale"}
EXPECTED_JOBS = (
    "deploy-production-engine",
    "smoke-idempotency",
    "rollback-production-engine",
)


def safe_step(value: Any) -> str:
    """Only fixed-format step labels; never echo an arbitrary API field."""
    if isinstance(value, str) and STEP_PATTERN.fullmatch(value):
        return value.replace(" ", "_")
    return "UNRECORDED"


def _conclusion(value: Any) -> str:
    return value if isinstance(value, str) and value in CONCLUSIONS else "unknown"


def _jobs(envelope: Any) -> tuple[list[dict[str, Any]] | None, int | None]:
    """Accept a single REST response or gh api --paginate --slurp responses."""
    pages = envelope if isinstance(envelope, list) else [envelope]
    if not pages or not all(isinstance(page, dict) for page in pages):
        return None, None
    collected: list[dict[str, Any]] = []
    total: int | None = None
    ids: set[int] = set()
    for page in pages:
        rows = page.get("jobs")
        if not isinstance(rows, list):
            return None, None
        if isinstance(page.get("total_count"), int) and page["total_count"] >= 0:
            total = page["total_count"] if total is None else max(total, page["total_count"])
        for job in rows:
            if not isinstance(job, dict):
                return None, None
            job_id = job.get("id")
            if isinstance(job_id, int) and job_id in ids:
                continue
            if isinstance(job_id, int):
                ids.add(job_id)
            collected.append(job)
    return collected, total


def render(
    envelope: Any,
    *,
    run_id: int,
    attempt: int,
    run_conclusion: str,
    head_sha: str,
) -> list[str]:
    """Emit bounded, unambiguous lines, including zero-job and missing-step cases."""
    if not isinstance(run_id, int) or run_id < 1:
        raise ValueError("invalid run id")
    if not isinstance(attempt, int) or attempt < 1:
        raise ValueError("invalid attempt")
    sha = head_sha if isinstance(head_sha, str) and SHA_PATTERN.fullmatch(head_sha) else "INVALID"
    outcome = _conclusion(run_conclusion)
    lines = [
        "B54_GATE_RUN_ID=" + str(run_id),
        "B54_GATE_ATTEMPT=" + str(attempt),
        "B54_GATE_RUN_CONCLUSION=" + outcome,
        "B54_GATE_TARGET_SHA=" + sha,
        # Dispatch input is not exposed by the completed-run REST payload.
        "B54_GATE_SHA_SOURCE=WORKFLOW_RUN_HEAD_SHA_NOT_VERIFIED_DISPATCH_INPUT",
    ]
    jobs, total = _jobs(envelope)
    if jobs is None:
        return lines + [
            "B54_GATE_JOBS=UNAVAILABLE",
            "B54_GATE_FAILURE=job:UNRECORDED step:UNRECORDED reason:JOBS_API_INVALID",
        ]
    if not jobs:
        reason = "JOBS_API_INCOMPLETE" if total else "RUN_WITHOUT_JOBS"
        return lines + [
            "B54_GATE_JOBS=NONE",
            "B54_GATE_FAILURE=job:UNRECORDED step:UNRECORDED reason:" + reason,
        ]

    lines.append("B54_GATE_JOB_COUNT=" + str(len(jobs)))
    failures: list[str] = []
    observed: set[str] = set()
    for name in EXPECTED_JOBS:
        named = [item for item in jobs if item.get("name") == name]
        if not named:
            lines.append("B54_GATE_JOB_" + name.upper().replace("-", "_") + "=UNRECORDED")
            continue
        job = named[-1]
        observed.add(name)
        job_result = _conclusion(job.get("conclusion"))
        lines.append("B54_GATE_JOB_" + name.upper().replace("-", "_") + "=" + job_result)
        if job_result not in BAD:
            continue

        steps = job.get("steps")
        failed_steps = [
            step for step in (steps if isinstance(steps, list) else [])
            if isinstance(step, dict) and _conclusion(step.get("conclusion")) in BAD
        ]
        if failed_steps:
            for step in failed_steps:
                failures.append(
                    "B54_GATE_FAILURE=job:" + name
                    + " step:" + safe_step(step.get("name"))
                    + " reason:STEP_" + _conclusion(step["conclusion"]).upper()
                )
        else:
            # Runner/env approval/cancellation cannot be distinguished from
            # metadata alone. Report the observed absence, never speculate.
            reason = "JOB_NOT_STARTED" if not job.get("started_at") else "JOB_WITHOUT_FAILED_STEP"
            failures.append(
                "B54_GATE_FAILURE=job:" + name
                + " step:UNRECORDED reason:" + reason
            )
    if not failures and outcome in BAD:
        failures.append(
            "B54_GATE_FAILURE=job:UNRECORDED step:UNRECORDED reason:"
            + ("EXPECTED_JOBS_MISSING" if len(observed) < len(EXPECTED_JOBS)
               else "RUN_FAILED_WITHOUT_FAILED_JOB")
        )
    lines.extend(failures or ["B54_GATE_FAILURE=NONE"])
    return lines


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser()
    cli.add_argument("--jobs", required=True, type=Path)
    cli.add_argument("--run-id", required=True, type=int)
    cli.add_argument("--attempt", required=True, type=int)
    cli.add_argument("--conclusion", required=True)
    cli.add_argument("--head-sha", required=True)
    args = cli.parse_args(argv)
    try:
        payload = json.loads(args.jobs.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        payload = None
    lines = render(
        payload,
        run_id=args.run_id,
        attempt=args.attempt,
        run_conclusion=args.conclusion,
        head_sha=args.head_sha,
    )
    for line in lines:
        print(line)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write("\n".join(lines) + "\n")
    return 1 if "B54_GATE_JOBS=UNAVAILABLE" in lines else 0


if __name__ == "__main__":
    raise SystemExit(main())
