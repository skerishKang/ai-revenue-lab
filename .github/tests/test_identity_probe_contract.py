import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '.github' / 'scripts'))
from identity_probe_contract import classify_probe_file, classify_probe_response  # noqa: E402

PROOF = json.dumps({'ok': False, 'error': {'code': 'rpc_proof_required'}}).encode()


class ProbeVerdict(unittest.TestCase):
    def test_403_with_the_proof_required_code_passes(self):
        self.assertEqual(classify_probe_response(403, PROOF), 'pass')

    def test_404_fails_even_when_the_body_carries_the_code(self):
        # A wrong path or a removed route answers 404. That must never pass.
        self.assertEqual(classify_probe_response(404, PROOF), 'fail')
        self.assertEqual(classify_probe_response(404, b'Not Found'), 'fail')

    def test_other_4xx_fail(self):
        for status in (400, 401, 405, 409, 422):
            self.assertEqual(classify_probe_response(status, PROOF), 'fail', status)

    def test_403_without_the_proof_required_code_fails(self):
        bodies = (
            b'',
            b'Forbidden',
            b'{}',
            b'{"error": {}}',
            b'{"error": {"code": "rpc_service_id_required"}}',
            b'{"error": "rpc_proof_required"}',
            b'[1]',
            b'\xff\xfe',
        )
        for body in bodies:
            self.assertEqual(classify_probe_response(403, body), 'fail', body)

    def test_5xx_rolls_back_whatever_the_body(self):
        for status in (500, 502, 503, 599):
            self.assertEqual(classify_probe_response(status, b''), 'rollback', status)
            self.assertEqual(classify_probe_response(status, PROOF), 'rollback', status)

    def test_no_response_is_retried(self):
        self.assertEqual(classify_probe_response(0, b''), 'retry')

    def test_2xx_and_3xx_fail_even_with_the_code_in_the_body(self):
        for status in (200, 201, 204, 301, 302):
            self.assertEqual(classify_probe_response(status, PROOF), 'fail', status)

    def test_non_integer_status_is_rejected(self):
        for bad in ('403', None, True):
            with self.assertRaises(TypeError):
                classify_probe_response(bad, PROOF)

    def test_file_reader_uses_the_saved_body_and_treats_a_missing_file_as_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / 'body.json'
            body.write_bytes(PROOF)
            self.assertEqual(classify_probe_file(403, str(body)), 'pass')
            self.assertEqual(classify_probe_file(404, str(body)), 'fail')
            self.assertEqual(classify_probe_file(403, str(Path(tmp) / 'missing.json')), 'fail')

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
        self.assertIn('classify_probe_file', probe_step)
        self.assertNotIn('x-padiem-service', probe_step)
        self.assertIn('exit 1', probe_step)


if __name__ == '__main__':
    unittest.main()
