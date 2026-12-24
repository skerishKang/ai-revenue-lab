"""#7346 guard — a test that reads another bundle's file must run when that file moves.

Incident: ``packages/padiem-ai-core/tests/test_4194_model_lane_timeout_guard.py``
loads ``apps/korean-ai-platform/app/pilot/b14_timeout_policy.py`` from source.
#7336 added a sibling-relative import to that app file; the app's own PR checks
passed because the Core suite never ran there, so main broke and only the
nightly full suite noticed (#7340).

The survey script resolves every test file that reads another bundle's path and
checks whether any pull-request workflow that runs the reading test also
triggers on the read path. This guard fails when a new cross-bundle read lands
without that mapping, and when an allowlist entry is no longer needed.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "cross_path_test_reads_7346.py"

_spec = importlib.util.spec_from_file_location("cross_path_test_reads_7346", SCRIPT)
assert _spec and _spec.loader
survey_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = survey_module
_spec.loader.exec_module(survey_module)

#: (reading test file, read path) -> reason the pair is accepted unmapped.
ALLOWLIST: dict[tuple[str, str], str] = {
    (
        "packages/padiem-control-plane/tests/test_owner_model_name_parts.py",
        "apps/korean-ai-platform/app/pilot/google_provider.py",
    ): (
        "No pull-request workflow runs the Control Plane unit suite at all "
        "(padiem-control-plane-ci.yml runs only .github contracts), so there is "
        "no PR lane to attach the path to; the suite is nightly-only. Adding a "
        "Control Plane unit job is a new suite, not a paths mapping."
    ),
    (
        ".github/tests/test_b54_p01_overlay_caller_id_parity.py",
        "apps/padiem-chat/app/web_xlsx_p01_engine_client.py",
    ): (
        "The two B54 caller-registry gates that run this parity contract pin a "
        "gate-decoupling invariant: their workflow code must never name "
        "padiem-chat. Adding the Chat path would trip that invariant, so the "
        "read stays nightly-only until the gate ownership is redesigned."
    ),
    (
        "apps/padiem-chat/tests/test_8153_pymupdf_import_guard.py",
        "apps/b66-sol61-multipage/verify_right_border.py",
    ): (
        "The #8153 PyMuPDF import guard scans every production tree and pins "
        "this dev verification tool in its own dev-tool allowlist so a new "
        "fitz import cannot appear outside the PDF-writer lanes unnoticed. The "
        "read is allowlist bookkeeping, not a correctness dependency on the "
        "multipage app: a moved or deleted tool fails the guard loudly at the "
        "next Chat CI run, and Chat CI must not start triggering on another "
        "bundle it does not own."
    ),
    (
        "apps/padiem-chat/tests/test_5573_pc_one_click_install.py",
        "apps/korean-ai-code-agent/src/kagent/pc_self_heal_task.py",
    ): (
        "The connect-exe build hashes the shared self-heal task-definition "
        "module into its reproducibility seed; this test recomputes that exact "
        "seed, so the read is required byte-for-byte drift detection. Any edit "
        "to that module fails this test until the reviewed EXE is rebuilt, and "
        "Chat CI must not start triggering on another bundle's source tree."
    ),
}


def _pairs() -> dict[tuple[str, str], dict]:
    return {(row["suite"], row["reads"]): row for row in survey_module.survey()["pairs"]}


def test_every_cross_bundle_read_runs_in_the_read_paths_pr_check():
    violations = []
    for pair in _pairs().values():
        for entry in pair["files"]:
            if entry["verdict"] != "unpaired":
                continue
            if (entry["test"], entry["read_path"]) in ALLOWLIST:
                continue
            violations.append(
                f"{entry['test']}:{entry['line']} reads {entry['read_path']} "
                f"but no PR workflow that runs it triggers on that path "
                f"(runners: {', '.join(entry['runners']) or 'none'})"
            )
    assert violations == [], (
        "Map the read path into the workflow paths that run the reading test, "
        "or record an allowlist reason.\n" + "\n".join(violations)
    )


def test_allowlist_entries_are_still_required():
    unpaired = {
        (entry["test"], entry["read_path"])
        for pair in _pairs().values()
        for entry in pair["files"]
        if entry["verdict"] == "unpaired"
    }
    stale = [key for key in ALLOWLIST if key not in unpaired]
    assert stale == [], (
        "These allowlist entries are now covered; delete them from ALLOWLIST: "
        f"{stale}"
    )


def test_the_7340_pair_is_mapped():
    """The exact surface of #7336 -> #7340: Core reading the B14 policy module."""
    pair = _pairs()[("packages/padiem-ai-core", "apps/korean-ai-platform")]
    assert pair["verdict"] == "paired"
    assert any(
        entry["test"].endswith("test_4194_model_lane_timeout_guard.py")
        for entry in pair["files"]
    )


