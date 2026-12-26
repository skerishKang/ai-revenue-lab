"""Source-to-candidate contract for a Windows helper/parser release.

No files are published or installed by these tests.
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[3]
CONNECT = ROOT / "apps" / "claw-connect"
SERVER = ROOT / "apps" / "padiem-chat" / "app"
WORKFLOW = ROOT / ".github" / "workflows" / "pc-helper-release-candidate.yml"


def _function(source, name):
    """The source text of one top-level function."""
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(f"{name} is not defined")


def _code_words(source):
    """Every name, attribute, imported module and string the code uses. Comments do not count."""
    words = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            words.add(node.id)
        elif isinstance(node, ast.Attribute):
            words.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            words.add(node.value)
        elif isinstance(node, ast.ImportFrom):
            words.update((node.module or "").split("."))
            words.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            words.update(part for alias in node.names for part in alias.name.split("."))
    return words


class HelperReleaseCandidateContract(unittest.TestCase):
    def test_source_changes_build_reviewable_candidate_on_pull_request_and_main(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("  pull_request:", workflow)
        self.assertIn("  push:", workflow)
        self.assertIn("    branches: [main]", workflow)
        self.assertIn('      - "apps/claw-connect/**"', workflow)
        self.assertIn("  workflow_dispatch:", workflow)
        self.assertIn("runs-on: windows-latest", workflow)
        self.assertIn("release-windows-paired-helper.ps1 -OutRoot", workflow)
        self.assertNotRegex(
            workflow, r"release-windows-paired-helper\.ps1[^\n]*-Publish\b"
        )
        self.assertIn("actions/upload-artifact@v4", workflow)
        self.assertIn("if-no-files-found: error", workflow)
        self.assertIn("CANDIDATE_PUBLISHED=NO", workflow)

    def test_both_binaries_share_the_one_source_version(self):
        source = (CONNECT / "claw_connect" / "__init__.py").read_text(encoding="utf-8")
        helper = (CONNECT / "build-windows-helper.ps1").read_text(encoding="utf-8")
        parser = (CONNECT / "build-windows-document-parser.ps1").read_text(encoding="utf-8")
        assembler = (CONNECT / "assemble-windows-pc-helper-release.ps1").read_text(
            encoding="utf-8"
        )
        self.assertRegex(source, r'(?m)^CONNECT_VERSION = "[0-9]+\.[0-9]+\.[0-9]+(?:-rc[0-9]+)?"$')
        for script in (helper, parser, assembler):
            self.assertIn("CONNECT_VERSION", script)
        self.assertIn("Parser version differs from helper release", assembler)
        self.assertIn("Helper build receipt/version/digest mismatch", assembler)
        self.assertIn("pc-helper-manifest.json", assembler)

    def test_paired_release_stays_manual_and_checks_served_digest(self):
        script = (CONNECT / "release-windows-paired-helper.ps1").read_text(encoding="utf-8")
        publish = (CONNECT / "release-windows-paired-publish.ps1").read_text(encoding="utf-8")
        self.assertIn("[switch]$Publish", script)
        self.assertIn("if($Publish)", script)
        self.assertIn("release-windows-paired-publish.ps1", script)
        self.assertIn("immutable_release_conflict", publish)
        self.assertIn("paired_served_digest_mismatch", publish)
        self.assertIn("production_config_changed=$false", script)

    def test_server_offer_uses_configured_digest_not_source_version(self):
        server = (SERVER / "pc_helper_version_routes.py").read_text(encoding="utf-8")
        rollout = (SERVER / "pc_helper_rollout.py").read_text(encoding="utf-8")
        # The configured digests make the candidate the server reads.
        manifest = _function(server, "helper_manifest")
        self.assertIn('getattr(state, "pc_pairing_user_helper_sha256", None)', manifest)
        self.assertIn('getattr(state, "pc_pairing_user_parser_sha256", None)', manifest)
        self.assertIn('getattr(state, "pc_pairing_user_manifest_sha256", None)', manifest)
        self.assertIn("url, sha = pair", manifest)
        self.assertIn('"sha256": sha', manifest)
        # A release is recorded only when its digests are the configured ones.
        adoption = _function(server, "_adoption")
        self.assertIn("candidate = helper_manifest(state)", adoption)
        self.assertIn('candidate["sha256"] != body["candidate_sha256"]', adoption)
        self.assertIn('candidate.get("release_manifest_sha256") != body["candidate_manifest_sha256"]', adoption)
        self.assertIn("changed = adopt_plan(plan, candidate)", adoption)
        # Both the first record and a later one take the candidate itself.
        self.assertEqual(_function(rollout, "adopt_plan").count('"target": _snapshot(candidate)'), 2)
        # The updater is offered that recorded release and nothing else.
        answer = _function(server, "pc_helper_version")
        self.assertIn("manifest = helper_manifest(request.app.state)", answer)
        self.assertIn("await updater_offer(request.app.state, manifest,", answer)
        offered = _function(rollout, "updater_offer")
        self.assertIn("plan = await load_plan(state, candidate)", offered)
        self.assertIn("given = offer(plan,", offered)
        # The version written in the Connector source never takes part.
        for source in (server, rollout):
            self.assertNotIn("CONNECT_VERSION", _code_words(source))
            self.assertNotIn("claw_connect", _code_words(source))


if __name__ == "__main__":
    unittest.main()
