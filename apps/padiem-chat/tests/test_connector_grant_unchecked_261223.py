"""#261223 — a check that did not answer is never stored or called not connected.

The status projection tolerates one unanswered check: only that scope's rows
stay ``unverified``. The connector-intent turn and the guidance it feeds must
draw the same line:

* the tools of the services that were confirmed connected are offered;
* a service whose check did not answer is never told "connect it" and never
  stored as ``not_connected`` or as a granted-without-it decision;
* when nothing is connected and something was not checked, the decision is
  ``unverified``, not ``not_connected``;
* the next turn asks again and answers from the truth it gets then.

The wait bound of one check is the existing connector-intent turn budget
(``CONNECTOR_TOOL_GRANT_INTENT_BUDGET_SECONDS``, 3.0 s), so a check that needs
more than the older 1.5 s lookup budget still counts as checked. The turn's own
outer budget still times out first where it always did, and it stores nothing.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.connector_workspace_truth import CloudflareGoogleOAuthWorkspaceTruth
from app.control_plane_identity_shadow import IdentityShadowRecord
from app.control_plane_identity_worker import CloudflareControlPlaneIdentityAuthority
from app.main import create_app

STATUS_PATH = "/api/connectors/status"
TURN_PATH = "/__turn_probe_261223"
GUIDANCE_PATH = "/__guidance_probe_261223"
BASE_URL = "https://chat.example.test"

GMAIL_ID = "connector:google:gmail@1"
DRIVE_ID = "connector:google:drive@1"
CALENDAR_ID = "connector:google:calendar@1"

CALENDAR_TEXT = "구글 캘린더 일정 알려줘"
DRIVE_TEXT = "구글 드라이브 파일 찾아줘"

#: Longer than the retired 1.5 s lookup budget, shorter than the 3.0 s turn
#: budget the checks now share.
OVER_OLD_BUDGET_SECONDS = 1.6


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url=BASE_URL,
        google_client_id="connector-grant-unchecked.apps.googleusercontent.com",
        google_client_secret=("g" * 40),
        session_secret=("s" * 48),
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


class _Waiter:
    """Sleep that records when a cancellation reached the double."""

    def __init__(self) -> None:
        self.cancelled: list[str] = []

    async def wait(self, seconds: float, name: str) -> None:
        if not seconds:
            return
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            self.cancelled.append(name)
            raise


class _IdentityBinding:
    def __init__(self, member: dict) -> None:
        self.member = member
        self.calls: dict[str, int] = {}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    async def resolve_auth_session(self, payload: dict | None = None, *, session_id=None):
        self._count("resolve_auth_session")
        now = datetime.now(timezone.utc)
        resolved = (payload or {}).get("session_id") or session_id or self.member["session_id"]
        return {
            "ok": True,
            "session": {
                "session_id": resolved,
                "product_id": "b62",
                "subject": {"subject_type": "user", "subject_id": self.member["subject_id"]},
                "issued_at": (now - timedelta(minutes=5)).isoformat(),
                "expires_at": (now + timedelta(hours=1)).isoformat(),
                "state": "active",
                "revision": 3,
            },
        }

    async def resolve_connector_workspace(self, payload: dict):
        self._count("resolve_connector_workspace")
        return {
            "ok": True,
            "workspace": {"present": True, "workspace_ref": self.member["workspace_ref"]},
        }


class _OAuthBinding:
    """Google OAuth double with independent delays for the two scopes."""

    def __init__(
        self,
        member: dict,
        *,
        rows: list[dict] | None = None,
        calendar_state: str = "connected",
        rows_delay: float = 0.0,
        calendar_delay: float = 0.0,
    ) -> None:
        self.member = member
        self.rows = rows if rows is not None else [_row("google-drive", "connected")]
        self.calendar_state = calendar_state
        self.rows_delay = rows_delay
        self.calendar_delay = calendar_delay
        self.waiter = _Waiter()
        self.calls: dict[str, int] = {}

    def _count(self, name: str) -> None:
        self.calls[name] = self.calls.get(name, 0) + 1

    async def workspace_connector_state(self, payload: dict):
        self._count("workspace_connector_state")
        await self.waiter.wait(self.rows_delay, "rows")
        return {"ok": True, "connectors": self.rows}

    async def workspace_calendar_connector_state(self, payload: dict):
        self._count("workspace_calendar_connector_state")
        await self.waiter.wait(self.calendar_delay, "calendar")
        return {"ok": True, "connectors": [_row("google-calendar", self.calendar_state)]}


class _ShadowStore:
    def __init__(self, member: dict) -> None:
        self.member = member

    async def load_projection(self, product_user_id: str) -> IdentityShadowRecord:
        now = datetime.now(timezone.utc)
        return IdentityShadowRecord(
            product_user_id=product_user_id,
            canonical_subject_id=self.member["subject_id"],
            auth_session_id=self.member["session_id"],
            session_revision=3,
            session_state="active",
            session_expires_at=now + timedelta(hours=1),
            observed_at=now,
        )


class _HistoryStore:
    async def get_user(self, user_id: str):
        return type("Profile", (), {
            "user_id": user_id, "public_dict": lambda self: {"user_id": user_id},
        })()


class _EngineClient:
    def __init__(self, *, delay: float = 0.0, state: str = "active") -> None:
        self.delay = delay
        self.state = state
        self.waiter = _Waiter()

    async def read_state(self, *, session_id: str) -> str:
        await self.waiter.wait(self.delay, "grant")
        return self.state


def _member(suffix: str = "one") -> dict:
    return {
        "user_id": f"usr_unchecked_{suffix}",
        "subject_id": f"subject_unchecked_{suffix}",
        "session_id": f"authsession:unchecked:{suffix}",
        "workspace_ref": f"workspace_unchecked_{suffix}",
    }


async def _turn_probe(request):
    from app.auth_routes import current_user_id
    from app.chat_connector_tools import _GRANT_CACHE, connector_tools_for_turn

    uid = current_user_id(request)
    tools = await connector_tools_for_turn(request, uid=uid, intent_turn=True)
    cached = _GRANT_CACHE.get(uid) if isinstance(uid, str) else None
    decision = cached[1] if cached is not None else None
    return JSONResponse({
        "tools": [tool.name for tool in tools],
        "stored": cached is not None,
        "reason": getattr(decision, "reason", None),
        "drive": getattr(decision, "drive", None),
        "calendar": getattr(decision, "calendar", None),
    })


async def _guidance_probe(request):
    from app.auth_routes import current_user_id
    from app.chat_connector_tools import connector_connect_guidance

    uid = current_user_id(request)
    text = await connector_connect_guidance(request, uid=uid, user_text=request.query_params["text"])
    return JSONResponse({"guidance": text})


async def _bounded_probe(request):
    from app.auth_routes import current_user_id
    from app.chat_connector_tools import _GRANT_CACHE, _bounded_grant_decision

    uid = current_user_id(request)
    decision, _elapsed, timed_out = await _bounded_grant_decision(
        request, uid=uid, budget=float(request.query_params["budget"]),
    )
    return JSONResponse({
        "reason": decision.reason,
        "timed_out": timed_out,
        "stored": uid in _GRANT_CACHE,
    })


def _app(member: dict, *, oauth: _OAuthBinding, engine: _EngineClient):
    settings = _settings()
    app = create_app(settings, history_store=_HistoryStore())
    app.state.control_plane_identity_authority = CloudflareControlPlaneIdentityAuthority(
        _IdentityBinding(member)
    )
    app.state.identity_shadow_store = _ShadowStore(member)
    app.state.google_oauth_workspace_truth = CloudflareGoogleOAuthWorkspaceTruth(oauth)
    app.state.calendar_read_state_engine_client = engine
    for path, endpoint in (
        (TURN_PATH, _turn_probe),
        (GUIDANCE_PATH, _guidance_probe),
        ("/__bounded_probe_261223", _bounded_probe),
    ):
        app.router.routes.insert(0, Route(path, endpoint, methods=["GET"]))
    return settings, app


def _client(settings: Settings, app, member: dict) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL)
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(settings, member["user_id"], canonical_session_id=member["session_id"]),
    )
    return client


@pytest.fixture(autouse=True)
def _clean_grant_cache():
    from app.chat_connector_tools import _GRANT_CACHE

    _GRANT_CACHE.clear()
    yield
    _GRANT_CACHE.clear()


@pytest.fixture
def small_check_budget(monkeypatch):
    """Make a "late" check fast to test: the same constant, a smaller wait.

    The value itself is pinned by
    ``test_the_checks_wait_the_existing_turn_budget``; the four late-check
    cases only need a check that outlasts the wait it is given.
    """
    from app import chat_connector_tools as tools_module

    monkeypatch.setattr(tools_module, "CONNECTOR_TOOL_GRANT_INTENT_BUDGET_SECONDS", 0.2)
    return 0.2


def _rows(document: dict) -> dict[str, dict]:
    return {row["connector_id"]: row for row in document["connectors"]}


# ---------------------------------------------------------------------------
# 1. Google default read late, Calendar answered
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_google_read_late_with_calendar_connected_offers_calendar_and_stores_nothing(small_check_budget):
    member = _member("a")
    oauth = _OAuthBinding(member, rows_delay=0.4, calendar_state="connected")
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        turn = (await client.get(TURN_PATH)).json()
        drive_guidance = (await client.get(GUIDANCE_PATH, params={"text": DRIVE_TEXT})).json()

    assert "calendar_read" in turn["tools"]
    assert "drive_read" not in turn["tools"]
    assert turn["stored"] is False, "a partly unchecked decision must not be stored"
    assert drive_guidance["guidance"] is None, "Drive was not checked: no connect guidance"


@pytest.mark.asyncio
async def test_google_read_late_with_calendar_not_connected_is_unverified_not_not_connected(small_check_budget):
    member = _member("b")
    oauth = _OAuthBinding(member, rows_delay=0.4, calendar_state="not_connected")
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        turn = (await client.get(TURN_PATH)).json()
        drive_guidance = (await client.get(GUIDANCE_PATH, params={"text": DRIVE_TEXT})).json()
        decision = await _decision(app, settings, member)

    assert turn["tools"] == []
    assert turn["stored"] is False
    assert decision["reason"] != "not_connected"
    assert decision["reason"] == "unverified"
    assert drive_guidance["guidance"] is None


# ---------------------------------------------------------------------------
# 2. Calendar presence read late, Google default read answered
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_calendar_read_late_with_drive_connected_offers_drive_and_stores_nothing(small_check_budget):
    member = _member("c")
    oauth = _OAuthBinding(
        member, rows=[_row("google-drive", "connected")], calendar_delay=0.4,
    )
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        turn = (await client.get(TURN_PATH)).json()
        calendar_guidance = (await client.get(GUIDANCE_PATH, params={"text": CALENDAR_TEXT})).json()

    assert "drive_read" in turn["tools"]
    assert "calendar_read" not in turn["tools"]
    assert turn["stored"] is False
    assert calendar_guidance["guidance"] is None, "Calendar was not checked: no connect guidance"


@pytest.mark.asyncio
async def test_calendar_read_late_with_drive_not_connected_is_unverified_not_not_connected(small_check_budget):
    member = _member("d")
    oauth = _OAuthBinding(
        member, rows=[_row("google-drive", "not_connected")], calendar_delay=0.4,
    )
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        turn = (await client.get(TURN_PATH)).json()
        calendar_guidance = (await client.get(GUIDANCE_PATH, params={"text": CALENDAR_TEXT})).json()
        decision = await _decision(app, settings, member)

    assert turn["tools"] == []
    assert turn["stored"] is False
    assert decision["reason"] == "unverified"
    assert calendar_guidance["guidance"] is None


async def _decision(app, settings: Settings, member: dict) -> dict:
    """The decision the turn computes, read without touching the cache."""

    from app.chat_connector_tools import _grant_decision_for_uid

    request_holder: dict = {}

    async def _capture(request):
        from app.auth_routes import current_user_id

        decision = await _grant_decision_for_uid(request, uid=current_user_id(request))
        request_holder["decision"] = {
            "reason": decision.reason,
            "drive": decision.drive,
            "calendar": decision.calendar,
            "gmail": decision.gmail,
        }
        return JSONResponse(request_holder["decision"])

    app.router.routes.insert(0, Route("/__decision_probe_261223", _capture, methods=["GET"]))
    async with _client(settings, app, member) as client:
        await client.get("/__decision_probe_261223")
    return request_holder["decision"]


# ---------------------------------------------------------------------------
# 3. The next turn asks again and answers from the truth it gets then
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_next_turn_rechecks_and_answers_correctly(small_check_budget):
    member = _member("e")
    oauth = _OAuthBinding(member, rows_delay=0.4, calendar_state="connected")
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        first = (await client.get(TURN_PATH)).json()
        assert first["stored"] is False

        # The late scope answers now, and it says Drive is not connected.
        oauth.rows_delay = 0.0
        oauth.rows = [_row("google-drive", "not_connected")]
        second = (await client.get(TURN_PATH)).json()
        drive_guidance = (await client.get(GUIDANCE_PATH, params={"text": DRIVE_TEXT})).json()

    assert "calendar_read" in second["tools"]
    assert second["stored"] is True
    assert second["reason"] == "granted"
    assert second["drive"] is False
    assert drive_guidance["guidance"] is not None
    assert "Drive" in drive_guidance["guidance"] or "드라이브" in drive_guidance["guidance"]


# ---------------------------------------------------------------------------
# 4. The status answer first must not seed a partly unchecked answer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_answer_does_not_seed_a_partly_unchecked_answer(small_check_budget):
    member = _member("f")
    oauth = _OAuthBinding(member, rows_delay=0.4, calendar_state="connected")
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        status = await client.get(STATUS_PATH)
        turn = (await client.get(TURN_PATH)).json()

    rows = _rows(status.json())
    assert rows[CALENDAR_ID]["workspace_state"] == "connected"
    assert rows[DRIVE_ID]["workspace_state"] == "unverified"
    assert turn["stored"] is False, "the status answer was partly unchecked: seed nothing"
    assert "calendar_read" in turn["tools"]

    # With the late scope answering, the same turn gets the real Drive answer.
    oauth.rows_delay = 0.0
    async with _client(settings, app, member) as client:
        again = (await client.get(TURN_PATH)).json()
    assert again["drive"] is True
    assert again["stored"] is True


# ---------------------------------------------------------------------------
# 5. A confirmed not_connected keeps its guidance and its short entry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confirmed_not_connected_still_gives_guidance_and_is_stored():
    member = _member("g")
    oauth = _OAuthBinding(
        member, rows=[_row("google-drive", "not_connected")], calendar_state="not_connected",
    )
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        turn = (await client.get(TURN_PATH)).json()
        drive_guidance = (await client.get(GUIDANCE_PATH, params={"text": DRIVE_TEXT})).json()

    assert turn["tools"] == []
    assert turn["stored"] is True
    assert turn["reason"] == "not_connected"
    assert drive_guidance["guidance"] is not None


# ---------------------------------------------------------------------------
# 6. One check may outlast the old 1.5 s lookup budget and still count
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_check_longer_than_the_old_lookup_budget_still_counts_as_checked():
    member = _member("h")
    oauth = _OAuthBinding(
        member, rows=[_row("google-drive", "connected")],
        calendar_delay=OVER_OLD_BUDGET_SECONDS, calendar_state="connected",
    )
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    async with _client(settings, app, member) as client:
        status = await client.get(STATUS_PATH)

    rows = _rows(status.json())
    assert rows[CALENDAR_ID]["workspace_state"] == "connected"
    assert rows[DRIVE_ID]["workspace_state"] == "connected"
    assert rows[CALENDAR_ID].get("calendar_read_grant_state") == "active"


# ---------------------------------------------------------------------------
# 7. The turn's own outer budget: timeout, no storage, no leftover check
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_outer_budget_times_out_first_stores_nothing_and_cancels_the_checks():
    member = _member("i")
    oauth = _OAuthBinding(member, rows_delay=1.2, calendar_state="connected")
    settings, app = _app(member, oauth=oauth, engine=_EngineClient())
    started = asyncio.get_running_loop().time()
    async with _client(settings, app, member) as client:
        answer = (await client.get("/__bounded_probe_261223", params={"budget": 0.3})).json()
    elapsed = asyncio.get_running_loop().time() - started

    assert answer["reason"] == "timeout"
    assert answer["timed_out"] is True
    assert answer["stored"] is False
    assert elapsed < 1.0, "the outer budget answered before the slow check"
    assert "rows" in oauth.waiter.cancelled, "the started check was cancelled with the turn"


@pytest.mark.asyncio
async def test_a_cancelled_status_request_cancels_the_check_it_started():
    member = _member("j")
    oauth = _OAuthBinding(member, rows_delay=0.4, calendar_state="connected")
    engine = _EngineClient(delay=2.5)
    settings, app = _app(member, oauth=oauth, engine=engine)
    async with _client(settings, app, member) as client:
        task = asyncio.ensure_future(client.get(STATUS_PATH))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)

    assert "grant" in engine.waiter.cancelled, "the grant read started with the session was left behind"


def test_the_checks_wait_the_existing_turn_budget():
    """Both paths read one existing number: the connector-intent turn budget.

    The status checks and the turn's own outer wait are the same constant, so
    the screen can never call unchecked what the turn would have waited for.
    The connector-dependents lookup keeps its own shorter bound and is not
    touched here.
    """
    import inspect

    from app import chat_connector_tools as tools_module
    from app.connector_workspace_truth import reviewed_read_budget_seconds

    budget = tools_module.CONNECTOR_TOOL_GRANT_INTENT_BUDGET_SECONDS
    assert reviewed_read_budget_seconds() == budget
    outer = inspect.signature(tools_module._bounded_grant_decision).parameters["budget"]
    assert outer.default == budget
