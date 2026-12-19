import json
import os
from pathlib import Path
import sys


def nonempty(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty string")
    return value


def positive_integer(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError("expected positive integer")
    number = int(value)
    if number <= 0:
        raise ValueError("expected positive integer")
    return number


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def reject_constant(_value):
    raise ValueError("invalid JSON constant")


def parse_json(value):
    return json.loads(value, object_pairs_hook=unique_object, parse_constant=reject_constant)


def validate_checks(checks):
    if not isinstance(checks, list):
        raise ValueError("checks must be a list")
    required = {"check_id", "selected", "reason"}
    seen = set()
    for check in checks:
        if not isinstance(check, dict) or not required.issubset(check) or set(check) - required - {"expected_instances"}:
            raise ValueError("invalid check fields")
        check_id = nonempty(check["check_id"])
        if type(check["selected"]) is not bool:
            raise ValueError("selected must be boolean")
        nonempty(check["reason"])
        instances = check.get("expected_instances", ["0"])
        if not isinstance(instances, list) or not instances:
            raise ValueError("invalid expected instances")
        normalized = [nonempty(instance) for instance in instances]
        if len(normalized) != len(set(normalized)):
            raise ValueError("duplicate expected instance")
        if check_id in seen:
            raise ValueError("duplicate check identity")
        seen.add(check_id)
    return checks


def build_artifact(env):
    kind = nonempty(env["CI_GATE_KIND"])
    if kind != "plan":
        raise ValueError("invalid kind")
    repository = nonempty(env["GITHUB_REPOSITORY"])
    workflow = nonempty(env["CI_GATE_WORKFLOW"])
    fallback_sha = nonempty(env["GITHUB_SHA"])
    run_id = positive_integer(env["GITHUB_RUN_ID"])
    run_attempt = positive_integer(env["GITHUB_RUN_ATTEMPT"])
    event_path = nonempty(env["GITHUB_EVENT_PATH"])
    event = parse_json(Path(event_path).read_text(encoding="utf-8"))
    if not isinstance(event, dict):
        raise ValueError("invalid event")
    pr = event.get("pull_request")
    if pr is None:
        pr_number, head_sha = None, fallback_sha
    else:
        if not isinstance(pr, dict):
            raise ValueError("invalid pull request")
        pr_number = pr["number"]
        if type(pr_number) is not int or pr_number <= 0:
            raise ValueError("invalid pull request number")
        head = pr["head"]
        if not isinstance(head, dict):
            raise ValueError("invalid pull request head")
        head_sha = nonempty(head["sha"])
    checks = validate_checks(parse_json(env["CI_GATE_CHECKS_JSON"]))
    return {
        "schema_version": 1,
        "kind": kind,
        "repository": repository,
        "pr_number": pr_number,
        "head_sha": head_sha,
        "workflow": workflow,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "checks": checks,
    }


def main():
    try:
        if len(sys.argv) != 2:
            raise ValueError("expected output path")
        artifact = build_artifact(os.environ)
        Path(sys.argv[1]).write_text(json.dumps(artifact, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    except (ValueError, KeyError, TypeError, OSError, UnicodeError, RecursionError):
        print("ci gate artifact: invalid input or output error", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
