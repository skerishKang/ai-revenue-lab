"""Read-only, non-blocking snapshot of selected CI workflow results."""
from __future__ import annotations

import html
import io
import json
import os
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
import zipfile

BROWSER_QA_WORKFLOW = "b62-browser-qa-unified.yml"
WORKFLOWS = (
    "b62-padiem-chat-ci.yml",
    BROWSER_QA_WORKFLOW,
    "padiem-ai-engine-ci.yml",
    "validate-b54-kagent.yml",
)

EXPECTED_JOBS = {
    "b62-padiem-chat-ci.yml": frozenset({
        "b62-static-ui", "b62-registry-contract", "b62-ui-contract-tests",
        "b62-ui-mixed-tests", "b62-tests-only-tests", "b62-source-read-tests",
        "b62-chat-pytest", "b62-date-golden-contract", "b62-test",
        "chat-merge-gate",
        "b62-core-parser-focused", "b62-b14-attempt-focused", "b62-full-suite",
        "b62-worker-suite", "b14-multimodal-test", "engine-full-regression",
        "b14-full-regression", "grade-live-smoke",
    }),
    BROWSER_QA_WORKFLOW: frozenset({
        "qa-shell-visual", "qa-session-conversation", "qa-project-workspace",
        "qa-content-tools", "qa-a11y-contract",
    }),
}

# API names are workflow job names, not IDs; matrix order is job-index order.
JOB_NAMES = {
    "b62-padiem-chat-ci.yml": {
        "registry-ci-plan": ("B14 changeset classifier (fail-closed)",),
        "b62-static-ui": ("B62 static UI fast checks",),
        "b62-registry-contract": ("B62 B14 registry-only contract",),
        "b62-ui-contract-tests": ("B62 static UI contract pytest",),
        "b62-ui-mixed-tests": ("B62 UI-mixed focused pytest",),
        "b62-tests-only-tests": ("B62 tests-only changed pytest",),
        "b62-source-read-tests": ("B62 source-reading pytest",),
        "b62-chat-pytest": tuple(f"B62 Chat full pytest (app change) {n}/4" for n in (1, 2, 3, 4)),
        "b62-date-golden-contract": ("B62 date-dependent golden contract",),
        "b62-test": ("b62-test",),
        "chat-merge-gate": ("Chat merge gate",),
        "b62-core-parser-focused": ("B62 focused independent Core",),
        "b62-b14-attempt-focused": ("B62 B14 attempt-policy focused tests",),
        "b62-full-suite": ("B62 full regression",),
        "b62-worker-suite": ("B62 Worker/Pyodide contract",),
        "b14-multimodal-test": ("b14-multimodal-test",),
        "engine-full-regression": ("Engine full regression (nightly/manual baseline)",),
        "b14-full-regression": ("B14 full regression (nightly/manual baseline)",),
        "grade-live-smoke": tuple(f"Grade live smoke ({tier})" for tier in ("free", "plus", "pro", "max")),
    },
    BROWSER_QA_WORKFLOW: {
        "plan": ("plan",),
        **{name: (f"B62 group: {name}",) for name in (
            "qa-shell-visual", "qa-session-conversation", "qa-project-workspace",
            "qa-content-tools", "qa-a11y-contract")},
    },
}
PLAN_JOBS = {"b62-padiem-chat-ci.yml": "registry-ci-plan", BROWSER_QA_WORKFLOW: "plan"}
SKIPPED_MATRIX_TEMPLATES = {
    "b62-padiem-chat-ci.yml": {
        "B62 Chat full pytest (app change) ${{ matrix.shard }}/4": "b62-chat-pytest",
        "Grade live smoke (${{ matrix.tier }})": "grade-live-smoke",
    },
}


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


