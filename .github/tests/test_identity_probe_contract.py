import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '.github' / 'scripts'))
from identity_probe_contract import classify_probe_status  # noqa: E402


class ProbeVerdict(unittest.TestCase):
    def test_4xx_passes_because_the_unsigned_request_was_refused(self):
        for status in (400, 401, 403, 404, 405):
            self.assertEqual(classify_probe_status(status), 'pass', status)

    def test_5xx_rolls_back(self):
        for status in (500, 502, 503, 599):
            self.assertEqual(classify_probe_status(status), 'rollback', status)

    def test_no_response_is_retried(self):
        self.assertEqual(classify_probe_status(0), 'retry')

    def test_2xx_and_3xx_fail_because_an_unsigned_request_was_not_refused(self):
        for status in (200, 201, 204, 301, 302):
            self.assertEqual(classify_probe_status(status), 'fail', status)

    def test_non_integer_status_is_rejected(self):
        for bad in ('403', None, True):
            with self.assertRaises(TypeError):
                classify_probe_status(bad)

    def test_workflow_probes_after_redeploy_and_before_auto_rollback(self):
        workflow = (ROOT / '.github/workflows/b54-control-plane-identity-production-redeploy.yml').read_text(encoding='utf-8')
        job = workflow[workflow.index('  redeploy-identity-worker:'):workflow.index('  rollback-identity-worker:')]
        verified = job.index('IDENTITY_ONLY_REDEPLOY=PASS')
        probe = job.index('      - name: Post-deploy probe')
        rollback = job.index('      - name: Auto-rollback identity Worker')
        self.assertLess(verified, probe)
        self.assertLess(probe, rollback)
        probe_step = job[probe:rollback]
        self.assertIn('-X POST', probe_step)
        self.assertIn('/internal/rpc/resolve_current_auth_session', probe_step)
        self.assertIn('classify_probe_status', probe_step)
        self.assertNotIn('x-padiem-service', probe_step)
        self.assertIn('exit 1', probe_step)


if __name__ == '__main__':
    unittest.main()
