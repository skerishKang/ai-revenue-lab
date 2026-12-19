#!/usr/bin/env python3
"""Daily ledger of main-branch jobs whose conclusion keeps alternating.

Scope (record only; nothing is rerun or disabled):
- Runs are read from the Actions API for the recent window.
- Only main-branch runs with a success/failure conclusion are counted.
  Cancelled runs are excluded because superseded-head cancellation writes
  misleading job conclusions into the record.
- Job histories are fetched for workflows that had a failure run in the
  window or whose run conclusions alternated. This keeps the API volume
  bounded while still covering every workflow that can currently produce
  an alternating job.
- A job is a candidate when it has at least one success and one failure
  and its conclusion changed at least twice in start order.

The script writes a Markdown table. It never reruns, cancels, or edits
any workflow run or test.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_BASE = "https://api.github.com"
MIN_TRANSITIONS = 2
FETCH_WORKERS = 8
PAGE_SIZE = 100


def parse_ts(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))


def transitions(sequence):
    return sum(1 for a, b in zip(sequence, sequence[1:]) if a != b)


def select_target_workflows(runs):
    """Workflow paths worth fetching job histories for."""
    by_path = {}
    for run in runs:
        if run.get("head_branch") != "main":
            continue
        if run.get("conclusion") not in ("success", "failure"):
            continue
        by_path.setdefault(run.get("path") or "", []).append(run)
    targets = set()
    for path, group in by_path.items():
        ordered = sorted(group, key=lambda r: r.get("created_at") or "")
        seq = [r["conclusion"] for r in ordered]
        if "failure" in seq or transitions(seq) >= MIN_TRANSITIONS:
            targets.add(path)
    return targets


def build_rows(runs, jobs_by_run):
    """Candidate rows from runs plus their job records."""
    groups = {}
    jobs_scanned = 0
    for run in runs:
        if run.get("head_branch") != "main":
            continue
        if run.get("conclusion") not in ("success", "failure"):
            continue
        for job in jobs_by_run.get(str(run["id"]), []):
            if job.get("conclusion") not in ("success", "failure"):
                continue
            if not job.get("started_at"):
                continue
            jobs_scanned += 1
            key = (
                run.get("path") or "",
                run.get("name") or "",
                job.get("name") or "",
            )
            groups.setdefault(key, []).append(
                (job["started_at"], job["conclusion"])
            )
    rows = []
    for (path, workflow_name, job_name), entries in groups.items():
        entries.sort(key=lambda item: item[0])
        seq = [conclusion for _, conclusion in entries]
        success = seq.count("success")
        failure = seq.count("failure")
        changed = transitions(seq)
        if success >= 1 and failure >= 1 and changed >= MIN_TRANSITIONS:
            rows.append(
                {
                    "workflow_path": path,
                    "workflow_name": workflow_name,
                    "job": job_name,
                    "success": success,
                    "failure": failure,
                    "transitions": changed,
                    "total": len(seq),
                }
            )
    rows.sort(
        key=lambda r: (-r["transitions"], -r["failure"], r["workflow_path"], r["job"])
    )
    return rows, jobs_scanned


def render_markdown(rows, stats, window_start, window_end):
    lines = [
        "# CI flake ledger",
        "",
        f"- Window (UTC): {window_start} .. {window_end}",
        f"- Main runs scanned: {stats['main_runs']}",
        f"- Target workflows job-scanned: {stats['target_workflows']}",
        f"- Job records scanned: {stats['jobs_scanned']}",
        "- Rule: main branch, cancelled runs excluded, success and failure "
        "both present, conclusion changed at least twice.",
        "- Record only: no rerun, no cancellation, no test change.",
        "",
    ]
    if not rows:
        lines.append("No candidates in this window.")
        lines.append("")
        return "\n".join(lines)
    lines.append(
        "| Workflow | Job | Success | Failure | Transitions | Failure rate |"
    )
    lines.append("|---|---|---:|---:|---:|---:|")
    for row in rows:
        rate = row["failure"] / row["total"] if row["total"] else 0.0
        lines.append(
            f"| {row['workflow_path']} | {row['job']} | {row['success']} "
            f"| {row['failure']} | {row['transitions']} | {rate:.1%} |"
        )
    lines.append("")
    return "\n".join(lines)


def api_get(path, token, tries=4):
    url = f"{API_BASE}/{path}"
    for attempt in range(tries):
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ci-flake-ledger",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code in (403, 429) and attempt < tries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            raise
        except Exception:
            if attempt < tries - 1:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"API request failed: {path}")


def fetch_runs(repo, token, window_start, window_end):
    """All runs in the window, fetched in daily slices (page cap safe)."""
    runs = {}
    day_start = window_start
    while day_start < window_end:
        day_end = min(day_start + timedelta(days=1), window_end)
        page = 1
        while True:
            query = (
                f"repos/{repo}/actions/runs?per_page={PAGE_SIZE}&page={page}"
                f"&created={day_start.strftime('%Y-%m-%dT%H:%M:%SZ')}"
                f"..{day_end.strftime('%Y-%m-%dT%H:%M:%SZ')}"
            )
            batch = api_get(query, token).get("workflow_runs") or []
            if not batch:
                break
            for run in batch:
                created = parse_ts(run.get("created_at"))
                if created and window_start <= created <= window_end:
                    runs[run["id"]] = run
            if len(batch) < PAGE_SIZE:
                break
            page += 1
        day_start = day_end
    return sorted(runs.values(), key=lambda r: (r.get("created_at") or "", r["id"]))


def fetch_jobs(repo, token, run_id):
    jobs = []
    page = 1
    while True:
        data = api_get(
            f"repos/{repo}/actions/runs/{run_id}/jobs?per_page={PAGE_SIZE}&page={page}",
            token,
        )
        batch = data.get("jobs") or []
        jobs.extend(batch)
        if len(jobs) >= (data.get("total_count") or len(batch)) or len(batch) < PAGE_SIZE:
            return jobs
        page += 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--out", default="ci-flake-ledger.md")
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be at least 1")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        print("GH_TOKEN or GITHUB_TOKEN is required", file=sys.stderr)
        return 2

    window_end_dt = datetime.now(timezone.utc).replace(microsecond=0)
    window_start_dt = window_end_dt - timedelta(days=args.days)
    runs = fetch_runs(args.repo, token, window_start_dt, window_end_dt)
    main_runs = [r for r in runs if r.get("head_branch") == "main"]
    targets = select_target_workflows(runs)
    fetch_ids = [
        r["id"]
        for r in main_runs
        if r.get("path") in targets and r.get("conclusion") in ("success", "failure")
    ]
    jobs_by_run = {}
    with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
        futures = {pool.submit(fetch_jobs, args.repo, token, rid): rid for rid in fetch_ids}
        for future in as_completed(futures):
            rid = futures[future]
            try:
                jobs_by_run[str(rid)] = future.result()
            except Exception as error:  # keep the ledger going; record the gap
                print(f"job fetch failed for run {rid}: {error}", file=sys.stderr)
                jobs_by_run[str(rid)] = []
    rows, jobs_scanned = build_rows(runs, jobs_by_run)
    stats = {
        "main_runs": len(main_runs),
        "target_workflows": len(targets),
        "jobs_scanned": jobs_scanned,
    }
    text = render_markdown(
        rows,
        stats,
        window_start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        window_end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
