"""#261223 — ``GET /api/connectors/status`` waits for the longest check, not the sum.

A signed-in request pays three independent external checks behind the one
canonical session the review already trusts:

* the Control Plane Google OAuth default read (Gmail / Drive),
* the dedicated Calendar presence read (same workspace, same authority),
* the Engine's read-only Calendar READ grant state (needs only the session).

None of the three needs another's answer, so the response is due when the
longest one answers. One check that never answers may not hold the others
hostage: it stays unverified / ``unavailable`` and the rest is the real truth.

The projection answer itself is unchanged. Nothing here may turn an unchecked
row into connected or not_connected, and two signed-in members calling at the
same time never see each other's answer.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.connector_status_projection import (
    WORKSPACE_REASON_TRUTH_UNAVAILABLE,
    WORKSPACE_STATE_CONNECTED,
    WORKSPACE_STATE_NOT_CONNECTED,
    WORKSPACE_STATE_UNVERIFIED,
)
from app.connector_workspace_truth import CloudflareGoogleOAuthWorkspaceTruth
from app.control_plane_identity_shadow import IdentityShadowRecord
from app.control_plane_identity_worker import CloudflareControlPlaneIdentityAuthority
from app.main import create_app

STATUS_PATH = "/api/connectors/status"
BASE_URL = "https://chat.example.test"

GMAIL_ID = "connector:google:gmail@1"
DRIVE_ID = "connector:google:drive@1"
CALENDAR_ID = "connector:google:calendar@1"

HALF_SECOND = 0.5
#: Three checks of half a second add up to 1.5 s in sequence; side by side the
#: answer is due after the longest one (measured: 1.98 s before, 0.65 s after).
#: The bound leaves room for a slow CI box and timer granularity while staying
#: well below the sequential sum.
LONGEST_ONE_CEILING = 0.9


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url=BASE_URL,
        google_client_id="connector-status-parallel.apps.googleusercontent.com",
        google_client_secret="connector-status-parallel-secret",
        session_secret="session-secret-for-connector-status-parallel",
        session_max_age_seconds=3600,
    )


def _row(connector_id: str, state: str) -> dict:
    return {
        "connector_id": connector_id,
        "state": state,
        "usable": state == "connected",
        "expires_present": state == "connected",
        "ambiguous": state == "ambiguous",
    }


class _IdentityBinding:
    """Control Plane identity Service Binding double; one session per member."""

    def __init__(
        self,
        *,
        session_id: str,
        subject_id: str,
        workspace_ref: str,
        workspace_by_session: dict[str, str] | None = None,
        subject_by_session: dict[str, str] | None = None,
    ) -> None:
        self.session_id = session_id
        self.subject_id = subject_id
        self.workspace_ref = workspace_ref
        self.workspace_by_session = workspace_by_session or {}
        self.subject_by_session = subject_by_session or {}
        self.calls: dict[str, int] = {}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    async def resolve_auth_session(self, payload: dict | None = None, *, session_id=None):
        self._count("resolve_auth_session")
        now = datetime.now(timezone.utc)
        resolved_session_id = (payload or {}).get("session_id") or session_id or self.session_id
        return {
            "ok": True,
            "session": {
                "session_id": resolved_session_id,
                "product_id": "b62",
                "subject": {
                    "subject_type": "user",
                    "subject_id": self.subject_by_session.get(
                        resolved_session_id, self.subject_id
                    ),
                },
                "issued_at": (now - timedelta(minutes=5)).isoformat(),
                "expires_at": (now + timedelta(hours=1)).isoformat(),
                "state": "active",
                "revision": 3,
            },
        }

    async def resolve_connector_workspace(self, payload: dict):
        self._count("resolve_connector_workspace")
        workspace_ref = self.workspace_by_session.get(payload["session_id"], self.workspace_ref)
        await asyncio.sleep(0.05)
        return {"ok": True, "workspace": {"present": True, "workspace_ref": workspace_ref}}


class _OAuthBinding:
    """Google OAuth Service Binding double with one answer per workspace."""

    def __init__(
        self,
        *,
        rows_by_workspace: dict[str, list[dict]] | None = None,
        calendar_by_workspace: dict[str, dict] | None = None,
        default_delay: float = 0.0,
        calendar_delay: float = 0.0,
        calendar_hangs: bool = False,
    ) -> None:
        self.rows_by_workspace = rows_by_workspace or {}
        self.calendar_by_workspace = calendar_by_workspace or {}
        self.default_delay = default_delay
        self.calendar_delay = calendar_delay
        self.calendar_hangs = calendar_hangs
        self.calls: dict[str, int] = {}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    async def workspace_connector_state(self, payload: dict):
        self._count("workspace_connector_state")
        if self.default_delay:
            await asyncio.sleep(self.default_delay)
        return {"ok": True, "connectors": self.rows_by_workspace.get(payload["workspace_ref"], [])}

    async def workspace_calendar_connector_state(self, payload: dict):
        self._count("workspace_calendar_connector_state")
        if self.calendar_hangs:
            await asyncio.sleep(30)
        if self.calendar_delay:
            await asyncio.sleep(self.calendar_delay)
        row = self.calendar_by_workspace.get(payload["workspace_ref"], _row("google-calendar", "not_connected"))
        return {"ok": True, "connectors": [row]}


class _ShadowStore:
    """Identity shadow double; one canonical pointer per product user."""

    def __init__(self, *, subject_by_user: dict[str, str], session_by_user: dict[str, str]) -> None:
        self.subject_by_user = subject_by_user
        self.session_by_user = session_by_user
        self.calls: list[str] = []

    async def load_projection(self, product_user_id: str) -> IdentityShadowRecord | None:
        self.calls.append(product_user_id)
        now = datetime.now(timezone.utc)
        return IdentityShadowRecord(
            product_user_id=product_user_id,
            canonical_subject_id=self.subject_by_user[product_user_id],
            auth_session_id=self.session_by_user[product_user_id],
            session_revision=3,
            session_state="active",
            session_expires_at=now + timedelta(hours=1),
            observed_at=now,
        )


class _HistoryStore:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get_user(self, user_id: str):
        self.calls.append(user_id)
        return type("Profile", (), {
            "user_id": user_id, "public_dict": lambda self: {"user_id": user_id},
        })()


class _EngineClient:
    """Engine Calendar READ grant state double: delays, hangs or fails."""

    def __init__(self, *, delay: float = 0.0, hangs: bool = False, state: str = "active") -> None:
        self.delay = delay
        self.hangs = hangs
        self.state = state
        self.calls: dict[str, int] = {}

    async def read_state(self, *, session_id: str) -> str:
        self.calls["read_state"] = self.calls.get("read_state", 0) + 1
        if self.hangs:
            await asyncio.sleep(30)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.state


def _app(
    *,
    identity: _IdentityBinding,
    oauth: _OAuthBinding,
    shadow: _ShadowStore,
    history: _HistoryStore,
    engine: _EngineClient | None,
    telemetry_emitter=None,
):
    settings = _settings()
    app = create_app(settings, history_store=history, telemetry_emitter=telemetry_emitter)
    app.state.control_plane_identity_authority = CloudflareControlPlaneIdentityAuthority(identity)
    app.state.identity_shadow_store = shadow
    app.state.google_oauth_workspace_truth = CloudflareGoogleOAuthWorkspaceTruth(oauth)
    app.state.calendar_read_state_engine_client = engine
    return settings, app


def _member(suffix: str) -> dict:
    return {
        "user_id": f"usr_status_{suffix}",
        "subject_id": f"subject_status_{suffix}",
        "session_id": f"authsession:status:{suffix}",
        "workspace_ref": f"workspace_status_{suffix}",
    }


def _signed_in(settings: Settings, app, member: dict) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL)
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(settings, member["user_id"], canonical_session_id=member["session_id"]),
    )
    return client


def _rows(document: dict) -> dict[str, dict]:
    return {row["connector_id"]: row for row in document["connectors"]}


def _one_member_app(
    *,
    rows: list[dict] | None = None,
    calendar_state: str = "connected",
    default_delay: float = 0.0,
    calendar_delay: float = 0.0,
    calendar_hangs: bool = False,
    engine: _EngineClient | None = None,
    telemetry_emitter=None,
):
    member = _member("one")
    identity = _IdentityBinding(
        session_id=member["session_id"],
        subject_id=member["subject_id"],
        workspace_ref=member["workspace_ref"],
    )
    oauth = _OAuthBinding(
        rows_by_workspace={member["workspace_ref"]: rows if rows is not None else [
            _row("gmail", "connected"), _row("google-drive", "connected"),
        ]},
        calendar_by_workspace={member["workspace_ref"]: _row("google-calendar", calendar_state)},
        default_delay=default_delay,
        calendar_delay=calendar_delay,
        calendar_hangs=calendar_hangs,
    )
    shadow = _ShadowStore(
        subject_by_user={member["user_id"]: member["subject_id"]},
        session_by_user={member["user_id"]: member["session_id"]},
    )
    history = _HistoryStore()
    engine = engine if engine is not None else _EngineClient()
    settings, app = _app(
        identity=identity, oauth=oauth, shadow=shadow, history=history, engine=engine,
        telemetry_emitter=telemetry_emitter,
    )
    return member, settings, app, identity, oauth, shadow, history, engine


@pytest.mark.asyncio
async def test_three_half_second_checks_answer_after_the_longest_one_not_the_sum():
    member, settings, app, _identity, oauth, _shadow, _history, engine = _one_member_app(
        default_delay=HALF_SECOND,
        calendar_delay=HALF_SECOND,
        engine=_EngineClient(delay=HALF_SECOND),
    )
    async with _signed_in(settings, app, member) as client:
        started = asyncio.get_running_loop().time()
        response = await client.get(STATUS_PATH)
        elapsed = asyncio.get_running_loop().time() - started

    assert response.status_code == 200
    document = response.json()
    rows = _rows(document)
    assert rows[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert rows[DRIVE_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert rows[CALENDAR_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert rows[CALENDAR_ID]["calendar_read_grant_state"] == "active"
    assert oauth.calls == {
        "workspace_connector_state": 1, "workspace_calendar_connector_state": 1,
    }
    assert engine.calls == {"read_state": 1}
    assert elapsed >= HALF_SECOND, "the checks were waited for"
    assert elapsed < LONGEST_ONE_CEILING, (
        f"three independent checks of {HALF_SECOND}s took {elapsed:.2f}s: they ran in sequence"
    )


@pytest.mark.asyncio
async def test_a_check_that_never_answers_leaves_the_other_rows_correct():
    member, settings, app, _identity, _oauth, _shadow, _history, engine = _one_member_app(
        engine=_EngineClient(hangs=True),
    )
    async with _signed_in(settings, app, member) as client:
        response = await asyncio.wait_for(client.get(STATUS_PATH), timeout=10)

    assert response.status_code == 200
    rows = _rows(response.json())
    assert rows[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert rows[DRIVE_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert rows[CALENDAR_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    # The unanswered check is reported as unchecked, never as inactive.
    assert rows[CALENDAR_ID]["calendar_read_grant_state"] == "unavailable"
    assert engine.calls == {"read_state": 1}


@pytest.mark.asyncio
async def test_one_external_company_read_that_never_answers_does_not_drop_the_others():
    member, settings, app, _identity, oauth, _shadow, _history, _engine = _one_member_app(
        calendar_hangs=True,
    )
    async with _signed_in(settings, app, member) as client:
        response = await asyncio.wait_for(client.get(STATUS_PATH), timeout=10)

    assert response.status_code == 200
    document = response.json()
    rows = _rows(document)
    assert rows[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert rows[DRIVE_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert rows[CALENDAR_ID]["workspace_state"] == WORKSPACE_STATE_UNVERIFIED
    assert rows[CALENDAR_ID]["workspace_reason"] == WORKSPACE_REASON_TRUTH_UNAVAILABLE
    assert document["workspace_state_authority"] is True
    assert oauth.calls == {
        "workspace_connector_state": 1, "workspace_calendar_connector_state": 1,
    }


@pytest.mark.asyncio
async def test_the_canonical_session_is_read_through_the_operating_cache_once():
    """The host's own per-login cache answers the second read of one request.

    The session guard and the calendar-session resolution read the same
    canonical session inside one request. The host already keeps that answer
    in ``identity_call_cache.CachedIdentityAuthority`` (and drops it on logout),
    so one request pays the authority once and no request-local copy is added.
    """
    from app.identity_call_cache import CachedIdentityAuthority

    member = _member("once")
    identity = _IdentityBinding(
        session_id=member["session_id"],
        subject_id=member["subject_id"],
        workspace_ref=member["workspace_ref"],
    )
    oauth = _OAuthBinding(
        rows_by_workspace={member["workspace_ref"]: [
            _row("gmail", "connected"), _row("google-drive", "connected"),
        ]},
        calendar_by_workspace={member["workspace_ref"]: _row("google-calendar", "connected")},
    )
    shadow = _ShadowStore(
        subject_by_user={member["user_id"]: member["subject_id"]},
        session_by_user={member["user_id"]: member["session_id"]},
    )
    history = _HistoryStore()
    settings = _settings()
    app = create_app(settings, history_store=history)
    app.state.control_plane_identity_authority = CachedIdentityAuthority(
        CloudflareControlPlaneIdentityAuthority(identity)
    )
    app.state.identity_shadow_store = shadow
    app.state.google_oauth_workspace_truth = CloudflareGoogleOAuthWorkspaceTruth(oauth)
    app.state.calendar_read_state_engine_client = _EngineClient()

    async with _signed_in(settings, app, member) as client:
        response = await client.get(STATUS_PATH)
        second = await client.get(STATUS_PATH)

    assert response.status_code == 200 and second.status_code == 200
    assert identity.calls["resolve_auth_session"] == 1
    assert identity.calls["resolve_connector_workspace"] == 2
    assert shadow.calls == [member["user_id"], member["user_id"]]
    assert history.calls == [member["user_id"], member["user_id"]]


@pytest.mark.asyncio
async def test_stage_times_ride_the_existing_request_record_and_carry_no_member_material():
    events: list[dict] = []
    member, settings, app, _identity, _oauth, _shadow, _history, _engine = _one_member_app(
        default_delay=HALF_SECOND,
        calendar_delay=HALF_SECOND,
        engine=_EngineClient(delay=HALF_SECOND),
        telemetry_emitter=events.append,
    )
    async with _signed_in(settings, app, member) as client:
        response = await client.get(STATUS_PATH)

    assert response.status_code == 200
    assert len(events) == 1, "one request stays one record line"
    timings = events[0]["timings_ms"]
    for stage in ("connector_google_state", "connector_calendar_state", "connector_grant_state"):
        assert timings[stage] >= HALF_SECOND * 1000, stage
    serialized = json.dumps(events)
    for private in (
        member["user_id"], member["subject_id"], member["session_id"], member["workspace_ref"], "@",
    ):
        assert private not in serialized


@pytest.mark.asyncio
async def test_a_disconnect_is_not_followed_by_the_previous_answer():
    from app.chat_connector_tools import (
        invalidate_connector_tool_grant_cache,
        _GRANT_CACHE,
    )

    member, settings, app, _identity, oauth, _shadow, _history, _engine = _one_member_app()
    async with _signed_in(settings, app, member) as client:
        first = _rows((await client.get(STATUS_PATH)).json())
        assert first[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
        assert member["user_id"] in _GRANT_CACHE

        # The disconnect route drops the cached grant and asks the authority again.
        oauth.rows_by_workspace[member["workspace_ref"]] = [
            _row("gmail", "not_connected"), _row("google-drive", "not_connected"),
        ]
        invalidate_connector_tool_grant_cache(member["user_id"])

        second = _rows((await client.get(STATUS_PATH)).json())
    assert second[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_NOT_CONNECTED
    assert second[DRIVE_ID]["workspace_state"] == WORKSPACE_STATE_NOT_CONNECTED


@pytest.mark.asyncio
async def test_switching_account_never_shows_the_previous_accounts_answer():
    """One browser, one request per account: the second account gets its own rows."""
    from app.chat_connector_tools import _GRANT_CACHE

    first = _member("a")
    second = _member("b")
    identity = _IdentityBinding(
        session_id=first["session_id"],
        subject_id=first["subject_id"],
        workspace_ref=first["workspace_ref"],
        workspace_by_session={
            first["session_id"]: first["workspace_ref"],
            second["session_id"]: second["workspace_ref"],
        },
        subject_by_session={
            first["session_id"]: first["subject_id"],
            second["session_id"]: second["subject_id"],
        },
    )
    oauth = _OAuthBinding(
        rows_by_workspace={
            first["workspace_ref"]: [_row("gmail", "connected")],
            second["workspace_ref"]: [_row("gmail", "not_connected")],
        },
        calendar_by_workspace={
            first["workspace_ref"]: _row("google-calendar", "connected"),
            second["workspace_ref"]: _row("google-calendar", "not_connected"),
        },
    )
    shadow = _ShadowStore(
        subject_by_user={
            first["user_id"]: first["subject_id"], second["user_id"]: second["subject_id"],
        },
        session_by_user={
            first["user_id"]: first["session_id"], second["user_id"]: second["session_id"],
        },
    )
    history = _HistoryStore()
    engine = _EngineClient()
    settings, app = _app(
        identity=identity, oauth=oauth, shadow=shadow, history=history, engine=engine,
    )
    try:
        async with _signed_in(settings, app, first) as client:
            first_rows = _rows((await client.get(STATUS_PATH)).json())
        assert first_rows[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
        assert first["user_id"] in _GRANT_CACHE

        async with _signed_in(settings, app, second) as client:
            second_rows = _rows((await client.get(STATUS_PATH)).json())
        assert second_rows[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_NOT_CONNECTED
        assert second_rows[CALENDAR_ID]["workspace_state"] == WORKSPACE_STATE_NOT_CONNECTED
        # The first member's entry was not overwritten with the second's answer.
        assert second["user_id"] not in _GRANT_CACHE
    finally:
        for member in (first, second):
            _GRANT_CACHE.pop(member["user_id"], None)


@pytest.mark.asyncio
async def test_two_signed_in_members_calling_at_once_never_see_each_others_answer():
    first = _member("a")
    second = _member("b")
    identity = _IdentityBinding(
        session_id=first["session_id"],
        subject_id=first["subject_id"],
        workspace_ref=first["workspace_ref"],
        workspace_by_session={
            first["session_id"]: first["workspace_ref"],
            second["session_id"]: second["workspace_ref"],
        },
        subject_by_session={
            first["session_id"]: first["subject_id"],
            second["session_id"]: second["subject_id"],
        },
    )

    oauth = _OAuthBinding(
        rows_by_workspace={
            first["workspace_ref"]: [_row("gmail", "connected")],
            second["workspace_ref"]: [_row("gmail", "not_connected")],
        },
        calendar_by_workspace={
            first["workspace_ref"]: _row("google-calendar", "connected"),
            second["workspace_ref"]: _row("google-calendar", "not_connected"),
        },
        default_delay=0.05,
        calendar_delay=0.05,
    )
    shadow = _ShadowStore(
        subject_by_user={first["user_id"]: first["subject_id"], second["user_id"]: second["subject_id"]},
        session_by_user={first["user_id"]: first["session_id"], second["user_id"]: second["session_id"]},
    )
    history = _HistoryStore()
    engine = _EngineClient(delay=0.05)
    settings, app = _app(
        identity=identity, oauth=oauth, shadow=shadow, history=history, engine=engine,
    )

    async with _signed_in(settings, app, first) as first_client, \
            _signed_in(settings, app, second) as second_client:
        first_response, second_response = await asyncio.gather(
            first_client.get(STATUS_PATH), second_client.get(STATUS_PATH),
        )

    first_rows = _rows(first_response.json())
    second_rows = _rows(second_response.json())
    assert first_rows[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert first_rows[CALENDAR_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
    assert second_rows[GMAIL_ID]["workspace_state"] == WORKSPACE_STATE_NOT_CONNECTED
    assert second_rows[CALENDAR_ID]["workspace_state"] == WORKSPACE_STATE_NOT_CONNECTED


@pytest.mark.asyncio
async def test_an_anonymous_request_calls_no_external_check():
    member, settings, app, identity, oauth, shadow, history, engine = _one_member_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as client:
        response = await client.get(STATUS_PATH)

    assert response.status_code == 200
    assert response.json()["workspace_state_authority"] is False
    assert identity.calls == {}
    assert oauth.calls == {}
    assert engine.calls == {}
    assert shadow.calls == []
    assert history.calls == []


@pytest.mark.asyncio
async def test_the_short_grant_store_never_stands_in_for_the_answer():
    """The stored grant is booleans; the answer carries per-row states.

    A fresh granted entry keeps the tool-offer path fast. The status answer
    still reports its own rows: an ambiguous row stays ambiguous instead of
    being flattened to the boolean the store can carry.
    """
    from app.chat_connector_tools import seed_connector_grant_cache, ConnectorToolGrant, GRANT_REASON_GRANTED, _GRANT_CACHE

    member, settings, app, _identity, oauth, _shadow, _history, _engine = _one_member_app(
        rows=[_row("gmail", "ambiguous"), _row("google-drive", "connected")],
    )
    seed_connector_grant_cache(
        member["user_id"],
        ConnectorToolGrant(reason=GRANT_REASON_GRANTED, drive=True, calendar=False, gmail=False),
    )
    async with _signed_in(settings, app, member) as client:
        rows = _rows((await client.get(STATUS_PATH)).json())
    try:
        assert rows[GMAIL_ID]["workspace_state"] == "ambiguous"
        assert rows[DRIVE_ID]["workspace_state"] == WORKSPACE_STATE_CONNECTED
        assert oauth.calls == {
            "workspace_connector_state": 1, "workspace_calendar_connector_state": 1,
        }
    finally:
        _GRANT_CACHE.pop(member["user_id"], None)
