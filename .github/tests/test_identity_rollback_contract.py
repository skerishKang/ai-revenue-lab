import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from identity_rollback_contract import current_deployment, validate_confirmation, validate_post, FAIL

class RollbackContract(unittest.TestCase):
    def test_valid_and_invalid_confirmation(self):
        sha = 'a'*40
        cur = '11111111-1111-4111-8111-111111111111'
        target = '22222222-2222-4222-8222-222222222222'
        phrase = f'ROLLBACK_PADIEM_CONTROL_PLANE_IDENTITY_rollback_identity_worker_{sha}_{cur}_{target}'
        self.assertTrue(validate_confirmation('rollback_identity_worker', sha, cur, target, phrase))
        with self.assertRaises(ValueError):
            validate_confirmation('rollback_identity_worker', sha, cur, target, phrase+'x')
    def test_post_success_and_version_or_binding_mismatch(self):
        target = '22222222-2222-4222-8222-222222222222'
        bindings = [{'name':'A','type':'secret_text'},{'name':'B','type':'durable_object_namespace','class_name':'X'}]
        good = [{'versions':[{'version_id':target,'percentage':100}]}]
        self.assertTrue(validate_post(good,target,bindings,bindings))
        for deployments, after in (([{'versions':[{'version_id':target,'percentage':50}]}], bindings), (good,bindings[:1])):
            with self.assertRaisesRegex(ValueError,FAIL):
                validate_post(deployments,target,bindings,after)

    def test_current_deployment_is_the_newest_not_the_first_listed(self):
        # wrangler lists oldest first: index 0 is the stale deployment.
        old = {'created_on': '2026-11-01T10:00:00.000Z', 'versions': [{'version_id': 'old', 'percentage': 100}]}
        new = {'created_on': '2026-11-02T10:00:00.000Z', 'versions': [{'version_id': 'new', 'percentage': 100}]}
        self.assertIs(current_deployment([old, new]), new)
        self.assertIs(current_deployment([new, old]), new)

    def test_current_deployment_fails_closed_on_missing_or_ambiguous_stamps(self):
        with self.assertRaises(ValueError):
            current_deployment([])
        with self.assertRaises(ValueError):
            current_deployment([{'versions': []}])
        same = {'created_on': '2026-11-02T10:00:00Z', 'versions': []}
        with self.assertRaises(ValueError):
            current_deployment([dict(same), dict(same, versions=[{'version_id': 'x'}])])

    def test_rollback_job_selects_the_current_deployment_not_index_zero(self):
        workflow = (Path(__file__).resolve().parents[1] / 'workflows/b54-control-plane-identity-production-redeploy.yml').read_text(encoding='utf-8')
        job = workflow[workflow.index('  rollback-identity-worker:'):]
        self.assertIn('from identity_rollback_contract import current_deployment', job)
        self.assertNotIn('v=d[0]["versions"]', job)

    def test_workflow_wires_exact_target_and_existing_secret_check(self):
        workflow = (Path(__file__).resolve().parents[1] / 'workflows/b54-control-plane-identity-production-redeploy.yml').read_text(encoding='utf-8')
        job = workflow[workflow.index('  rollback-identity-worker:'):]
        self.assertIn('wrangler versions view "$ROLLBACK_VERSION"', job)
        self.assertIn('wrangler deployments list --name "$IDENTITY_WORKER"', job)
        self.assertIn('wrangler rollback "$ROLLBACK_VERSION" --name "$IDENTITY_WORKER"', job)
        self.assertIn('target["resources"]["bindings"]', job)
        self.assertIn('validate_post(', job)
        self.assertIn('CONTROL_PLANE_IDENTITY_LOOKUP_KEY', job)
        self.assertIn('GOOGLE_CONNECT_TICKET_KEY', job)
        self.assertIn('IDENTITY_ROLLBACK_POSTCHECK=FAIL', job)

if __name__ == '__main__': unittest.main()
