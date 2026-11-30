#!/usr/bin/env python3
"""Fail-closed fan-in of the original B62 browser QA scenarios within 5 grouped jobs.

Reports are per *original lane*, so a successful grouped job cannot hide any
missing or failed selected scenario. Install error code 100 is infrastructure,
not a successful skip or an application assertion failure.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = ROOT / ".tmp" / "b62-group-qa"


def record(lane: str) -> int:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    selected = os.getenv("B62_MEMBER_SELECTED") == "true"
    ids = os.getenv("B62_MEMBER_STEPS", "").split()
    substantive = os.getenv("B62_SUBSTANTIVE_STEPS", "").split()
    outcomes = {ident: os.getenv(ident.upper(), "") for ident in ids}
    failed = [ident for ident, state in outcomes.items() if state in {"failure", "cancelled"}]
    completed = [ident for ident in substantive if outcomes.get(ident) == "success"]
    install_class = REPORT_DIR / "install_failure_class.txt"
    if not selected:
        status = "SKIP"
        category = "NOT_SELECTED"
    elif failed:
        status = "FAIL"
        category = "PRODUCT_QA_FAILURE"
    elif not substantive or len(completed) != len(substantive):
        status = "FAIL"
        category = install_class.read_text(encoding="utf-8").strip() if install_class.exists() else "QA_NOT_EXECUTED"
    else:
        status = "PASS"
        category = "PRODUCT_QA_PASSED"
    payload = {
        "lane": lane, "selected": selected, "status": status,
        "failure_class": category, "step_outcomes": outcomes,
        "substantive_steps": substantive, "successful_substantive_steps": completed,
    }
    (REPORT_DIR / (lane + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    line = f"- {lane}: {status} ({category}); substantive={len(completed)}\n"
    print(line.strip(), flush=True)
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write(line)
    return 0


def gate(lanes: list[str]) -> int:
    failures = []
    selected = []
    for lane in lanes:
        path = REPORT_DIR / (lane + ".json")
        if not path.exists():
            failures.append(f"{lane}: MISSING_REPORT")
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["lane"] != lane:
            failures.append(f"{lane}: WRONG_LANE")
        if payload["selected"]:
            selected.append(lane)
            if payload["status"] != "PASS":
                failures.append(f"{lane}: {payload['failure_class']}")
        elif payload["status"] != "SKIP":
            failures.append(f"{lane}: UNSELECTED_NOT_SKIPPED")
    if not selected:
        failures.append("NO_SELECTED_SCENARIOS")
    print("B62_GROUP_SELECTED=" + ",".join(selected))
    if failures:
        for failure in failures:
            print("::error title=B62_GROUP_FAILED::" + failure)
        return 1
    print("B62_GROUP_PASS", len(selected), "of", len(lanes))
    return 0


def main() -> int:
    if len(sys.argv) < 3:
        print("Usage: b62_browser_qa_group_fanin.py record LANE | gate LANE...", file=sys.stderr)
        return 2
    if sys.argv[1] == "record" and len(sys.argv) == 3:
        return record(sys.argv[2])
    if sys.argv[1] == "gate":
        return gate(sys.argv[2:])
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