def rows_from_artifacts(documents, identity):
    """Validate plan-only selection evidence without inventing job outcomes."""
    plans, issues = [], []
    for document in documents:
        if (not isinstance(document, dict)
                or set(document) != set(identity) | {"schema_version", "kind", "checks"}
                or type(document.get("schema_version")) is not int
                or document.get("schema_version") != 1
                or any(type(document.get(key)) is not type(value) or document.get(key) != value
                       for key, value in identity.items())
                or document.get("kind") != "plan" or not isinstance(document.get("checks"), list)):
            issues.append({"selected": None, "reason": "invalid artifact identity or schema"})
            continue
        plans.append(document["checks"])
    if len(plans) != 1:
        return issues + [{"selected": None, "reason": "plan unavailable or duplicated"}]
    rows, seen = [], set()
    for item in plans[0]:
        if (not isinstance(item, dict) or not {"check_id", "selected", "reason"} <= set(item)
                or set(item) - {"check_id", "selected", "reason", "expected_instances"}
                or not isinstance(item.get("check_id"), str) or not item["check_id"].strip()
                or type(item.get("selected")) is not bool
                or not isinstance(item.get("reason"), str) or not item["reason"].strip()
                or item["check_id"] in seen):
            issues.append({"selected": None, "reason": "invalid plan selection"})
            continue
        check_id = item["check_id"]
        seen.add(check_id)
        instances = item.get("expected_instances", ["0"])
        if (not isinstance(instances, list) or not instances
                or any(not isinstance(x, str) or not x.strip() for x in instances)
                or len(set(instances)) != len(instances)):
            issues.append({"selected": None, "reason": "invalid expected instances"})
            continue
        names = JOB_NAMES.get(identity.get("workflow"), {}).get(check_id)
        if names is not None and set(instances) != {str(i) for i in range(len(names))}:
            issues.append({"selected": None, "reason": "plan instance set incomplete or unexpected"})
        rows.append({"job": check_id, "workflow": identity["workflow"],
                     "selected": item["selected"], "reason": item["reason"],
                     "expected_instances": instances})
    expected = EXPECTED_JOBS.get(identity.get("workflow"))
    if not seen or expected is not None and seen != expected:
        issues.append({"selected": None, "reason": "plan job set incomplete or unexpected"})
    return rows + issues


