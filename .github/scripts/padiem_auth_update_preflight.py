"""Read-only preflight for auth updates. Refuses unless baseline is approved.

The caller supplies local metadata-only API responses. No values are printed.
"""
import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path
from padiem_auth_binding_check import REVIEWED_SWITCH_VALUES, verify
from padiem_auth_client_delta import verify_delta


UUID = re.compile(r'^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$')


def validate_config(config, baseline, live_clients=None, reviewed_config=None):
    if config.get('name') != 'padiem-auth':
        raise ValueError('wrong Worker')
    bindings = baseline.get('bindings', [])
    declared = config.get('vars', {})
    if not isinstance(declared, dict):
        raise ValueError('invalid declared vars')
    reviewed = {b.get('name'): b for b in bindings if b.get('type') == 'plain_text'}
    for name, value in declared.items():
        if name in REVIEWED_SWITCH_VALUES:
            # #9378: a reviewed on/off switch is only ever the exact reviewed
            # string. The live Worker may not carry it yet (first introduction);
            # when it does, the value must already be the reviewed one, so this
            # gate never flips an existing value.
            if value != REVIEWED_SWITCH_VALUES[name]:
                raise ValueError('unreviewed declared variable')
            live = reviewed.get(name)
            if live is not None and live.get('sha256') != hashlib.sha256(value.encode('utf-8')).hexdigest():
                raise ValueError('declared variable differs from reviewed baseline')
            continue
        # PADIEM_CHAT_PASSWORD_RPC_ORIGIN: the shared-login email signup/login
        # lane's reviewed target origin for Chat's signed internal password
        # routes (no secret value is ever declared in [vars]).
        if name not in {'GOOGLE_CLIENT_ID', 'PADIEM_AUTH_CLIENTS', 'PADIEM_CHAT_PASSWORD_RPC_ORIGIN'} or not isinstance(value, str):
            raise ValueError('unreviewed declared variable')
        expected = reviewed.get(name, {}).get('sha256')
        if expected != hashlib.sha256(value.encode('utf-8')).hexdigest():
            if name != 'PADIEM_AUTH_CLIENTS' or reviewed_config is None:
                raise ValueError('declared variable differs from reviewed baseline')
            verify_delta(live_clients, value, reviewed_config['vars']['PADIEM_AUTH_CLIENTS'])

    services = [b for b in bindings if b.get('type') == 'service']
    objects = [b for b in bindings if b.get('type') == 'durable_object_namespace']
    configured_services = config.get('services', [])
    configured_objects = config.get('durable_objects', {}).get('bindings', [])
    expected_services = sorted((x['name'], x.get('service'), x.get('environment'), x.get('entrypoint')) for x in services)
    if any(set(x) - {'binding', 'service', 'environment', 'entrypoint'} for x in configured_services):
        raise ValueError('unreviewed service option')
    if any(set(x) - {'name', 'class_name', 'script_name'} for x in configured_objects):
        raise ValueError('unreviewed DO option')
    live_service_environments = {x['name']: x.get('environment') for x in services}
    def planned_environment(item):
        if 'environment' not in item and live_service_environments.get(item['binding']) == 'production':
            return 'production'
        return item.get('environment')
    planned_services = sorted((x['binding'], x.get('service'), planned_environment(x), x.get('entrypoint')) for x in configured_services)
    expected_objects = sorted((x['name'], x.get('class_name'), x.get('script_name')) for x in objects)
    planned_objects = sorted((x['name'], x.get('class_name'), x.get('script_name')) for x in configured_objects)
    def diagnose(expected, planned, properties, marker):
        if expected == planned:
            return
        def by_name(rows):
            result = {}
            for row in rows:
                name = row[0]
                if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) or name in result:
                    print(marker + '=FAIL', file=sys.stderr)
                    raise ValueError('invalid or duplicate binding name')
                result[name] = row[1:]
            return result
        old, new = by_name(expected), by_name(planned)
        print(marker + '=FAIL', file=sys.stderr)
        for name in sorted(set(old) | set(new)):
            if name not in old or name not in new:
                print(name + ' binding', file=sys.stderr)
                continue
            for index, prop in enumerate(properties):
                if old[name][index] != new[name][index]:
                    print(name + ' ' + prop, file=sys.stderr)
        raise ValueError('planned binding metadata mismatch')
    diagnose(expected_services, planned_services, ('service', 'environment', 'entrypoint'), 'PADIEM_AUTH_PREFLIGHT_SERVICE_MISMATCH')
    diagnose(expected_objects, planned_objects, ('class_name', 'script_name'), 'PADIEM_AUTH_PREFLIGHT_DO_MISMATCH')
    # Updates to Durable Object classes need a separately reviewed migration.
    if config.get('migrations') != [{'tag': 'v1', 'new_sqlite_classes': ['AuthStateObject']}]:
        raise ValueError('DO migration plan differs')
    known = {'name', 'main', 'compatibility_date', 'workers_dev', 'services', 'durable_objects', 'migrations', 'vars', 'observability', 'env'}
    if set(config) - known:
        raise ValueError('unreviewed Worker config')
    # #7604: only this isolated staging declaration is reviewed. It does not
    # replace or relax the production/live binding comparisons above. Staging
    # cannot point its services or AUTH_STATE at production, override migrations,
    # or introduce credentials/routes through an otherwise unchecked env block.
    if 'env' in config and config['env'] != {'staging': {
        'name': 'padiem-auth-staging',
        'services': [
            {'binding': 'IDENTITY_AUTHORITY', 'service': 'padiem-control-plane-identity-staging'},
            {'binding': 'COMMON_LOGIN_DELETION_RECORD',
             'service': 'padiem-control-plane-identity-staging',
             'entrypoint': 'CommonLoginDeletionRecord'},
        ],
        'durable_objects': {'bindings': [{'name': 'AUTH_STATE', 'class_name': 'AuthStateObject'}]},
    }}:
        raise ValueError('unreviewed staging config')
    # #7542 P0-C: log retention only, never automatic invocation logs (sign-in
    # URLs carry one-time codes and state).
    if 'observability' in config and config['observability'] != {
        'enabled': True, 'head_sampling_rate': 1, 'logs': {'invocation_logs': False},
    }:
        raise ValueError('unreviewed observability config')


def verify_deployment(deployments, expected):
    if not UUID.fullmatch(expected):
        raise ValueError('invalid expected version')
    if not isinstance(deployments, list) or not deployments:
        raise ValueError('no deployment history')
    current = max(deployments, key=lambda d: d.get('created_on', ''))
    versions = current.get('versions')
    if not isinstance(versions, list) or len(versions) != 1 or versions[0].get('version_id') != expected or versions[0].get('percentage') != 100:
        raise ValueError('current version changed or traffic split')


def main():
    if len(sys.argv) not in (5, 6):
        raise SystemExit('usage: SETTINGS BASELINE DEPLOYMENTS EXPECTED_VERSION [REVIEWED_CONFIG]')
    def read(path):
        return json.loads(Path(path).read_text(encoding='utf-8'))
    baseline = read(sys.argv[2])
    settings = read(sys.argv[1])
    verify(settings, baseline)
    reviewed = None
    if len(sys.argv) == 6:
        with open(sys.argv[5], 'rb') as approved:
            reviewed = tomllib.load(approved)
    with open('apps/padiem-auth/wrangler.toml', 'rb') as f:
        validate_config(tomllib.load(f), settings['result'], settings.get('client_fingerprints'), reviewed)
    verify_deployment(read(sys.argv[3]), sys.argv[4])
    print('approved binding baseline, planned config and active version: PASS')


if __name__ == '__main__':
    main()
