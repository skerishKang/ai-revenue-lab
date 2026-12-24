import hashlib
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from padiem_auth_client_delta import fingerprints
from padiem_auth_post_update_guard import verify_after


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class PostUpdate(unittest.TestCase):
    def test_reviewed_client_edit_updates_served_digest_and_nothing_else(self):
        before_clients = json.dumps({'b62': {'value': 'existing'}, 'b62-staging': {'value': 'approved'},
                                     'lovetree-4-0': {'value': 'pre'}})
        after_clients = json.dumps({'b62': {'value': 'existing'}, 'b62-staging': {'value': 'approved'},
                                    'lovetree-4-0': {'value': 'lovetree-with-email'}})
        bindings = [{'name': 'PADIEM_AUTH_CLIENTS', 'type': 'plain_text', 'sha256': digest(before_clients)}, {'name': 'KEY', 'type': 'secret_text'}]
        before = {'success': True, 'result': {'bindings': bindings}, 'client_fingerprints': fingerprints(before_clients)}
        after = {'success': True, 'result': {'bindings': [{**bindings[0], 'sha256': digest(after_clients)}, bindings[1]]}}
        config = {'vars': {'PADIEM_AUTH_CLIENTS': after_clients}}
        self.assertTrue(verify_after(before, after, config, config))
        for modified in ({'success': True, 'result': {'bindings': after['result']['bindings'][:-1]}}, {'success': False}, before):
            with self.subTest(case=modified), self.assertRaises(ValueError):
                verify_after(before, modified, config, config)
        bad = json.dumps({'b62': {'value': 'changed'}, 'b62-staging': {'value': 'approved'},
                          'lovetree-4-0': {'value': 'lovetree-with-email'}})
        with self.assertRaises(ValueError):
            verify_after(before, after, {'vars': {'PADIEM_AUTH_CLIENTS': bad}}, config)


    def test_a_reviewed_new_client_is_expected_after_the_update(self):
        served = json.dumps({'b62': {'value': 'existing'}, 'b62-staging': {'value': 'approved'}})
        added = json.dumps({**json.loads(served), 'global-classroom': {'value': 'reviewed'}})
        plain = {'name': 'PADIEM_AUTH_CLIENTS', 'type': 'plain_text', 'sha256': digest(served)}
        before = {'success': True, 'result': {'bindings': [plain]}, 'client_fingerprints': fingerprints(served)}
        after = {'success': True, 'result': {'bindings': [{**plain, 'sha256': digest(added)}]}}
        config = {'vars': {'PADIEM_AUTH_CLIENTS': added}}
        self.assertTrue(verify_after(before, after, config, config))
        # The update did not take: the Worker still serves the previous clients.
        with self.assertRaises(ValueError):
            verify_after(before, before, config, config)
        # The deployed text is not the reviewed one.
        with self.assertRaises(ValueError):
            verify_after(before, after, config, {'vars': {'PADIEM_AUTH_CLIENTS': served}})

    def test_deployed_service_target_or_environment_change_is_rejected(self):
        clients = json.dumps({'b62': {'value': 'existing'}})
        service = {'name':'IDENTITY_AUTHORITY','type':'service','service':'expected','environment':'production'}
        plain = {'name':'PADIEM_AUTH_CLIENTS','type':'plain_text','sha256':digest(clients)}
        before = {'success':True,'result':{'bindings':[service,plain]},'client_fingerprints':fingerprints(clients)}
        config = {'vars':{'PADIEM_AUTH_CLIENTS':clients}}
        self.assertTrue(verify_after(before, before, config, config))
        for change in ({**service,'service':'wrong'}, {**service,'environment':'staging'}):
            after = {'success':True,'result':{'bindings':[change,plain]}}
            with self.assertRaises(ValueError):
                verify_after(before, after, config, config)

    def test_reviewed_switch_variables_are_expected_after_a_first_deploy(self):
        names = ('PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED', 'PADIEM_AUTH_EMAIL_RECOVERY_ENABLED', 'PADIEM_AUTH_PASSWORD_FIND_ENABLED')
        clients = json.dumps({'b62': {'value': 'existing'}})
        plain = {'name': 'PADIEM_AUTH_CLIENTS', 'type': 'plain_text', 'sha256': digest(clients)}
        before = {'success': True, 'result': {'bindings': [plain]}, 'client_fingerprints': fingerprints(clients)}
        config = {'vars': {'PADIEM_AUTH_CLIENTS': clients, **{name: 'true' for name in names}}}
        switches = [{'name': name, 'type': 'plain_text', 'sha256': digest('true')} for name in names]
        after = {'success': True, 'result': {'bindings': [plain, *switches]}}
        self.assertTrue(verify_after(before, after, config, config))
        confirmation = {'name': 'PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED', 'type': 'plain_text', 'sha256': digest('true')}
        # Served without the switches, with one of them, with another value, or with an extra name: refused.
        for served in ([plain], [plain, switches[0]],
                       [plain, switches[0], {**switches[1], 'sha256': digest('false')}],
                       [plain, *switches, confirmation]):
            with self.subTest(served=served), self.assertRaises(ValueError):
                verify_after(before, {'success': True, 'result': {'bindings': served}}, config, config)
        # A config value other than the reviewed one is refused.
        with self.assertRaises(ValueError):
            verify_after(before, after, {'vars': {**config['vars'], names[0]: 'false'}}, config)
        # Already deployed with the reviewed value: nothing new is expected.
        already = {**before, 'result': {'bindings': [plain, *switches]}}
        self.assertTrue(verify_after(already, after, config, config))
        # Already deployed with another value: the gate does not overwrite it.
        flipped = {**before, 'result': {'bindings': [plain, switches[0], {**switches[1], 'sha256': digest('false')}]}}
        with self.assertRaises(ValueError):
            verify_after(flipped, after, config, config)


if __name__ == '__main__':
    unittest.main()
