"""Secrets-free job/step diagnostics for the protected Engine deployment gate.

The GitHub Actions jobs API contains job and step metadata, not private Worker
configuration. This module accepts no release credentials and reads no raw logs.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
from typing import Any

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _./()=-]{0,100}\Z")
_FAILURES = {"failure", "cancelled", "timed_out", "action_required"}
_RESULTS = _FAILURES | {"success", "skipped", "neutral", "unknown"}
_DEPLOY_JOBS = ("deploy-production-engine", "smoke-idempotency", "rollback-production-engine")


def _bounded(value: Any) -> str:
    """Never copy arbitrary API text into a published summary."""
    return value.replace(" ", "_") if isinstance(value, str) and _SAFE.fullmatch(value) else "UNRECORDED"


def render(payload: Any, *, target_sha: str, outcomes: dict[str, str]) -> list[str]:
    """One factual status and (when possible) failed job/step, no guessed cause."""
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        return ["B54_GATE_DIAGNOSTIC=INVALID_JOBS_API"]
    lines = [
        "B54_GATE_TARGET_SHA=" + (target_sha if _SHA.fullmatch(target_sha or "") else "INVALID"),
        "B54_GATE_DIAGNOSTIC=JOBS_API_READ",
    ]
    for name in _DEPLOY_JOBS:
        status = outcomes.get(name)
        lines.append("B54_GATE_" + name.upper().replace("-", "_") + "_RESULT="
                     + (status if status in _RESULTS else "unknown"))
    failed = []
    for job in jobs:
        if not isinstance(job, dict) or job.get("name") not in _DEPLOY_JOBS:
            continue
        result = job.get("conclusion")
        if result not in _FAILURES:
            continue
        name = job["name"]
        steps = job.get("steps") if isinstance(job.get("steps"), list) else []
        broken = [step for step in steps if isinstance(step, dict)
                  and step.get("conclusion") in _FAILURES]
        if broken:
            for step in broken:
                failed.append("B54_GATE_FAILURE=job:" + name
                              + " step:" + _bounded(step.get("name"))
                              + " reason:STEP_" + step["conclusion"].upper())
        else:
            never_started = not job.get("started_at")
            why = "JOB_NOT_STARTED" if never_started else "JOB_WITHOUT_FAILED_STEP"
            failed.append("B54_GATE_FAILURE=job:" + name + " step:UNRECORDED reason:" + why)
    if not failed:
        missing = [name for name in _DEPLOY_JOBS if outcomes.get(name) in _FAILURES]
        if missing:
            failed = ["B54_GATE_FAILURE=job:" + name
                      + " step:UNRECORDED reason:JOBS_API_INCOMPLETE" for name in missing]
        else:
            failed = ["B54_GATE_FAILURE=NONE"]
    return lines + failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs", type=Path, required=True)
    parser.add_argument("--target-sha", required=True)
    parser.add_argument("--deploy-result", required=True)
    parser.add_argument("--smoke-result", required=True)
    parser.add_argument("--rollback-result", required=True)
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.jobs.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        payload = None
    lines = render(payload, target_sha=args.target_sha, outcomes={
        "deploy-production-engine": args.deploy_result,
        "smoke-idempotency": args.smoke_result,
        "rollback-production-engine": args.rollback_result,
    })
    for line in lines:
        print(line)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as summary:
            summary.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