def latest_run(runs, head_sha, pr_number):
    matching = [run for run in runs if run.get("head_sha") == head_sha
                and any(pr.get("number") == pr_number for pr in run.get("pull_requests", [])
                        if isinstance(pr, dict))]
    return max(matching, key=lambda run: (run.get("id", 0), run.get("run_attempt", 0)), default=None)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_api_json(path):
    request = urllib.request.Request("https://api.github.com" + path, headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
        return json.load(response)


def fetch_pages(path, key):
    """Fetch all pages, failing closed if the endpoint or response is invalid."""
    items = []
    page = 1
    while True:
        separator = "&" if "?" in path else "?"
        data = fetch_api_json(path + separator + f"per_page=100&page={page}")
        batch = data[key]
        total = data.get("total_count")
        if not isinstance(batch, list) or type(total) is not int or total < 0:
            raise ValueError("invalid API result")
        items.extend(batch)
        if len(batch) < 100:
            if len(items) != total:
                raise ValueError("incomplete API result")
            return items
        page += 1


def pr_has_move_only_label(repository, head_sha, pr_number):
    pr = fetch_api_json(f"/repos/{repository}/pulls/{pr_number}")
    if not isinstance(pr, dict) or type(pr.get("number")) is not int or pr["number"] != pr_number:
        raise ValueError("invalid PR identity")
    head, labels = pr.get("head"), pr.get("labels")
    if not isinstance(head, dict) or head.get("sha") != head_sha:
        raise ValueError("PR head does not match")
    if not isinstance(labels, list) or any(
        not isinstance(label, dict) or not isinstance(label.get("name"), str) or not label["name"].strip()
        for label in labels
    ):
        raise ValueError("invalid PR labels")
    return any(label["name"].casefold() == "move-only" for label in labels)


def unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def reject_json_constant(_value):
    raise ValueError("invalid JSON constant")


def download_artifact_json(repository, artifact_id):
    """Follow only trusted storage redirects without forwarding credentials."""
    if type(artifact_id) is not int or artifact_id <= 0:
        raise ValueError("invalid artifact identifier")
    url = f"https://api.github.com/repos/{repository}/actions/artifacts/{artifact_id}/zip"
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    opener = urllib.request.build_opener(NoRedirect())
    try:
        response = opener.open(urllib.request.Request(url, headers=headers), timeout=20)
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise ValueError("artifact unavailable") from None
        location = exc.headers.get("Location", "")
        parsed = urllib.parse.urlsplit(location)
        host = parsed.hostname or ""
        if (parsed.scheme != "https" or not host.endswith(".blob.core.windows.net")
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            raise ValueError("untrusted artifact location") from None
        response = opener.open(urllib.request.Request(location), timeout=20)
    with response:
        payload = response.read(1_048_577)
    if len(payload) > 1_048_576:
        raise ValueError("artifact too large")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = archive.infolist()
        if len(members) != 1 or members[0].filename != "ci-gate-record.json" or members[0].file_size > 262_144:
            raise ValueError("invalid artifact contents")
        return json.loads(archive.read(members[0]), object_pairs_hook=unique_json_object,
                          parse_constant=reject_json_constant)


def artifact_documents(repository, identity):
    """None means proven absence; malformed or unavailable evidence stays invalid."""
    path = f"/repos/{repository}/actions/runs/{identity['run_id']}/artifacts"
    artifacts = fetch_pages(path, "artifacts")
    if any(not isinstance(item, dict) or not isinstance(item.get("name"), str)
           or not item["name"].strip() for item in artifacts):
        raise ValueError("invalid artifact listing")
    suffix = f"-{identity['run_attempt']}"
    matching = [item for item in artifacts if isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and item["name"].startswith("ci-gate-v1-") and item["name"].endswith(suffix)]
    if not matching:
        # A failed-jobs rerun can retain only earlier-attempt artifacts. Never
        # borrow them or infer a clean legacy fallback from their absence here.
        if any(isinstance(item, dict) and isinstance(item.get("name"), str)
               and item["name"].startswith("ci-gate-v1-") for item in artifacts):
            raise ValueError("only artifacts from another attempt are available")
        return None
    documents = []
    for artifact in matching:
        try:
            if artifact.get("expired") is not False:
                raise ValueError("artifact expired")
            documents.append(download_artifact_json(repository, artifact.get("id")))
        except Exception:
            documents.append(None)
    return documents


def artifact_matched_run(runs, repository, workflow, head_sha, pr_number):
    """An exact artifact identity can bind an otherwise unassociated run."""
    candidates = sorted((run for run in runs if run.get("head_sha") == head_sha),
                        key=lambda run: (run.get("id", 0), run.get("run_attempt", 0)), reverse=True)
    for run in candidates:
        associated = run.get("pull_requests") or []
        if any(isinstance(pr, dict) and pr.get("number") == pr_number for pr in associated):
            return run, None
        if associated:
            continue
        identity = {"repository": repository, "pr_number": pr_number, "head_sha": head_sha,
                    "workflow": workflow, "run_id": run["id"], "run_attempt": run["run_attempt"]}
        documents = artifact_documents(repository, identity)
        if documents and any(isinstance(doc, dict) and doc.get("schema_version") == 1
                             and doc.get("kind") == "plan" and all(doc.get(k) == v for k, v in identity.items())
                             for doc in documents):
            return run, documents
        other_identity = {k: v for k, v in identity.items() if k != "pr_number"}
        other_plans = [doc for doc in (documents or []) if isinstance(doc, dict)
                       and doc.get("schema_version") == 1 and doc.get("kind") == "plan"
                       and type(doc.get("pr_number")) is int and doc["pr_number"] != pr_number
                       and all(doc.get(k) == v for k, v in other_identity.items())]
        if len(other_plans) != 1 or len(documents or []) != 1:
            return None, None
        other_pr_identity = {**identity, "pr_number": other_plans[0]["pr_number"]}
        if any(not row.get("job") for row in rows_from_artifacts(documents, other_pr_identity)):
            return None, None
    return None, None


def reconcile_jobs(workflow, jobs, artifact_rows):
    """Join the plan to API outcomes, requiring all selected instances."""
    reverse = {}
    for check_id, names in JOB_NAMES.get(workflow, {}).items():
        for index, name in enumerate(names):
            reverse.setdefault(name, []).append((check_id, str(index)))
    planned = {row["job"]: row for row in artifact_rows if row.get("job")}
    rows = [row for row in artifact_rows if not row.get("job")]
    seen = set()
    for job in jobs:
        matches = reverse.get(job.get("name"), [])
        template = SKIPPED_MATRIX_TEMPLATES.get(workflow, {}).get(job.get("name"))
        if template is not None:
            plan = planned.get(template)
            if (plan is not None and plan["selected"] is False
                    and job.get("status") == "completed" and job.get("conclusion") == "skipped"):
                matches = [(template, "template")]
        if len(matches) != 1 or matches[0] in seen:
            rows.append({"selected": None, "reason": "unmapped or duplicate API job"})
            continue
        check_id, instance = matches[0]
        seen.add((check_id, instance))
        conclusion = job.get("conclusion")
        if check_id == PLAN_JOBS.get(workflow):
            if job.get("status") != "completed" or conclusion != "success":
                rows.append({"selected": None, "reason": "plan job not successful"})
            continue
        plan = planned.get(check_id)
        if plan is None:
            rows.append({"selected": None, "reason": "API job not planned"})
        elif not plan["selected"]:
            if job.get("status") != "completed" or conclusion != "skipped":
                rows.append({"selected": None, "reason": "unselected API job not skipped"})
        else:
            rows.append({"workflow": workflow, "job": check_id, "instance": instance,
                         "selected": True, "status": job.get("status"),
                         "conclusion": conclusion, "selection_reason": plan["reason"]})
    for check_id, plan in planned.items():
        present = {instance for name, instance in seen if name == check_id}
        if plan["selected"]:
            if present != set(plan["expected_instances"]):
                rows.append({"selected": None, "reason": "API job instance missing or unexpected"})
        else:
            rows.append(plan)
            if present != {"template"} and present != set(plan["expected_instances"]):
                rows.append({"selected": None, "reason": "API skipped instances missing or unexpected"})
    if (PLAN_JOBS.get(workflow), "0") not in seen:
        rows.append({"selected": None, "reason": "API plan job missing"})
    return rows


def snapshot(repository, head_sha, pr_number):
    """A run proves execution; its absence cannot prove an intentional skip."""
    rows = []
    for workflow in WORKFLOWS:
        try:
            query = urllib.parse.urlencode({"event": "pull_request", "head_sha": head_sha})
            path = f"/repos/{repository}/actions/workflows/{workflow}/runs?{query}"
            runs = fetch_pages(path, "workflow_runs")
            if workflow in WORKFLOWS[:2]:
                run, documents = artifact_matched_run(runs, repository, workflow, head_sha, pr_number)
            else:
                run, documents = latest_run(runs, head_sha, pr_number), None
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
                identity = {"repository": repository, "pr_number": pr_number, "head_sha": head_sha,
                            "workflow": workflow, "run_id": run["id"], "run_attempt": run["run_attempt"]}
                if documents is None and workflow in WORKFLOWS[:2]:
                    try:
                        documents = artifact_documents(repository, identity)
                    except Exception:
                        rows.append({"workflow": workflow, "selected": None, "reason": "artifact evidence unavailable"})
                move_only = False
                if documents is not None and workflow == BROWSER_QA_WORKFLOW:
                    try:
                        move_only = pr_has_move_only_label(repository, head_sha, pr_number)
                    except Exception:
                        rows.append({"workflow": workflow, "selected": None, "reason": "PR label evidence unavailable"})
                        documents = None  # Preserve actual job outcomes, not an unverified plan.
                if documents is not None:
                    artifact_rows = rows_from_artifacts(documents, identity)
                    if move_only:
                        artifact_rows = [
                            {**row, "selected": False, "reason": "PR label: move-only"}
                            if row.get("job") in EXPECTED_JOBS[BROWSER_QA_WORKFLOW] else row
                            for row in artifact_rows
                        ]
                    rows.extend({"workflow": workflow, **entry} for entry in reconcile_jobs(workflow, jobs, artifact_rows))
                for job in jobs:
                    if documents is not None and job.get("status") == "completed" and job.get("conclusion") in ("success", "skipped"):
                        continue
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


def markdown_field(value):
    text = str(value).replace("\r", " ").replace("\n", " ").replace("|", " ")
    return "".join(
        f"&#{ord(char)};" if char in "\\`*_{}[]()#+-.!~" else html.escape(char)
        for char in text
    )


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    head = event["pull_request"]["head"]["sha"]
    rows = snapshot(os.environ["GITHUB_REPOSITORY"], head, event["pull_request"]["number"])
    result = verdict(rows)
    lines = ["## CI gate observation (non-blocking)", "", f"Head: {markdown_field(head)}",
             f"Snapshot verdict: **{result}**", f"Evidence: **{evidence_status(rows)}**",
             "", "| Workflow | Job | Selection / result | Run / attempt |",
             "| --- | --- | --- | --- |"]
    for row in rows:
        result_text = row.get("reason") or row.get("conclusion") or row.get("status", "unknown")
        if row.get("selection_reason"):
            result_text = f"{result_text}; selected: {row['selection_reason']}"
        job = markdown_field(row.get("job", "-"))
        run = f"{markdown_field(row.get('run_id', '-'))} / {markdown_field(row.get('attempt', '-'))}"
        lines.append(f"| {markdown_field(row['workflow'])} | {job} | {markdown_field(result_text)} | {run} |")
    lines.extend(["", "Snapshot only: missing runs are unknown, not a proven skip. "
                  "No required checks or selection rules are changed."])
    summary = "\n".join(lines) + "\n"
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
        output.write(summary)


if __name__ == "__main__":
    main()