# -- a suite run minus the files it tells pytest to leave out --------------------------
# #10273 split one pytest job in two: the first runs ``tests`` with ``--ignore=`` for the
# files the second job names. The survey must read that as "the whole tests folder except
# those files", and never as "the ignored files run here".

def _demo(name: str) -> Path:
    return ROOT / "apps" / "demo" / "tests" / name


def test_a_suite_minus_ignored_files_still_runs_every_other_file():
    workflow = {"commands": [(
        "apps/demo",
        "python -m pytest -q tests --ignore=tests/test_left_out.py --ignore tests/test_also_left_out.py",
    )]}
    assert survey_module.runs_file(workflow, _demo("test_left_out.py"), "apps/demo") is False
    assert survey_module.runs_file(workflow, _demo("test_also_left_out.py"), "apps/demo") is False
    assert survey_module.runs_file(workflow, _demo("test_everything_else.py"), "apps/demo") is True


def test_a_file_named_only_after_ignore_is_not_counted_as_run():
    for option in ("--ignore=tests/test_left_out.py", "--ignore tests/test_left_out.py",
                   "--ignore-glob=tests/test_left_*.py", '--ignore="tests/test_left_out.py"'):
        workflow = {"commands": [("apps/demo", "python -m pytest -q tests " + option)]}
        assert survey_module.runs_file(workflow, _demo("test_left_out.py"), "apps/demo") is False, option
        assert survey_module.runs_file(workflow, _demo("test_other.py"), "apps/demo") is True, option


def test_a_directory_ignore_leaves_out_everything_below_it():
    workflow = {"commands": [("apps/demo", "python -m pytest -q tests --ignore=tests/slow")]}
    slow = ROOT / "apps" / "demo" / "tests" / "slow" / "test_deep.py"
    assert survey_module.runs_file(workflow, slow, "apps/demo") is False
    assert survey_module.runs_file(workflow, _demo("test_other.py"), "apps/demo") is True


def test_an_explicit_list_runs_only_the_files_it_names():
    workflow = {"commands": [(
        "apps/demo",
        "python -m pytest -q tests/test_one.py tests/test_two.py --ignore=tests/test_one.py",
    )]}
    assert survey_module.runs_file(workflow, _demo("test_one.py"), "apps/demo") is False
    assert survey_module.runs_file(workflow, _demo("test_two.py"), "apps/demo") is True
    assert survey_module.runs_file(workflow, _demo("test_three.py"), "apps/demo") is False


def test_the_split_connector_workflow_runs_each_ignored_file_in_its_other_job():
    workflow = next(
        w for w in survey_module.load_workflows() if w["file"] == "claw-connect-contract-tests.yml"
    )
    commands = workflow["commands"]
    ignored = [(wd, run, path) for wd, run in commands for path in survey_module.ignore_patterns(run)]
    assert len(ignored) == 6
    for wd, run, path in ignored:
        test_file = ROOT / "apps" / "claw-connect" / path
        # The command that leaves it out does not count as its run ...
        assert survey_module.is_ignored(
            survey_module.ignore_patterns(run), f"apps/claw-connect/{path}", test_file.name, wd,
        ) is True
        # ... and the whole workflow still runs it, in the other job that names it.
        assert survey_module.runs_file(workflow, test_file, "apps/claw-connect") is True
    # A file the workflow does not leave out is run by the suite-wide job.
    plain = ROOT / "apps" / "claw-connect" / "tests" / "test_4139_padiem_brand_compat.py"
    assert survey_module.runs_file(workflow, plain, "apps/claw-connect") is True
