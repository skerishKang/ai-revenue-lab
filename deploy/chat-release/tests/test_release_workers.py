"""Exercise the Chat release planner, workflow contract and post-release proof offline."""

import ast
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import wave


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))
import release_worker_smoke as smoke
import release_workers as release


PREVIOUS_SHA = "a" * 40
TARGET_SHA = "b" * 40
VERSION = "11111111-1111-1111-1111-111111111111"
NEW_VERSION = "22222222-2222-2222-2222-222222222222"
CREATED = {"created_on": "2026-12-05T08:34:30.889679Z"}


class BundleInputs(unittest.TestCase):
    def test_exact_stt_files_and_edge_path_packages_match_build_declarations(self):
        build_path = REPO / release.STT_ROOT / "scripts/build_worker_dependencies.py"
        assignments = ast.parse(build_path.read_text(encoding="utf-8")).body
        runtime = next(node for node in assignments if isinstance(node, ast.Assign)
                       and any(getattr(target, "id", None) == "RUNTIME_FILES" for target in node.targets))
        self.assertEqual({f"{release.STT_ROOT}/{name}" for name in ast.literal_eval(runtime.value)},
                         {path for path in release.STT.paths if "/scripts/" not in path and path.endswith(".py")})

        chat_root = REPO / release.CHAT_ROOT
        lock = tomllib.loads((chat_root / "pylock.toml").read_text(encoding="utf-8"))
        packages = {(chat_root / pkg["directory"]["path"]).resolve().relative_to(REPO).as_posix()
                    for pkg in lock["packages"] if "directory" in pkg}
        classified = {path.rsplit("/", 1)[0] for path in release.EDGE.paths
                      if path.endswith("/pyproject.toml") and not path.startswith(release.CHAT_ROOT + "/")}
        self.assertEqual(packages, classified)
        for package in packages:
            config = tomllib.loads((REPO / package / "pyproject.toml").read_text(encoding="utf-8"))
            find = config["tool"]["setuptools"]["packages"]["find"]
            expected = (f"{package}/{name.rstrip('*')}/" for name in find.get("include", find["where"]))
            self.assertTrue(set(expected) <= set(release.EDGE.paths), package)

    def test_grant_entrypoint_and_local_imports_are_included(self):
        root = REPO / release.CP_ROOT
        entry = "engine_admission_authority_worker.py"
        worker = ast.parse((root / entry).read_text(encoding="utf-8"))
        roots = {f"{release.CP_ROOT}/{entry}"}
        for node in ast.walk(worker):
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                module = node.module.split(".")[0]
                if (root / f"{module}.py").is_file():
                    roots.add(f"{release.CP_ROOT}/{module}.py")
                if (root / module / "__init__.py").is_file():
                    roots.add(f"{release.CP_ROOT}/{module}/")
        self.assertTrue(roots <= set(release.GRANT.paths))

    def test_endpoint_diff_covers_added_removed_and_changed_bundle_inputs(self):
        def git(repo, *args):
            return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                                  text=True, timeout=20).stdout.strip()

        changes = {
            "apps/padiem-voice-stt/voice_stt_caller_auth.py": {release.STT},
            "apps/padiem-voice-stt/tests/test_voice_stt_contract.py": set(),
            "packages/padiem-control-plane/service_id_replay.py": {release.GRANT},
            "packages/padiem-control-plane/padiem_control_plane/auth_sessions.py": {release.GRANT, release.EDGE},
            "packages/padiem-control-plane/local_agent_broker_worker.py": set(),
            "apps/padiem-chat/app/new_voice_module.py": {release.EDGE},
            "apps/padiem-chat/static/padiem-tokens.css": {release.EDGE},
            "apps/padiem-chat/tests/test_voice.py": set(),
            "apps/padiem-chat-front/worker.mjs": set(),
            "apps/padiem-chat/pylock.toml": {release.EDGE},
            "apps/padiem-council-apps/static/index.html": {release.EDGE},
            "apps/padiem-council-apps/app/app_factory.py": set(),
            "apps/korean-ai-code-agent/src/kagent/policy.py": {release.EDGE},
            "apps/padiem-ai-engine/clients/python/padiem_ai_engine_client/types.py": {release.EDGE},
            "packages/padiem-ai-core/padiem_ai_core/new_resource.json": {release.EDGE},
            "packages/padiem-ai-core/tests/test_unrelated.py": set(),
        }
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "test")
            git(repo, "config", "user.email", "test@invalid.example")
            removed = "apps/padiem-voice-stt/worker.py"
            (repo / removed).parent.mkdir(parents=True)
            (repo / removed).write_text("old\n", encoding="utf-8")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            expected = {release.STT: {removed}, release.GRANT: set(), release.EDGE: set()}
            (repo / removed).unlink()
            for path, workers in changes.items():
                file = repo / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("new\n", encoding="utf-8")
                for worker in workers:
                    expected[worker].add(path)
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "candidate")
            target = git(repo, "rev-parse", "HEAD")
            for worker, paths in expected.items():
                self.assertEqual(set(release.changed_paths(repo, worker, base, target)), paths)
                self.assertEqual(release.changed_paths(repo, worker, target, target), [])
            with self.assertRaisesRegex(release.ReleaseError, "is not an ancestor of target"):
                release.changed_paths(repo, release.STT, target, base)

    def test_missing_commits_are_fetched_before_the_ancestry_verdict(self):
        """#9590: a partial deploy copy fetches the target/baseline it lacks,
        then judges ancestry strictly — absent-after-fetch still stops."""
        def git(repo, *args):
            return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                                  text=True, timeout=20).stdout.strip()

        with tempfile.TemporaryDirectory() as temp:
            origin = Path(temp) / "origin"
            work = Path(temp) / "clone"
            origin.mkdir()
            git(origin, "init", "-q")
            git(origin, "config", "user.name", "test")
            git(origin, "config", "user.email", "test@invalid.example")
            (origin / "apps/padiem-voice-stt").mkdir(parents=True)
            (origin / "apps/padiem-voice-stt/worker.py").write_text("old\n", encoding="utf-8")
            git(origin, "add", ".")
            git(origin, "commit", "-qm", "base")
            base = git(origin, "rev-parse", "HEAD")
            (origin / "apps/padiem-voice-stt/worker.py").write_text("new\n", encoding="utf-8")
            git(origin, "add", "-A")
            git(origin, "commit", "-qm", "candidate")
            target = git(origin, "rev-parse", "HEAD")

            subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none",
                            str(origin), str(work)], check=True, capture_output=True, timeout=60)
            # The partial clone lacks at least the target object before fetch.
            self.assertEqual(release.changed_paths(work, release.STT, base, target),
                             ["apps/padiem-voice-stt/worker.py"])
            # Reversed ancestry still stops (no loosening).
            with self.assertRaisesRegex(release.ReleaseError, "is not an ancestor of target"):
                release.changed_paths(work, release.STT, target, base)

    def test_a_commit_that_cannot_be_fetched_names_its_role(self):
        bogus = "f" * 40
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True, timeout=20)
            subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True, capture_output=True, timeout=20)
            subprocess.run(["git", "config", "user.email", "test@invalid.example"], cwd=repo, check=True, capture_output=True, timeout=20)
            (repo / "x.txt").write_text("x\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True, timeout=20)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True, capture_output=True, timeout=20)
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                                  capture_output=True, text=True, timeout=20).stdout.strip()
            # No origin at all: the missing baseline is named with its SHA
            # (the present target is not blamed).
            with self.assertRaisesRegex(release.ReleaseError, r"baseline: " + bogus):
                release.changed_paths(repo, release.STT, bogus, head)
            # A missing target (baseline present) names the target role.
            with self.assertRaisesRegex(release.ReleaseError, r"target: " + bogus):
                release.changed_paths(repo, release.STT, head, bogus)


