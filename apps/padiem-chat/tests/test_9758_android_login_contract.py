"""#9758: the Android connector app signs in over the existing Android handoff and enrolls on the
existing Android route. Its Kotlin literals are read as text and compared with the server's own
values, so a drift fails here instead of on a phone. No server behaviour is changed for the app:
its session-carrying POSTs stay under the same-origin guard and send the Chat origin.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from starlette.routing import Route

from app import app_factory_routes_auth
from app.android_auth_routes import ANDROID_HANDOFF_SECRET_HEADER
from app.auth import SESSION_COOKIE
from app.same_origin_guard import expected_browser_origin, is_exempt_path

ROOT = Path(__file__).resolve().parents[3]
KOTLIN_CONTRACT = (
    ROOT / "apps" / "padiem-android-connector" / "app" / "src" / "main" / "java"
    / "com" / "padiem" / "connector" / "contract" / "AndroidConnectorContract.kt"
)


def _kotlin_const(name: str) -> str:
    found = re.findall(rf'^\s*const val {name} = "([^"]*)"\s*$', KOTLIN_CONTRACT.read_text(encoding="utf-8"), re.M)
    assert len(found) == 1, name
    return found[0]


def _routes() -> set[tuple[str, str]]:
    routes: list = []
    app_factory_routes_auth.register_auth_voice_routes(routes)
    app_factory_routes_auth.register_auth_login_routes(routes)
    return {(route.path, method) for route in routes if isinstance(route, Route) for method in route.methods or ()}


def test_the_app_signs_in_on_the_server_android_handoff() -> None:
    routes = _routes()
    handoff = _kotlin_const("LOGIN_HANDOFF_PATH")
    assert (handoff, "POST") in routes
    assert (handoff + "/{handoff_id}", "GET") in routes
    assert (handoff + "/{handoff_id}/claim", "POST") in routes
    assert _kotlin_const("LOGIN_HANDOFF_SECRET_HEADER") == ANDROID_HANDOFF_SECRET_HEADER
    assert _kotlin_const("SESSION_COOKIE") == SESSION_COOKIE
    assert (_kotlin_const("AUTH_STATUS_PATH"), "GET") in routes
    assert (_kotlin_const("LOGOUT_PATH"), "POST") in routes


def test_the_app_session_posts_stay_under_the_same_origin_guard() -> None:
    for name in ("ENROLLMENT_CHALLENGE_PATH", "LOGOUT_PATH"):
        assert not is_exempt_path(_kotlin_const(name)), name
    chat_origin = _kotlin_const("CHAT_ORIGIN")
    assert expected_browser_origin(SimpleNamespace(public_base_url=chat_origin, local_dev=False)) == chat_origin
