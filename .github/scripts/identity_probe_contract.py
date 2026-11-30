"""Verdict for the post-deploy probe of the identity Worker; pure, no network."""

import json
from pathlib import Path

PROOF_REQUIRED = 'rpc_proof_required'
_MAX_BODY_BYTES = 4096


def _error_code(body: bytes):
    try:
        payload = json.loads(body.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get('error'), dict):
        return None
    return payload['error'].get('code')


def classify_probe_response(status: int, body: bytes) -> str:
    """Classify an UNSIGNED POST to the signed-only identity RPC door.

    'pass'     : 403 whose JSON body has error.code == rpc_proof_required. The door
                 refused the unsigned request, so the route is live and gated.
    'rollback' : 5xx. The new build failed on the path; roll back at once.
    'retry'    : no HTTP response (status 0); probe again.
    'fail'     : everything else: 404 (wrong path or removed route), other 4xx,
                 a 403 without that code, and 2xx/3xx (an unsigned request was
                 accepted). The job fails, and the failure path rolls back.
    """
    if isinstance(status, bool) or not isinstance(status, int):
        raise TypeError('probe status must be an int')
    if isinstance(body, str):
        body = body.encode('utf-8')
    if status == 0:
        return 'retry'
    if 500 <= status <= 599:
        return 'rollback'
    if status == 403 and _error_code(body) == PROOF_REQUIRED:
        return 'pass'
    return 'fail'


def classify_probe_file(status: int, path: str) -> str:
    """Classify using a bounded prefix of the saved response body; a missing file is an empty body."""
    body_path = Path(path)
    body = body_path.read_bytes()[:_MAX_BODY_BYTES] if body_path.is_file() else b''
    return classify_probe_response(status, body)
