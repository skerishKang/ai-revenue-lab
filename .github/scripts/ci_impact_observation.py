"""Conservative PR impact overview; reuses the existing B62 classifiers.

This is observational and cannot change required status checks or skip jobs.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from b62_ci_impact_scope_3989 import impact_scope, chat_source_changed
from b62_browser_qa_path_plan import choose_lanes, load_paths

ROOT = Path(__file__).resolve().parents[2]
LIMIT = 3000


def classify(files):
    """Only a complete, modified/added list can reduce regression scope."""
    if not isinstance(files, list) or not 0 < len(files) <= LIMIT:
        return {"kind": "full", "b62_scope": "full", "reason": "missing_or_oversized"}
    names = []
    for item in files:
        if not isinstance(item, dict) or item.get("status") not in {"added", "modified"}:
            return {"kind": "full", "b62_scope": "full", "reason": "unknown_status"}
        name = item.get("filename")
        if not isinstance(name, str) or not name or name.startswith("/") or "\\" in name or ".." in name.split("/") or name in names:
            return {"kind": "full", "b62_scope": "full", "reason": "invalid_path"}
        names.append(name)
    b62_scope = impact_scope(files)
    # Existing B62 classifier is the authority for the Chat test selection.
    # Pure documentation is not a B62 path, yet retains independent policy CI.
    if all(p.startswith("docs/") or p.endswith(".md") for p in names):
        kind = "docs"
    elif all(p.startswith("apps/padiem-chat/static/") and p.endswith((".css", ".html")) for p in names):
        kind = "chat_static"
    elif all(p.startswith("apps/padiem-chat/app/") and p.endswith(".py") for p in names):
        kind = "chat_python"
    elif all(p.startswith("apps/padiem-chat/") for p in names):
        kind = "chat_mixed"
    elif all(p.startswith("apps/padiem-ai-engine/") for p in names):
        kind = "engine"
    elif all(p.startswith("apps/korean-ai-code-agent/") for p in names):
        kind = "executor"
    elif all(p.startswith("packages/padiem-ai-core/") for p in names):
        kind = "core"
    else:
        kind = "full"
    if kind == "chat_static" and b62_scope not in ("static_only", "css_token_only"):
        kind = "full"
    owners = load_paths()
    if kind == "full":
        # Unknown or mixed ownership expands the observation to every QA owner.
        lanes = {name: True for name in owners}
    elif kind == "docs":
        lanes = {name: False for name in owners}
    else:
        lanes = choose_lanes(set(names), owners,
                             statuses={r["filename"]: r["status"] for r in files},
                             expected_files=len(names))
    return {"kind": kind, "b62_scope": b62_scope,
            "browser_selected": sum(lanes.values()), "browser_total": len(lanes),
            "reason": "classified", "chat_source": chat_source_changed(files)}


def main():
    # GitHub event carries exact changed_files count; GitHub REST listing
    # is needed for changed paths, rather than trusting a partial event.
    try:
        from b62_ci_impact_scope_3989 import _load_event_files
        event, event_name, files = _load_event_files()
        pr = event.get("pull_request") if isinstance(event, dict) else None
        expected = pr.get("changed_files") if isinstance(pr, dict) else None
        if event_name != "pull_request" or type(expected) is not int or not isinstance(files, list) or expected != len(files):
            files = None
        result = classify(files)
    except Exception:
        result = classify(None)
    output = json.dumps(result, ensure_ascii=False, sort_keys=True)
    print("CI_IMPACT_OBSERVATION=" + output)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("## CI impact (observation only)\n\n")
            stream.write("| Field | Value |\n|---|---|\n")
            for key, value in result.items():
                stream.write(f"| {key} | \`{value}\` |\n")
            stream.write("\nNo jobs or required contexts are modified by this observation.\n")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as stream:
            stream.write("impact_kind=" + result["kind"] + "\n")
            stream.write("b62_scope=" + result["b62_scope"] + "\n")


if __name__ == "__main__":
    main()
