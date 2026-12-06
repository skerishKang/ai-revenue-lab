"""#9499: the auth update gate's real login smoke, judged without the network.

The 2026-12-06 update passed every synthetic test while no email/password
login could finish. These checks pin the judgement of the new proof:

  * a login that returns a session cookie passes and prints no credential;
  * a refused login fails with the helper's closed public code and prints no
    credential or cookie;
  * a login that walks the one-time age confirmation screen still passes, and
    a second screen is the loop refusal - through the real common-path parser
    driven by fake pages;
  * the QA identity may only dial when it sits on the non-empty allow list,
    before any network call;
  * missing credentials fail closed.

Standard library only, so the workflow's contract job can run it as-is.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / ".github" / "scripts"

spec = importlib.util.spec_from_file_location("padiem_auth_post_update_login", SCRIPTS / "padiem_auth_post_update_login.py")
login_smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(login_smoke)

sys.path.insert(0, str(SCRIPTS))

import shared_login_client  # noqa: E402

USERNAME = "qa-smoke@example.test"
PASSWORD = "synthetic-qa-password"
COOKIE = "session-cookie-value"


@contextlib.contextmanager
def patched(module, name, value):
    original = getattr(module, name)
    setattr(module, name, value)
    try:
        yield
    finally:
        setattr(module, name, original)


@contextlib.contextmanager
def environment(**values):
    saved = {key: os.environ.get(key) for key in values}
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class LoginSmoke(unittest.TestCase):
    def setUp(self):
        self.environ = environment(**{
            login_smoke.QA_USERNAME_ENV: USERNAME,
            login_smoke.QA_PASSWORD_ENV: PASSWORD,
            login_smoke.ALLOW_ENV: USERNAME,
        })
        self.environ.__enter__()
        self.addCleanup(self.environ.__exit__, None, None, None)

    def run_step(self, login=None):
        output = io.StringIO()
        with patched(login_smoke, "login_session_cookie", login or (lambda *a: COOKIE)):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                code = login_smoke.run()
        text = output.getvalue()
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn(COOKIE, text)
        return code, text

    def test_a_login_that_returns_a_session_passes(self):
        dialed = []
        code, text = self.run_step(lambda origin, user, pw: dialed.append((origin, user)) or COOKIE)
        self.assertEqual(code, 0)
        self.assertIn("AUTH_POST_UPDATE_LOGIN=PASS", text)
        self.assertIn("AUTH_POST_UPDATE_LOGIN_CREDENTIALS_LOGGED=0", text)
        self.assertEqual(dialed, [(login_smoke.ORIGIN, USERNAME)])

    def test_a_refused_login_fails_with_the_closed_code_only(self):
        def refused(origin, user, pw):
            raise shared_login_client.SharedLoginError("shared_login_refused_http_503_unknownheader")

        code, text = self.run_step(refused)
        self.assertEqual(code, 1)
        self.assertIn("AUTH_POST_UPDATE_LOGIN=FAIL code=login:shared_login_refused_http_503_unknownheader", text)
        self.assertNotIn(USERNAME, text)

    def test_a_login_without_a_cookie_fails_closed(self):
        code, text = self.run_step(lambda origin, user, pw: None)
        self.assertEqual(code, 1)
        self.assertIn("code=login:session_missing", text)

    def test_the_qa_identity_may_only_dial_from_the_allow_list(self):
        dialed = []
        with environment(**{login_smoke.ALLOW_ENV: "other-smoke@example.test"}):
            code, text = self.run_step(lambda origin, user, pw: dialed.append(origin) or COOKIE)
        self.assertEqual(code, 1)
        self.assertIn("AUTH_POST_UPDATE_LOGIN_FAILED=qa_account_not_allowlisted", text)
        self.assertEqual(dialed, [], "a non-allowlisted identity must never dial")

    def test_an_empty_allow_list_fails_closed(self):
        dialed = []
        with environment(**{login_smoke.ALLOW_ENV: ""}):
            code, text = self.run_step(lambda origin, user, pw: dialed.append(origin) or COOKIE)
        self.assertEqual(code, 1)
        self.assertIn("qa_account_not_allowlisted", text)
        self.assertEqual(dialed, [])

    def test_missing_credentials_fail_before_any_dial(self):
        dialed = []
        with environment(**{login_smoke.QA_USERNAME_ENV: None, login_smoke.QA_PASSWORD_ENV: None}):
            code, text = self.run_step(lambda origin, user, pw: dialed.append(origin) or COOKIE)
        self.assertEqual(code, 1)
        self.assertIn("AUTH_POST_UPDATE_LOGIN_FAILED=qa_credential_missing", text)
        self.assertEqual(dialed, [])


# The age confirmation lives on the common login path. Drive the real helper
# with fake pages so the smoke is proven against the screens it will meet.
_AGE_HANDLE = "h" + "0" * 21


def _age_screen(handle=_AGE_HANDLE):
    return (
        '<html><body><h1>만 14세 이상인지 확인해 주세요</h1>'
        '<form method="post" action="/age-confirm/password">'
        '<input type="hidden" name="lt_theme" value="light">'
        f'<input type="hidden" name="handle" value="{handle}">'
        '<input id="ageConfirm" name="age_confirm" value="yes" type="checkbox">'
        '<button type="submit">확인</button></form></body></html>'
    )


def _plain_page():
    return "<html><body>계속 진행합니다</body></html>"


class _FakeResponse:
    def __init__(self, body, url):
        self._body = body.encode("utf-8")
        self._url = url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def geturl(self):
        return self._url

    def read(self, *args):
        return self._body


class AgeScreenPath(unittest.TestCase):
    def setUp(self):
        self.environ = environment(**{
            login_smoke.QA_USERNAME_ENV: USERNAME,
            login_smoke.QA_PASSWORD_ENV: PASSWORD,
            login_smoke.ALLOW_ENV: USERNAME,
        })
        self.environ.__enter__()
        self.addCleanup(self.environ.__exit__, None, None, None)
        # The direct route answers the moved-login refusal, so the common path
        # runs; the script goes through the same helper the Chat smokes use.
        self.patches = [
            patched(shared_login_client, "_direct_login",
                    lambda *args, **kwargs: (409, {"error": {"code": "email_login_moved"}}, None)),
            patched(shared_login_client, "_session_from_jar", lambda _jar: COOKIE),
            patched(login_smoke, "login_session_cookie", shared_login_client.login_session_cookie),
        ]
        for patch in self.patches:
            patch.__enter__()
        self.addCleanup(lambda: [patch.__exit__(None, None, None) for patch in reversed(self.patches)])

    def fake_transport(self, *, login_body, confirm_body=None):
        class _Opener:
            def open(self, request, timeout=None):
                data = getattr(request, "data", None)
                url = request.get_full_url()
                if data is None:
                    return _FakeResponse(
                        '<form method="post" action="/login/password?state=abc.def">',
                        "https://auth.padiem.net/login?client_id=b62",
                    )
                if url.endswith("/age-confirm/password"):
                    return _FakeResponse(
                        confirm_body if confirm_body is not None else _plain_page(),
                        "https://auth.padiem.net/age-confirm/password",
                    )
                return _FakeResponse(login_body, "https://auth.padiem.net/login/password?state=abc.def")

        return patched(shared_login_client, "build_opener", lambda *args: _Opener())

    def run_step(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = login_smoke.run()
        text = output.getvalue()
        self.assertNotIn(PASSWORD, text)
        self.assertNotIn(COOKIE, text)
        return code, text

    def test_a_login_that_walks_the_age_screen_once_still_passes(self):
        with self.fake_transport(login_body=_age_screen()):
            code, text = self.run_step()
        self.assertEqual(code, 0)
        self.assertIn("AUTH_POST_UPDATE_LOGIN=PASS", text)

    def test_a_second_age_screen_is_the_loop_refusal(self):
        with self.fake_transport(login_body=_age_screen(), confirm_body=_age_screen()):
            code, text = self.run_step()
        self.assertEqual(code, 1)
        self.assertIn("code=login:shared_login_age_confirm_loop", text)


if __name__ == "__main__":
    unittest.main()
