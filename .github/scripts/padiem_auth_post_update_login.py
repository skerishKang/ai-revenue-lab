#!/usr/bin/env python3
"""#9499: prove a real password login right after the auth server update.

The 2026-12-06 auth update passed every synthetic test and the binding
baseline, yet no email/password login could finish. The only proof that the
whole login finish works is a session, so this step signs in as the QA account
through the bounded #7078 login helper - the same entrance the Chat deploy
smokes use: the direct route first, then the common screen when the deployment
moved email login there, with the one-time age confirmation answered on the
way. A returned session cookie is the pass; every refusal carries a closed
public code.

The login writes one session row in production, and it belongs to the QA
account alone. Before any network call the username must therefore sit on the
closed allow list the workflow pins from the same secret that carries the
identity; an empty list fails closed.

No credential, cookie, email or response header is printed. Errors carry a
closed public code only.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from b62_live_long_context_canary import ORIGIN  # noqa: E402
from shared_login_client import SharedLoginError, login_session_cookie  # noqa: E402

QA_USERNAME_ENV = "QA_SMOKE_USERNAME"
QA_PASSWORD_ENV = "QA_SMOKE_PASSWORD"
#: The workflow pins this from the same QA username secret. Only the identities
#: on this list may dial; anything else is refused before the first request.
ALLOW_ENV = "PADIEM_AUTH_QA_LOGIN_ALLOW"


class LoginSmokeError(Exception):
    """A closed public code only - never a credential, cookie or header."""

    def __init__(self, public_code: str):
        super().__init__(public_code)
        self.public_code = public_code


def allowlisted(username: str, allow: str | None) -> bool:
    """True only when the username is on the non-empty allow list."""
    entries = [entry.strip() for entry in (allow or "").split(",") if entry.strip()]
    return bool(entries) and username in entries


def sign_in(username: str, password: str) -> str:
    """One real login through the common path, or a named refusal."""
    try:
        cookie = login_session_cookie(ORIGIN, username, password)
    except SharedLoginError as failure:
        raise LoginSmokeError(f"login:{failure.public_code}") from None
    if not cookie:
        raise LoginSmokeError("login:session_missing")
    return cookie


def run() -> int:
    username = os.environ.get(QA_USERNAME_ENV, "")
    password = os.environ.get(QA_PASSWORD_ENV, "")
    if not username or not password:
        print("AUTH_POST_UPDATE_LOGIN_FAILED=qa_credential_missing", file=sys.stderr)
        return 1
    if not allowlisted(username, os.environ.get(ALLOW_ENV, "")):
        print("AUTH_POST_UPDATE_LOGIN_FAILED=qa_account_not_allowlisted", file=sys.stderr)
        return 1
    try:
        sign_in(username, password)
    except LoginSmokeError as failure:
        print(f"AUTH_POST_UPDATE_LOGIN=FAIL code={failure.public_code}")
        print("AUTH_POST_UPDATE_LOGIN_CREDENTIALS_LOGGED=0")
        print("AUTH_POST_UPDATE_LOGIN_FAILED=1", file=sys.stderr)
        return 1
    print("AUTH_POST_UPDATE_LOGIN=PASS")
    print("AUTH_POST_UPDATE_LOGIN_CREDENTIALS_LOGGED=0")
    return 0


def main(argv: list[str] | None = None) -> int:
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
