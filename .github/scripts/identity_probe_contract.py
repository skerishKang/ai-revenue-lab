"""Verdict for the post-deploy probe of the identity Worker; pure, no network."""


def classify_probe_status(status: int) -> str:
    """Classify the HTTP status of an UNSIGNED POST to the signed-only identity RPC door.

    4xx -> 'pass': the door refused the unsigned request.
    5xx -> 'rollback': the new build failed on the path; roll back at once.
    0   -> 'retry': no HTTP response (transport error); probe again.
    any other status (2xx, 3xx) -> 'fail': an unsigned request was accepted or the
    answer is unexpected; the job fails and the failure path rolls back.
    """
    if isinstance(status, bool) or not isinstance(status, int):
        raise TypeError('probe status must be an int')
    if status == 0:
        return 'retry'
    if 400 <= status <= 499:
        return 'pass'
    if 500 <= status <= 599:
        return 'rollback'
    return 'fail'
