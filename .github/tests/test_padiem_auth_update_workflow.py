import unittest
from pathlib import Path
class Workflow(unittest.TestCase):
    def test_key_generation_not_invoked_and_preflight_is_required(self):
        text = (Path(__file__).resolve().parents[1] / 'workflows/padiem-auth-update-gate.yml').read_text()
        self.assertNotIn('bootstrap-deploy', text)
        self.assertNotIn('secret put', text)
        self.assertIn('padiem_auth_update_key_guard.py deploy --keep-vars', text)
        from importlib.util import spec_from_file_location, module_from_spec
        path = Path(__file__).resolve().parents[1] / 'scripts/padiem_auth_update_key_guard.py'
        spec = spec_from_file_location('real_key_guard', path)
        guard = module_from_spec(spec)
        spec.loader.exec_module(guard)
        self.assertEqual(guard.deploy_command('apps/padiem-auth/wrangler.toml', keep_vars=True),
                         ['npx', '--no-install', 'wrangler', 'deploy', '--config',
                          'apps/padiem-auth/wrangler.toml', '--keep-vars'])
        with self.assertRaises(ValueError):
            guard.deploy_command('apps/padiem-auth/wrangler.toml', keep_vars=False)
        self.assertIn('wrangler rollback "$ROLLBACK_VERSION"', text)
        self.assertIn('Require previous exact-SHA readonly', text)
        self.assertIn('padiem_auth_update_preflight.py', text)
        self.assertIn('padiem_auth_update_rollback_check.py', text)
        self.assertIn('padiem_auth_update_served.py', text)
    def test_postdeploy_mismatch_fails_with_version_marker(self):
        text = (Path(__file__).resolve().parents[1] / 'workflows/padiem-auth-update-gate.yml').read_text()
        self.assertIn('if ! python .github/scripts/padiem_auth_post_update_guard.py', text)
        self.assertIn('PADIEM_AUTH_POSTDEPLOY_BINDING_MISMATCH=FAIL', text)
        start = text.index('PADIEM_AUTH_POSTDEPLOY_BINDING_MISMATCH=FAIL')
        self.assertIn('PRE_DEPLOY_SERVED_VERSION_ID=$CURRENT_VERSION', text[start:start + 240])
        self.assertIn('exit 1', text[start:start + 240])

    def test_rollback_key_failure_marker_is_wired(self):
        text = (Path(__file__).resolve().parents[1] / 'workflows/padiem-auth-update-gate.yml').read_text()
        start = text.rindex('if ! python .github/scripts/padiem_auth_update_key_guard.py compare')
        tail = text[start:]
        self.assertIn('PADIEM_AUTH_ROLLBACK_SIGNING_KEY_MISMATCH=FAIL', tail)
        self.assertIn('exit 1', tail)

    # #9499: one real QA login after an update, automatic rollback on failure.
    def test_real_login_smoke_runs_on_update_only_and_rolls_back_on_failure(self):
        text = (Path(__file__).resolve().parents[1] / 'workflows/padiem-auth-update-gate.yml').read_text()
        # The proof sits right after the post-update binding validation.
        self.assertLess(text.index('Validate served binding baseline after change'),
                        text.index('Real QA login smoke'))
        # update only: the step's own condition, and no negated form anywhere,
        # so readonly and rollback never run it.
        self.assertIn("if: inputs.mode == 'update'", text)
        self.assertNotIn("inputs.mode != 'update'", text)
        # A failed login rolls the pre-update version back immediately, logs
        # the rollback with the version id only, and leaves the gate red.
        body = text[text.index('Real QA login smoke'):]
        self.assertIn('if python .github/scripts/padiem_auth_post_update_login.py', body)
        self.assertIn('wrangler rollback "$CURRENT_VERSION" --name padiem-auth', body)
        self.assertIn('AUTH_POST_UPDATE_LOGIN_ROLLBACK=', body)
        self.assertIn('exit 1', body)
        # No secret is ever echoed; the QA secrets keep their existing names,
        # and the allow list defaults to the QA identity with a dedicated
        # override secret available.
        self.assertIn('QA_SMOKE_USERNAME: ${{ secrets.QA_SMOKE_USERNAME }}', text)
        self.assertIn('QA_SMOKE_PASSWORD: ${{ secrets.QA_SMOKE_PASSWORD }}', text)
        self.assertIn("secrets.PADIEM_AUTH_QA_LOGIN_ALLOW || secrets.QA_SMOKE_USERNAME", text)
        self.assertNotIn('echo "$QA_SMOKE', text)
        self.assertNotIn("echo '$QA_SMOKE", text)
        # The existing guardrails stay untouched.
        self.assertIn('Require previous exact-SHA readonly', text)
        self.assertIn('padiem_auth_update_preflight.py', text)
        self.assertIn('padiem_auth_update_key_guard.py deploy --keep-vars', text)

if __name__ == '__main__': unittest.main()
