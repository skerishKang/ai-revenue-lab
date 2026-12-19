"""service-contract-tests.yml joins both sides of the Chat -> B14 stream boundary.

The 2026-12-17 outage came from a body Chat sent and B14's streaming endpoint
could not serve, while each side's own tests passed. The two halves now live in
one job of the service-contract workflow, and its path filter has to name every
file that can change either side: Chat's request builders, B14's gateway,
router, secret loading and request scope, the shared Core builder, the recorded
bodies and the registry fixture that decides the grade primaries.

This test pins that wiring, so a later edit of the filter or the job cannot
quietly stop one half from running. It reads the workflow only: no network.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "service-contract-tests.yml"
JOB = "chat-b14-stream"

CHAT_DIR = "apps/padiem-chat"
B14_DIR = "apps/korean-ai-platform"
CHAT_TEST = "tests/test_chat_b14_default_turn_wire_contract.py"
B14_TEST = "tests/test_chat_default_turn_stream_contract.py"
FIXTURE = f"{B14_DIR}/tests/fixtures/chat_default_turn_stream_bodies.json"

#: Every file here changes what Chat sends or what B14 does with it.
MUST_TRIGGER = (
    # Chat: the client that builds the stream request, the grade and model
    # omission, the three tool sets, both halves of the contract.
    f"{CHAT_DIR}/app/b14_client.py",
    f"{CHAT_DIR}/app/model_policy.py",
    f"{CHAT_DIR}/app/model_first.py",
    f"{CHAT_DIR}/app/chat_pc_drive.py",
    f"{CHAT_DIR}/app/chat_connector_tools.py",
    f"{CHAT_DIR}/pyproject.toml",
    f"{CHAT_DIR}/uv.lock",
    f"{CHAT_DIR}/{CHAT_TEST}",
    # B14: the stream gateway, router, secret loading and the request scope.
    f"{B14_DIR}/app/pilot/stream_gateway.py",
    f"{B14_DIR}/app/pilot/gateway.py",
    f"{B14_DIR}/app/pilot/router_core.py",
    f"{B14_DIR}/app/pilot/platform_secrets.py",
    f"{B14_DIR}/app/pilot/worker_env.py",
    f"{B14_DIR}/app/pilot/tool_channel.py",
    f"{B14_DIR}/app/local_runtime.py",
    f"{B14_DIR}/pyproject.toml",
    f"{B14_DIR}/uv.lock",
    # The recorded bodies, B14's half of the test and what decides the primaries.
    FIXTURE,
    f"{B14_DIR}/{B14_TEST}",
    f"{B14_DIR}/tests/fixtures/models_private_fixture.json",
    f"{B14_DIR}/tests/conftest.py",
    "packages/padiem-control-plane/padiem_control_plane/models_registry.py",
    # Core builds the request body and parses the conversation options.
    "packages/padiem-ai-core/padiem_ai_core/b14_streaming.py",
    "packages/padiem-ai-core/padiem_ai_core/streaming_runtime.py",
    ".github/workflows/service-contract-tests.yml",
)

#: The filter stays a filter: unrelated Chat routes do not start these jobs.
MUST_NOT_TRIGGER = (
    f"{CHAT_DIR}/app/trash_routes.py",
    f"{CHAT_DIR}/static/index.html",
)

#: Required check names of the jobs that existed before this one.
UNCHANGED_JOB_NAMES = {
    "chat-engine-b14": "Chat -> Engine -> B14 answer turn (offline)",
    "front-chat": "Front Worker -> Chat ingress (offline)",
}


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _filters() -> list[str]:
    document = _workflow()
    triggers = document.get("on", document.get(True))
    return [str(path) for path in triggers["pull_request"]["paths"]]


def _regex(pattern: str) -> re.Pattern[str]:
    out, index = "", 0
    while index < len(pattern):
        if pattern.startswith("**", index):
            out += ".*"
            index += 2
        elif pattern[index] == "*":
            out += "[^/]*"
            index += 1
        else:
            out += re.escape(pattern[index])
            index += 1
    return re.compile("^" + out + "$")


def _triggered(path: str) -> bool:
    return any(_regex(pattern).match(path) for pattern in _filters())


def test_every_file_that_can_change_either_side_starts_the_workflow():
    missing = [path for path in MUST_TRIGGER if not _triggered(path)]
    assert not missing, missing


def test_the_filter_is_not_widened_to_unrelated_chat_files():
    wrong = [path for path in MUST_NOT_TRIGGER if _triggered(path)]
    assert not wrong, wrong


def test_the_job_runs_both_halves_in_their_own_app_directory():
    steps = _workflow()["jobs"][JOB]["steps"]
    halves = {
        CHAT_DIR: CHAT_TEST,
        B14_DIR: B14_TEST,
    }
    for directory, test in halves.items():
        step = next(
            (s for s in steps if s.get("working-directory") == directory
             and test in str(s.get("run", ""))),
            None,
        )
        assert step is not None, (directory, test)
        assert "uv sync" in step["run"], directory
        assert "pytest" in step["run"], directory
        assert (ROOT / directory / test).is_file(), (directory, test)
    assert (ROOT / FIXTURE).is_file()


def test_the_existing_required_check_names_are_unchanged():
    jobs = _workflow()["jobs"]
    for job_id, name in UNCHANGED_JOB_NAMES.items():
        assert jobs[job_id]["name"] == name, job_id