class WorkerProvenance(unittest.TestCase):
    def setUp(self):
        self.release = release.Release(REPO, "npx", REPO, TARGET_SHA)

    def test_full_version_tag_and_exact_message(self):
        worker = release.STT
        self.assertEqual(release.annotated_sha(worker, {"workers/tag": f"git-{PREVIOUS_SHA}"}),
                         (PREVIOUS_SHA, "version-tag"))
        self.assertEqual(release.annotated_sha(worker, {"workers/message": worker.message_prefix + PREVIOUS_SHA}),
                         (PREVIOUS_SHA, "version-message"))
        self.assertIsNone(release.annotated_sha(worker, {"workers/message": "manual " + PREVIOUS_SHA}))
        with self.assertRaisesRegex(release.ReleaseError, "conflicting"):
            release.annotated_sha(worker, {"workers/tag": f"git-{PREVIOUS_SHA}",
                                           "workers/message": worker.message_prefix + TARGET_SHA})
        with self.assertRaisesRegex(release.ReleaseError, "malformed"):
            release.annotated_sha(worker, {"workers/tag": "git-aabbccdd"})

    def test_split_or_unmatched_active_version_stops(self):
        with patch.object(self.release, "cloudflare", return_value={"versions": [
            {"version_id": VERSION, "percentage": 90}, {"version_id": NEW_VERSION, "percentage": 10},
        ]}):
            with self.assertRaisesRegex(release.ReleaseError, "expected one active version at 100%"):
                self.release.active_version(release.EDGE)
            with self.assertRaisesRegex(release.ReleaseError, "metadata ID does not match"):
                self.release.read_version(release.EDGE, VERSION)

    def test_untagged_edge_requires_exact_promoted_version_in_successful_run(self):
        candidate = {"head_sha": PREVIOUS_SHA, "id": 51, "run_attempt": 2, "event": "workflow_dispatch",
                     "head_branch": "main", "conclusion": "success"}
        jobs = {"jobs": [{"name": "deploy-production-code", "id": 100, "conclusion": "success"}]}
        prefix = "deploy-production-code\tUNKNOWN STEP\t2026-12-05T08:35:01.000Z "
        log = "\n".join(prefix + line for line in (
            f"STAGED_VERSION_ID={VERSION}", "STAGED_PROMOTED=YES", f"DEPLOYED_VERSION_ID={VERSION}",
        ))
        with patch.object(self.release, "active_version", return_value=VERSION), \
                patch.object(self.release, "read_version", return_value={"metadata": CREATED}), \
                patch.object(self.release, "github", side_effect=[json.dumps({"workflow_runs": [candidate]}),
                                                                json.dumps(jobs)]) as github, \
                patch.object(self.release, "job_log", return_value=log) as job_log, \
                patch.object(release, "changed_paths", return_value=[]) as compare:
            result = self.release.plan(release.EDGE)
        compare.assert_called_once_with(REPO, release.EDGE, PREVIOUS_SHA, TARGET_SHA)
        self.assertEqual((result.sha, result.evidence, result.changed), (PREVIOUS_SHA, "workflow-run-51", False))
        self.assertIn("b62-production-code-deploy-gate.yml/runs?", github.call_args_list[0].args[0])
        job_log.assert_called_once_with(51, 2, 100)

        for bad_log in (log.replace(VERSION, NEW_VERSION), log.replace("STAGED_PROMOTED=YES", "STAGED_PROMOTED=NO")):
            with self.subTest(bad_log=bad_log), patch.object(self.release, "github", side_effect=[
                json.dumps({"workflow_runs": [candidate]}), json.dumps(jobs),
            ]), patch.object(self.release, "job_log", return_value=bad_log):
                self.assertIsNone(self.release.legacy_edge_sha(VERSION, CREATED))

    def test_unattributed_manual_version_stops_plan_before_any_dispatch(self):
        with patch.object(self.release, "active_version", return_value=VERSION), \
                patch.object(self.release, "read_version", return_value={"metadata": CREATED}), \
                patch.object(self.release, "dispatch") as dispatch:
            with self.assertRaisesRegex(release.ReleaseError, "no verified Git commit"):
                self.release.execute(apply=True)
            dispatch.assert_not_called()

    def test_untagged_edge_version_stops_without_operator_sha(self):
        with patch.object(self.release, "active_version", return_value=VERSION), \
                patch.object(self.release, "read_version", return_value={"metadata": CREATED}), \
                patch.object(self.release, "legacy_edge_sha", return_value=None), \
                patch.object(release, "served_asset_stamp") as stamp:
            with self.assertRaisesRegex(release.ReleaseError, "no verified Git commit"):
                self.release.plan(release.EDGE)
        stamp.assert_not_called()

    def test_annotated_version_passes_plan_without_operator_sha(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
                patch.object(self.release, "active_version", return_value=VERSION), \
                patch.object(self.release, "read_version", return_value={
                    "annotations": {"workers/tag": f"git-{PREVIOUS_SHA}"},
                }), \
                patch.object(release, "changed_paths", return_value=[]) as compare:
            result = self.release.plan(release.EDGE)
        compare.assert_called_once_with(REPO, release.EDGE, PREVIOUS_SHA, TARGET_SHA)
        self.assertEqual((result.sha, result.evidence, result.changed),
                         (PREVIOUS_SHA, "version-tag", False))
        self.assertEqual(output.getvalue(), "")

    def test_operator_sha_matching_served_screen_stamp_is_recorded(self):
        rel = release.Release(REPO, "npx", REPO, TARGET_SHA, active_sha=PREVIOUS_SHA)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
                patch.object(rel, "active_version", return_value=VERSION), \
                patch.object(rel, "read_version", return_value={"metadata": CREATED}), \
                patch.object(rel, "legacy_edge_sha", return_value=None), \
                patch.object(release, "served_asset_stamp", return_value=PREVIOUS_SHA[:8]), \
                patch.object(release, "changed_paths", return_value=[]) as compare:
            result = rel.plan(release.EDGE)
        compare.assert_called_once_with(REPO, release.EDGE, PREVIOUS_SHA, TARGET_SHA)
        self.assertEqual((result.sha, result.evidence), (PREVIOUS_SHA, "operator-supplied"))
        self.assertIn(
            f"WORKER_ACTIVE_SHA_OVERRIDE=padiem-chat sha={PREVIOUS_SHA} "
            f"served_asset_stamp={PREVIOUS_SHA[:8]} evidence=operator-supplied",
            output.getvalue())

    def test_operator_sha_matching_a_verified_tag_is_not_an_override(self):
        rel = release.Release(REPO, "npx", REPO, TARGET_SHA, active_sha=PREVIOUS_SHA)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
                patch.object(rel, "active_version", return_value=VERSION), \
                patch.object(rel, "read_version", return_value={
                    "annotations": {"workers/tag": f"git-{PREVIOUS_SHA}"},
                }), \
                patch.object(release, "changed_paths", return_value=[]):
            result = rel.plan(release.EDGE)
        self.assertEqual(result.evidence, "version-tag")
        self.assertNotIn("WORKER_ACTIVE_SHA_OVERRIDE", output.getvalue())

    def test_operator_sha_not_matching_served_screen_stamp_stops(self):
        rel = release.Release(REPO, "npx", REPO, TARGET_SHA, active_sha=PREVIOUS_SHA)
        with patch.object(rel, "active_version", return_value=VERSION), \
                patch.object(rel, "read_version", return_value={"metadata": CREATED}), \
                patch.object(rel, "legacy_edge_sha", return_value=None), \
                patch.object(release, "served_asset_stamp", return_value="deadbeef"), \
                patch.object(release, "changed_paths") as compare:
            with self.assertRaisesRegex(release.ReleaseError,
                                        "does not match the served screen asset stamp"):
                rel.plan(release.EDGE)
        compare.assert_not_called()

    def test_operator_sha_disagreeing_with_a_verified_tag_stops(self):
        rel = release.Release(REPO, "npx", REPO, TARGET_SHA, active_sha=TARGET_SHA)
        with patch.object(rel, "active_version", return_value=VERSION), \
                patch.object(rel, "read_version", return_value={
                    "annotations": {"workers/tag": f"git-{PREVIOUS_SHA}"},
                }), \
                patch.object(release, "served_asset_stamp") as stamp:
            with self.assertRaisesRegex(release.ReleaseError,
                                        "operator-supplied active SHA disagrees"):
                rel.plan(release.EDGE)
        stamp.assert_not_called()

    def test_operator_sha_does_not_bypass_another_worker(self):
        rel = release.Release(REPO, "npx", REPO, TARGET_SHA, active_sha=PREVIOUS_SHA)
        with patch.object(rel, "active_version", return_value=VERSION), \
                patch.object(rel, "read_version", return_value={"metadata": CREATED}), \
                patch.object(release, "served_asset_stamp") as stamp:
            with self.assertRaisesRegex(release.ReleaseError, "no verified Git commit"):
                rel.plan(release.STT)
        stamp.assert_not_called()


class ConfigOnlyRelease(unittest.TestCase):
    SWITCH = "PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED"
    VALUE = "switch-value-never-printed"

    def release(self, target=PREVIOUS_SHA, set_vars=None):
        return release.Release(REPO, "npx", REPO, target,
                               set_vars=set_vars if set_vars is not None else {self.SWITCH: self.VALUE})

    def test_set_var_parsing_keeps_values_and_rejects_malformed_or_duplicate(self):
        self.assertEqual(release.parse_set_vars([f"{self.SWITCH}=enabled"]), {self.SWITCH: "enabled"})
        self.assertEqual(release.parse_set_vars([f"{self.SWITCH}="]), {self.SWITCH: ""})
        for bad in (["NO_EQUALS"], ["lower_case=1"], ["=value"],
                    [f"{self.SWITCH}=1", f"{self.SWITCH}=2"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(release.ReleaseError, "--set-var"):
                release.parse_set_vars(bad)

    def test_config_only_dispatches_official_workflow_with_private_vars_and_tagged_result(self):
        rel = self.release()
        pin = f"release-pin/{PREVIOUS_SHA[:12]}"
        dispatch_calls = []
        deletes = []

        def fake_github(path, payload=None, root="actions", method=None):
            if path == "refs":
                return json.dumps({"object": {"sha": PREVIOUS_SHA}})
            if path.endswith("/dispatches"):
                dispatch_calls.append(payload)
                return '{"workflow_run_id": 123}'
            if path.startswith("refs/heads/") and method == "DELETE":
                deletes.append(path)
                return ""
            raise AssertionError(path)

        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
                patch.object(rel, "plan", return_value=release.Plan(
                    release.EDGE, VERSION, PREVIOUS_SHA, "version-tag", False)), \
                patch.object(rel, "active_version", side_effect=[VERSION, NEW_VERSION]), \
                patch.object(rel, "read_version", return_value={
                    "id": NEW_VERSION,
                    "annotations": {"workers/tag": f"git-{PREVIOUS_SHA}",
                                    "workers/message": f"PADIEM Chat edge {PREVIOUS_SHA}"},
                }), \
                patch.object(rel, "wait"), \
                patch.object(release, "run", return_value=f"{PREVIOUS_SHA}\trefs/heads/main\n"), \
                patch.object(rel, "github", side_effect=fake_github):
            rel.execute(apply=True)

        self.assertEqual(dispatch_calls, [{
            "ref": pin,
            "inputs": {
                "mode": "deploy_production_code",
                "target_sha": PREVIOUS_SHA,
                "confirmation": "DEPLOY_B62_PRODUCTION_CODE_FROM_EXACT_MAIN",
                "set_var": json.dumps({self.SWITCH: self.VALUE}, separators=(",", ":")),
            },
        }])
        self.assertEqual(deletes, [f"refs/heads/{pin}"])
        lines = output.getvalue().splitlines()
        self.assertIn(f"WORKER_PLAN_TARGET={PREVIOUS_SHA}", lines)
        self.assertIn(f"WORKER_PLAN=padiem-chat CONFIG_ONLY sha={PREVIOUS_SHA} version={VERSION} via=version-tag", lines)
        self.assertIn(f"WORKER_CONFIG_ONLY=padiem-chat vars={self.SWITCH}", lines)
        self.assertIn(f"WORKER_PREVIOUS_VERSION=padiem-chat {VERSION}", lines)
        self.assertIn("WORKER_DISPATCH=b62-production-code-deploy-gate.yml mode=deploy_production_code "
                      f"target_sha={PREVIOUS_SHA}", lines)
        self.assertIn(f"WORKER_VERIFIED=padiem-chat version={NEW_VERSION} sha={PREVIOUS_SHA}", lines)
        self.assertIn("WORKER_SMOKE_REQUIRED=YES", lines)
        self.assertNotIn(self.VALUE, output.getvalue())

    def test_config_only_dry_run_never_dispatches(self):
        rel = self.release()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
                patch.object(rel, "plan", return_value=release.Plan(
                    release.EDGE, VERSION, PREVIOUS_SHA, "version-tag", False)), \
                patch.object(rel, "dispatch") as dispatch:
            rel.execute(apply=False)
        self.assertIn("WOULD_DISPATCH mode=deploy_production_code", output.getvalue())
        self.assertNotIn("WORKER_RUN=", output.getvalue())
        dispatch.assert_not_called()

    def test_config_only_refuses_a_different_code_commit(self):
        rel = self.release(target=TARGET_SHA)
        with patch.object(rel, "plan", return_value=release.Plan(
                    release.EDGE, VERSION, PREVIOUS_SHA, "version-tag", False)), \
                patch.object(rel, "dispatch") as dispatch:
            with self.assertRaisesRegex(release.ReleaseError,
                                        "config-only cannot change the code commit"):
                rel.execute(apply=True)
        dispatch.assert_not_called()

    def test_config_only_result_must_carry_the_git_tag(self):
        rel = self.release()
        with patch.object(rel, "active_version", return_value=NEW_VERSION), \
                patch.object(rel, "read_version", return_value={"id": NEW_VERSION, "annotations": {}}), \
                patch.object(release, "SLEEP", lambda *_: None):
            with self.assertRaisesRegex(release.ReleaseError,
                                        "active version does not identify the release SHA"):
                rel.verify(release.EDGE, VERSION)
        with patch.object(rel, "active_version", return_value=NEW_VERSION), \
                patch.object(rel, "read_version", return_value={
                    "id": NEW_VERSION,
                    "annotations": {"workers/message": f"PADIEM Chat edge {PREVIOUS_SHA}"},
                }):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rel.verify(release.EDGE, VERSION)
        self.assertIn(f"WORKER_VERIFIED=padiem-chat version={NEW_VERSION} sha={PREVIOUS_SHA}",
                      output.getvalue())

    def test_served_asset_stamp_reads_one_stamped_screen_reference(self):
        html = b'<script src="./app.js?v=6b1c5e0b"></script><link href="./a.css?v=6b1c5e0b">'

        class Reply(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch.object(release, "build_opener") as opener:
            opener.return_value.open.return_value = Reply(html)
            self.assertEqual(release.served_asset_stamp(), "6b1c5e0b")
        with patch.object(release, "build_opener") as opener:
            opener.return_value.open.return_value = Reply(b'<script src="./app.js"></script>')
            with self.assertRaisesRegex(release.ReleaseError, "stamp malformed"):
                release.served_asset_stamp()
        with patch.object(release, "build_opener") as opener:
            opener.return_value.open.return_value = Reply(
                b'<script src="./app.js?v=6b1c5e0b"></script><script src="./b.js?v=11111111"></script>')
            with self.assertRaisesRegex(release.ReleaseError, "stamp missing or ambiguous"):
                release.served_asset_stamp()


class WorkflowExecution(unittest.TestCase):
    def setUp(self):
        self.release = release.Release(REPO, "npx", REPO, TARGET_SHA)

    def test_both_dispatches_pin_release_branch_and_send_only_exact_inputs(self):
        pin = f"release-pin/{TARGET_SHA[:12]}"
        for stage, workflow, mode, confirmation in (
            (release.VOICE_STAGE, "padiem-voice-mode1-production-release.yml", "activate",
             "ACTIVATE_PADIEM_MODE1_PRIVATE_STT_FROM_EXACT_MAIN"),
            (release.EDGE_STAGE, "b62-production-code-deploy-gate.yml", "deploy_production_code",
             "DEPLOY_B62_PRODUCTION_CODE_FROM_EXACT_MAIN"),
        ):
            refs_posts, dispatch_calls = [], []

            def fake_github(path, payload=None, root="actions", method=None):
                if path == "refs":
                    refs_posts.append(payload)
                    return json.dumps({"object": {"sha": TARGET_SHA}})
                if path.endswith("/dispatches"):
                    dispatch_calls.append(payload)
                    return '{"workflow_run_id": 123}'
                raise AssertionError(path)

            rel = release.Release(REPO, "npx", REPO, TARGET_SHA)
            with self.subTest(mode=mode), patch.object(release, "run", return_value=f"{TARGET_SHA}\trefs/heads/main\n"), \
                    patch.object(rel, "github", side_effect=fake_github):
                self.assertEqual(rel.dispatch(stage), 123)
                self.assertEqual(refs_posts, [{"ref": f"refs/heads/{pin}", "sha": TARGET_SHA}])
                self.assertEqual(dispatch_calls, [{
                    "ref": pin, "inputs": {"mode": mode, "target_sha": TARGET_SHA, "confirmation": confirmation},
                }])

    def test_dispatch_still_pins_when_main_moved_ahead_of_the_target(self):
        pin = f"release-pin/{TARGET_SHA[:12]}"
        seen = []

        def fake_github(path, payload=None, root="actions", method=None):
            seen.append((path, payload))
            if path.startswith("compare/"):
                return json.dumps({"merge_base_commit": {"sha": TARGET_SHA}})
            if path == "refs":
                return json.dumps({"object": {"sha": TARGET_SHA}})
            if path.endswith("/dispatches"):
                return '{"workflow_run_id": 123}'
            raise AssertionError(path)

        ahead = "c" * 40
        with patch.object(release, "run", return_value=f"{ahead}\trefs/heads/main\n"), \
                patch.object(self.release, "github", side_effect=fake_github):
            self.assertEqual(self.release.dispatch(release.EDGE_STAGE), 123)
        dispatch_payload = [payload for path, payload in seen if path.endswith("/dispatches")]
        self.assertEqual(dispatch_payload[0]["ref"], pin)

    def test_a_target_off_main_history_is_refused_before_any_dispatch(self):
        seen = []

        def fake_github(path, payload=None, root="actions", method=None):
            seen.append(path)
            if path.startswith("compare/"):
                return json.dumps({"merge_base_commit": {"sha": "d" * 40}})
            raise AssertionError(path)

        ahead = "c" * 40
        with patch.object(release, "run", return_value=f"{ahead}\trefs/heads/main\n"), \
                patch.object(self.release, "github", side_effect=fake_github):
            with self.assertRaisesRegex(release.ReleaseError, "not part of main history"):
                self.release.dispatch(release.EDGE_STAGE)
        self.assertEqual(seen, [f"compare/{ahead}...{TARGET_SHA}"])

    def test_pin_branch_is_deleted_after_success_and_after_failure(self):
        pin = f"release-pin/{TARGET_SHA[:12]}"
        for failing in (False, True):
            with self.subTest(failing=failing):
                rel = release.Release(REPO, "npx", REPO, TARGET_SHA)
                rel._pin_branch = pin
                deletes = []

                def fake_github(path, payload=None, root="actions", method=None):
                    deletes.append((path, root, method))
                    return ""

                output = io.StringIO()
                with contextlib.redirect_stdout(output), \
                        patch.object(rel, "plan", side_effect=lambda worker:
                                     release.Plan(worker, VERSION, PREVIOUS_SHA, "version-tag",
                                                  worker == release.EDGE)), \
                        patch.object(rel, "active_version", return_value=VERSION), \
                        patch.object(rel, "dispatch", return_value=123), \
                        patch.object(rel, "wait",
                                     side_effect=release.ReleaseError("workflow proof failed") if failing else None), \
                        patch.object(rel, "verify"), \
                        patch.object(rel, "github", side_effect=fake_github):
                    if failing:
                        with self.assertRaisesRegex(release.ReleaseError, "workflow proof failed"):
                            rel.execute(apply=True)
                    else:
                        rel.execute(apply=True)
                self.assertEqual(deletes, [(f"refs/heads/{pin}", "git", "DELETE")])
                self.assertIn(f"WORKER_PIN_DELETED={pin}", output.getvalue())
                self.assertIsNone(rel._pin_branch)

    def test_dry_run_outputs_only_the_changed_stage_and_never_dispatches(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(self.release, "plan", side_effect=lambda worker:
                release.Plan(worker, VERSION, PREVIOUS_SHA, "version-tag", worker == release.EDGE)), \
                patch.object(self.release, "dispatch") as dispatch:
            self.release.execute(apply=False)
        self.assertIn("WORKER_PLAN=padiem-voice-stt UNCHANGED", output.getvalue())
        self.assertIn("WORKER_PLAN=padiem-chat CHANGED", output.getvalue())
        self.assertIn("padiem-voice-mode1-production-release.yml SKIP", output.getvalue())
        self.assertIn("b62-production-code-deploy-gate.yml WOULD_DISPATCH mode=deploy_production_code", output.getvalue())
        self.assertNotIn("WORKER_RUN=", output.getvalue())
        dispatch.assert_not_called()

    def test_real_mode_skips_both_unchanged_and_retry_of_same_sha_rechecks_smoke(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(self.release, "plan", side_effect=lambda worker:
                release.Plan(worker, VERSION, TARGET_SHA if worker == release.EDGE else PREVIOUS_SHA,
                             "version-tag", False)), patch.object(self.release, "dispatch") as dispatch:
            self.release.execute(apply=True)
        dispatch.assert_not_called()
        self.assertEqual(output.getvalue().count(" SKIP"), 2)
        self.assertIn("WORKER_SMOKE_REQUIRED=YES", output.getvalue())

    def test_wait_or_readback_failure_stops_before_dispatching_edge(self):
        for method in ("wait", "verify"):
            output = io.StringIO()
            with self.subTest(method=method), contextlib.redirect_stdout(output), \
                    patch.object(self.release, "plan", side_effect=lambda worker:
                                 release.Plan(worker, VERSION, PREVIOUS_SHA, "version-tag", True)), \
                    patch.object(self.release, "active_version", return_value=VERSION), \
                    patch.object(self.release, "dispatch", return_value=123) as dispatch, \
                    patch.object(self.release, "wait"), patch.object(self.release, "verify"), \
                    patch.object(self.release, method, side_effect=release.ReleaseError("workflow proof failed")):
                with self.assertRaisesRegex(release.ReleaseError, "workflow proof failed"):
                    self.release.execute(apply=True)
                dispatch.assert_called_once_with(release.VOICE_STAGE)
                self.assertIn(f"WORKER_PREVIOUS_VERSION={release.GRANT.name} {VERSION}", output.getvalue())
                self.assertIn("/actions/runs/123", output.getvalue())
                self.assertNotIn("WORKER_SMOKE_REQUIRED=", output.getvalue())

    def test_wait_requires_the_returned_run_and_successful_production_job(self):
        pin = f"release-pin/{TARGET_SHA[:12]}"
        self.release._pin_branch = pin
        result = {"head_sha": TARGET_SHA, "head_branch": pin, "event": "workflow_dispatch",
                  "path": f".github/workflows/{release.VOICE_STAGE.workflow}", "status": "completed",
                  "conclusion": "success", "run_attempt": 1}
        with patch.object(self.release, "github", return_value=json.dumps(result)) as github, \
                patch.object(self.release, "production_job", return_value={"conclusion": "skipped"}) as job:
            with self.assertRaisesRegex(release.ReleaseError, "production job did not succeed"):
                self.release.wait(release.VOICE_STAGE, 123)
            github.assert_called_once_with("runs/123")
            job.assert_called_once_with(release.VOICE_STAGE, 123, 1)
        with patch.object(self.release, "github", return_value=json.dumps({**result, "head_sha": PREVIOUS_SHA})):
            with self.assertRaisesRegex(release.ReleaseError, "SHA mismatch"):
                self.release.wait(release.VOICE_STAGE, 123)
        # A run dispatched from any other branch is not this release's run.
        with patch.object(self.release, "github", return_value=json.dumps({**result, "head_branch": "main"})):
            with self.assertRaisesRegex(release.ReleaseError, "SHA mismatch"):
                self.release.wait(release.VOICE_STAGE, 123)

    def test_both_stages_wait_and_read_back_in_order(self):
        output = io.StringIO()
        calls = []
        with contextlib.redirect_stdout(output), patch.object(self.release, "plan", side_effect=lambda worker:
                release.Plan(worker, VERSION, PREVIOUS_SHA, "version-tag", worker != release.GRANT)), \
                patch.object(self.release, "active_version", return_value=VERSION), \
                patch.object(self.release, "dispatch", side_effect=lambda stage: calls.append(stage.mode) or 123), \
                patch.object(self.release, "wait", side_effect=lambda stage, _: calls.append(stage.job)), \
                patch.object(self.release, "verify", side_effect=lambda worker, _: calls.append(worker.name)):
            self.release.execute(apply=True)
        self.assertEqual(calls, ["activate", "activate", release.STT.name, release.GRANT.name,
                                 "deploy_production_code", "deploy-production-code", release.EDGE.name])
        self.assertIn("WORKER_SMOKE_REQUIRED=YES", output.getvalue())

    def test_powershell_calls_the_same_planner_before_front_and_keeps_dry_run_read_only(self):
        source = (HERE.parent / "release_chat.ps1").read_text(encoding="utf-8-sig")
        worker_step = source.split('Write-Step "2b/6 ', 1)[1].split('Write-Step "3/6 ', 1)[0]
        self.assertIn('if (-not $DryRun) { $workerArgs += "--apply" }', worker_step)
        self.assertIn('& python -B -u $workerScript @workerArgs', worker_step)
        self.assertLess(worker_step.index('$LASTEXITCODE -ne 0'), worker_step.index('Invoke-WorkerReleaseSmoke'))
        self.assertIn('elseif (-not $DryRun', worker_step)


class PostWorkerSmoke(unittest.TestCase):
    def test_common_login_and_binary_transcription_use_one_synthetic_sample(self):
        output = io.StringIO()
        with patch.object(smoke, "login_session_cookie", return_value="private-qa-cookie") as login, \
                patch.object(smoke, "fetch_object", side_effect=[{"authenticated": True}, {"text": "private result"}]) as fetch, \
                contextlib.redirect_stdout(output):
            smoke.smoke("qa-username", "qa-password")
        login.assert_called_once_with(smoke.ORIGIN, "qa-username", "qa-password")
        status, voice = (call.args[1] for call in fetch.call_args_list)
        self.assertEqual(status.full_url, smoke.ORIGIN + "/api/auth/status")
        self.assertEqual(voice.full_url, smoke.ORIGIN + "/api/voice/transcribe")
        self.assertEqual(voice.method, "POST")
        self.assertEqual(voice.get_header("Content-type"), "application/octet-stream")
        self.assertEqual(voice.get_header("X-padiem-audio-type"), "audio/wav")
        for request in (status, voice):
            self.assertEqual(request.get_header("User-agent"), smoke.USER_AGENT)
            self.assertEqual(request.get_header("Origin"), smoke.ORIGIN)
        with wave.open(io.BytesIO(voice.data), "rb") as sample:
            self.assertEqual((sample.getnchannels(), sample.getframerate()), (1, 16000))
            self.assertLess(sample.getnframes(), sample.getframerate() * 3)
        self.assertEqual(output.getvalue(), "WORKER_SMOKE_LOGIN=PASS\nWORKER_SMOKE_VOICE=PASS\n")

    def test_login_failure_stops_before_voice_and_http_200_empty_voice_fails(self):
        for payloads, code in (([{"authenticated": False}], "auth_status"),
                               ([{"authenticated": True}, {"error": {"code": "voice_stt_empty"}}], "voice_transcribe")):
            with self.subTest(code=code), patch.object(smoke, "login_session_cookie", return_value="fake-cookie"), \
                    patch.object(smoke, "fetch_object", side_effect=payloads) as fetch, \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(smoke.SmokeError, code):
                    smoke.smoke("qa", "password")
                self.assertEqual(fetch.call_count, len(payloads))


if __name__ == "__main__":
    unittest.main()
