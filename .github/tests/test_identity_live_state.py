import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / '.github' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from identity_live_state import CURRENT, ROLLED_BACK, LiveStateError, classify_live_state  # noqa: E402

NEW = 'synthetic-newest-upload'
OLD = 'synthetic-earlier-version'


def dep(created_on, *version_ids, percentage=100):
    return {
        'created_on': created_on,
        'versions': [{'version_id': v, 'percentage': percentage} for v in version_ids],
    }


def items(*ids):
    return [{'id': i} for i in ids]


ROLLBACK_HISTORY = [
    dep('2026-11-30T01:39:00Z', OLD),   # the rollback to the earlier version
    dep('2026-11-30T01:25:00Z', NEW),   # the broken deployment, later replaced
    dep('2026-11-01T10:00:00Z', OLD),   # the earlier deployment of that version
]


class LiveStateClassification(unittest.TestCase):
    def test_same_version_passes_as_current(self):
        state, active, latest = classify_live_state([dep('2026-11-30T01:25:00Z', NEW)], items(NEW))
        self.assertEqual((state, active, latest), (CURRENT, NEW, NEW))

    def test_rolled_back_to_an_earlier_deployment_passes_with_previous_as_active(self):
        state, active, latest = classify_live_state(ROLLBACK_HISTORY, items(NEW, OLD))
        self.assertEqual(state, ROLLED_BACK)
        self.assertEqual(active, OLD)   # previous identity version = the good one now served
        self.assertEqual(latest, NEW)

    def test_unknown_states_fail(self):
        cases = {
            'latest never deployed': (
                [dep('2026-11-01T10:00:00Z', OLD)], items(NEW, OLD)),
            'served version has no earlier deployment': (
                [dep('2026-11-30T01:39:00Z', OLD), dep('2026-11-30T01:25:00Z', NEW)], items(NEW, OLD)),
            'served deployment splits traffic over two versions': (
                [{'created_on': '2026-11-30T01:39:00Z', 'versions': [
                    {'version_id': OLD, 'percentage': 50}, {'version_id': NEW, 'percentage': 50}]},
                 dep('2026-11-30T01:25:00Z', NEW)], items(NEW, OLD)),
            'served deployment at a partial percentage': (
                [dep('2026-11-30T01:39:00Z', OLD, percentage=60), dep('2026-11-30T01:25:00Z', NEW)], items(NEW, OLD)),
            'no deployments': ([], items(NEW)),
            'no latest version': (ROLLBACK_HISTORY, []),
            'latest version without an id': (ROLLBACK_HISTORY, [{'name': NEW}]),
            'deployment without created_on': (
                [dep('2026-11-30T01:39:00Z', OLD), {'versions': [{'version_id': NEW, 'percentage': 100}]},
                 dep('2026-11-01T10:00:00Z', OLD)], items(NEW, OLD)),
            'deployment with an unreadable created_on': (
                [dep('2026-11-30T01:39:00Z', OLD), dep('not-a-date', NEW), dep('2026-11-01T10:00:00Z', OLD)],
                items(NEW, OLD)),
        }
        for label, (deployments, versions) in cases.items():
            with self.subTest(label), self.assertRaises(LiveStateError):
                classify_live_state(deployments, versions)


class LiveStateCommandLine(unittest.TestCase):
    def run_cli(self, deployments, versions):
        with tempfile.TemporaryDirectory() as tmp:
            dep_path = Path(tmp) / 'deployments.json'
            ver_path = Path(tmp) / 'versions.json'
            dep_path.write_text(json.dumps({'success': True, 'result': {'deployments': deployments}}))
            ver_path.write_text(json.dumps({'success': True, 'result': {'items': versions}}))
            return subprocess.run(
                [sys.executable, str(SCRIPTS / 'identity_live_state.py'), str(dep_path), str(ver_path)],
                capture_output=True, text=True,
            )

    def test_rolled_back_state_prints_the_previous_version_as_active(self):
        done = self.run_cli(ROLLBACK_HISTORY, items(NEW, OLD))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split(), [ROLLED_BACK, OLD, NEW])

    def test_unknown_state_exits_nonzero_with_a_reason(self):
        done = self.run_cli([dep('2026-11-30T01:25:00Z', NEW)], items(NEW))
        self.assertEqual(done.returncode, 0, done.stderr)  # served and newest: current
        done = self.run_cli([dep('2026-11-01T10:00:00Z', OLD)], items(NEW, OLD))
        self.assertEqual(done.returncode, 1)
        self.assertIn('IDENTITY_STATE=UNKNOWN', done.stderr)


class WorkflowWiring(unittest.TestCase):
    def test_readonly_audit_uses_the_classifier_and_keeps_its_outputs(self):
        workflow = (ROOT / '.github/workflows/b54-control-plane-identity-production-redeploy.yml').read_text(encoding='utf-8')
        audit = workflow[workflow.index('  cloudflare-readonly:'):workflow.index('  redeploy-identity-worker:')]
        self.assertIn('identity_live_state.py', audit)
        self.assertIn('ACTIVE_EQUALS_LATEST=PASS', audit)
        self.assertIn('echo "previous_identity_version=${active}" >> "${GITHUB_OUTPUT}"', audit)
        self.assertNotIn('test "${active}" = "${latest}"', audit)


if __name__ == '__main__':
    unittest.main()
