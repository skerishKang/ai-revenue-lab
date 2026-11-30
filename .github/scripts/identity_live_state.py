"""Classify the live identity Worker for the read-only audit; pure, no network.

The audit compared the served deployment with the newest uploaded version. After
an identity rollback those differ on purpose: the served version is an earlier
deployment that predates the broken one. This accepts exactly that state and
fails on anything else.
"""

import json
import sys
from datetime import datetime, timezone

CURRENT = 'current'
ROLLED_BACK = 'rolled_back'


class LiveStateError(ValueError):
    """The live state is not one this audit recognizes, so the audit fails."""


def _stamp(raw):
    if not isinstance(raw, str) or not raw:
        raise LiveStateError('deployment created_on missing')
    try:
        stamp = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        raise LiveStateError('deployment created_on invalid') from None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _serves(deployment, version_id):
    if not isinstance(deployment, dict):
        return False
    served = deployment.get('versions')
    if not isinstance(served, list):
        return False
    return any(isinstance(item, dict) and item.get('version_id') == version_id for item in served)


def _active(deployment):
    """The one version a deployment serves at 100%, or None."""
    if not isinstance(deployment, dict):
        return None
    served = deployment.get('versions')
    if not isinstance(served, list) or len(served) != 1 or not isinstance(served[0], dict):
        return None
    version_id = served[0].get('version_id')
    if served[0].get('percentage') != 100 or not isinstance(version_id, str) or not version_id:
        return None
    return version_id


def classify_live_state(deployments, versions):
    """Return (state, active, latest).

    deployments: result.deployments, newest first. versions: result.items, newest first.
    CURRENT: the served version is the newest upload.
    ROLLED_BACK: the served version is an earlier deployment (created before the
    newest upload was deployed), and the newest upload was deployed and replaced.
    """
    if not isinstance(deployments, list) or not deployments:
        raise LiveStateError('deployments unavailable')
    active = _active(deployments[0])
    if active is None:
        raise LiveStateError('served deployment is split, missing, or unreadable')
    if not isinstance(versions, list) or not versions or not isinstance(versions[0], dict):
        raise LiveStateError('latest version unavailable')
    latest = versions[0].get('id')
    if not isinstance(latest, str) or not latest:
        raise LiveStateError('latest version id missing')
    if active == latest:
        return CURRENT, active, latest
    deployed_latest = [item for item in deployments if _serves(item, latest)]
    if not deployed_latest:
        raise LiveStateError('latest version was never deployed')
    latest_deployed_at = max(_stamp(item.get('created_on')) for item in deployed_latest)
    earlier = [
        item for item in deployments
        if _serves(item, active) and _stamp(item.get('created_on')) < latest_deployed_at
    ]
    if not earlier:
        raise LiveStateError('served version is not an earlier deployment')
    return ROLLED_BACK, active, latest


def _result(path):
    with open(path, encoding='utf-8') as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict) or payload.get('success') is not True:
        raise LiveStateError('api response is not successful')
    result = payload.get('result')
    if not isinstance(result, dict):
        raise LiveStateError('api response has no result')
    return result


def main(argv):
    if len(argv) != 3:
        print('usage: identity_live_state.py DEPLOYMENTS.json VERSIONS.json', file=sys.stderr)
        return 2
    try:
        deployments = _result(argv[1]).get('deployments')
        versions = _result(argv[2]).get('items')
        state, active, latest = classify_live_state(deployments, versions)
    except (LiveStateError, OSError, ValueError) as exc:
        print(f'IDENTITY_STATE=UNKNOWN {exc}', file=sys.stderr)
        return 1
    print(state, active, latest)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))
