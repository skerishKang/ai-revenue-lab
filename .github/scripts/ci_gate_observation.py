"""Read-only, non-blocking snapshot of selected CI workflow results."""
from __future__ import annotations

import html
import json
import os
from pathlib import Path
import urllib.parse
import urllib.request

WORKFLOWS = (
    "b62-padiem-chat-ci.yml",
    "b62-browser-qa-unified.yml",
    "padiem-ai-engine-ci.yml",
    "validate-b54-kagent.yml",
)


def verdict(rows):
    """Never report green for missing selection evidence or unfinished work."""
    states = []
    for row in rows:
        if row.get("selected") is False:
            states.append("skipped" if row.get("reason") else "incomplete")
        elif row.get("selected") is not True or row.get("status") != "completed":
            states.append("incomplete")
        else:
            result = row.get("conclusion")
            states.append(result if result in {"success", "failure", "cancelled"} else "incomplete")
    if not states:
        return "incomplete"
    for state in ("failure", "cancelled", "incomplete", "success"):
        if state in states:
            return state
    return "skipped"


def evidence_status(rows):
    return "incomplete" if not rows or any(verdict([row]) == "incomplete" for row in rows) else "complete"


def latest_run(runs, head_sha, pr_number):
    matching = [run for run in runs if run.get("head_sha") == head_sha
                and any(pr.get("number") == pr_number for pr in run.get("pull_requests", [])
                        if isinstance(pr, dict))]
    return max(matching, key=lambda run: (run.get("id", 0), run.get("run_attempt", 0)), default=None)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_pages(path, key):
    """Fetch all pages, failing closed if the endpoint or response is invalid."""
    items = []
    page = 1
    while True:
        separator = "&" if "?" in path else "?"
        url = "https://api.github.com" + path + separator + f"per_page=100&page={page}"
        request = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
        token = os.environ.get("GITHUB_TOKEN")
        if token:
            request.add_header("Authorization", "Bearer " + token)
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
            data = json.load(response)
        batch = data[key]
        if not isinstance(batch, list):
            raise ValueError("invalid API result")
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def snapshot(repository, head_sha, pr_number):
    """A run proves execution; its absence cannot prove an intentional skip."""
    rows = []
    for workflow in WORKFLOWS:
        try:
            query = urllib.parse.urlencode({"event": "pull_request", "head_sha": head_sha})
            path = f"/repos/{repository}/actions/workflows/{workflow}/runs?{query}"
            runs = fetch_pages(path, "workflow_runs")
            run = latest_run(runs, head_sha, pr_number)
            if run is None:
                rows.append({"workflow": workflow, "selected": None, "reason": "no matching run; selection not proven"})
            else:
                rows.append({"workflow": workflow, "job": "workflow result", "selected": True,
                             "status": run.get("status"), "conclusion": run.get("conclusion"),
                             "run_id": run.get("id"), "attempt": run.get("run_attempt")})
                jobs_path = (f"/repos/{repository}/actions/runs/{run['id']}"
                             f"/attempts/{run['run_attempt']}/jobs")
                jobs = fetch_pages(jobs_path, "jobs")
                if not jobs:
                    rows.append({"workflow": workflow, "selected": None, "reason": "job results unavailable"})
                for job in jobs:
                    skipped = job.get("conclusion") == "skipped"
                    rows.append({"workflow": workflow, "job": job.get("name", "unknown"),
                                 "selected": None if skipped else True,
                                 "status": job.get("status"), "conclusion": job.get("conclusion"),
                                 "reason": "skip reason not proven" if skipped else "",
                                 "run_id": run.get("id"), "attempt": run.get("run_attempt")})
        except Exception:
            # API errors may contain request details; never echo them.
            rows.append({"workflow": workflow, "selected": None, "reason": "API evidence unavailable"})
    return rows


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    head = event["pull_request"]["head"]["sha"]
    rows = snapshot(os.environ["GITHUB_REPOSITORY"], head, event["pull_request"]["number"])
    result = verdict(rows)
    lines = ["## CI gate observation (non-blocking)", "", f"Head: `{head}`",
             f"Snapshot verdict: **{result}**", f"Evidence: **{evidence_status(rows)}**",
             "", "| Workflow | Job | Selection / result | Run / attempt |",
             "| --- | --- | --- | --- |"]
    for row in rows:
        result_text = row.get("reason") or row.get("conclusion") or row.get("status", "unknown")
        job = html.escape(str(row.get("job", "-"))).replace("|", "&#124;").replace("\n", " ")
        run = f"{row.get('run_id', '-')} / {row.get('attempt', '-')}"
        lines.append(f"| `{row['workflow']}` | {job} | {result_text} | {run} |")
    lines.extend(["", "Snapshot only: missing runs are unknown, not a proven skip. "
                  "No required checks or selection rules are changed."])
    summary = "\n".join(lines) + "\n"
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
        output.write(summary)


if __name__ == "__main__":
    main()
