"""#10253 — 예약 실행이 꺼져 있으면 자동화 화면·대화가 사실대로 말한다.

The automation lane can save rules, but the reviewed switch
(``PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED``) is off in Production. Before this
slice the rules list answered with rules only, so the screen showed
"규칙 설정: 켜짐 · 0 9 * * *" with no caveat (the one footnote was hidden by CSS)
and a chat turn asking for a daily run had no server truth to answer with.

Now one module owns the switch answer and both surfaces read it:

* ``GET /api/claw/automation/rules`` carries an additive
  ``scheduled_execution`` field (off/on) — saving a rule is never blocked;
* the screen shows the off notice only when the server says off, in ko and en,
  and keeps today's screen when the server says on (or says nothing);
* a chat turn that asks for recurring work carries the off note, so the model
  states that rules are saved but do not run at their own time yet.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from app import chat_routes
from app.app_factory import create_app
from app.auth import SESSION_COOKIE, create_session_token
from app.claw_automation_rules_routes import WEB_RULE_KEYS
from app.claw_automation_scheduler_state import (
    AUTOMATION_SCHEDULE_OFF_NOTE,
    AUTOMATION_SCHEDULER_ENABLED_ENV,
    automation_schedule_ask,
    automation_schedule_note,
    automation_scheduler_enabled,
    scheduled_execution_state,
)
from app.config import Settings
from app.control_plane_identity import PADIEM_CHAT_PRODUCT_ID
from app.control_plane_identity_shadow import IdentityShadowRecord
from padiem_control_plane import (
    AuthSessionSnapshot,
    AuthSessionState,
    CanonicalSubjectRef,
    SubjectType,
)
from padiem_control_plane.tenants import TenantMembership, TenantMembershipRole

LIST_PATH = "/api/claw/automation/rules"
USER = "usr_" + "7" * 32
TENANT = "tenant_" + "a" * 32
SUBJECT = "sub_" + "c" * 32
B54_PRODUCT = "b54-padiem-claw"
REVISION = "d" * 40
ORIGIN = {"Origin": "https://chat.example.test"}

STATIC = Path(__file__).resolve().parents[1] / "static"

#: The exact off notice the screen shows (static/locale-claw.js).
KO_OFF_NOTICE = "예약 실행은 아직 준비 중이에요. 규칙은 저장되지만 정해진 시각에 자동으로 돌지는 않아요."
EN_OFF_NOTICE = (
    "Scheduled execution is not ready yet. Rules are saved, "
    "but they do not run automatically at the set time."
)


# ---------------------------------------------------------------------------
# server fakes (no test-module imports; the structure ratchet counts those)
# ---------------------------------------------------------------------------


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url="https://chat.example.test",
        google_client_id="claw-automation-client.apps.googleusercontent.com",
        google_client_secret="s" * 24,
        session_secret="k" * 32,
        session_max_age_seconds=3600,
    )


class _Store:
    def __init__(self) -> None:
        self.rules: dict[str, Any] = {}

    async def list_rules(self, workspace_id: str) -> list[Any]:
        return [rule for rule in self.rules.values() if rule.workspace_id == workspace_id]

    async def save_rule(self, rule: Any) -> None:
        self.rules[rule.rule_id] = rule

    async def get_rule(self, rule_id: str, workspace_id: str) -> Any:
        return self.rules.get(rule_id)

    async def set_rule_enabled(self, workspace_id: str, rule_id: str, enabled: bool) -> Any:
        from dataclasses import replace

        rule = replace(self.rules[rule_id], enabled=enabled)
        self.rules[rule_id] = rule
        return rule


class _ServedTag:
    def __init__(self, tag: str = "git-" + REVISION) -> None:
        self.tag = tag
        self.id = "version-id-1"


class _TargetAuthority:
    """The Worker-shape env object the Create route resolves the revision from."""

    def __init__(self) -> None:
        self.CF_VERSION_METADATA = _ServedTag()


def _authority() -> Any:
    from unittest.mock import AsyncMock, MagicMock

    now = datetime.now(timezone.utc)
    subject = CanonicalSubjectRef(SubjectType.USER, SUBJECT)
    b62 = AuthSessionSnapshot(
        session_id="session_test123",
        product_id=PADIEM_CHAT_PRODUCT_ID,
        subject=CanonicalSubjectRef(SubjectType.USER, "subject_test"),
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=1),
        state=AuthSessionState.ACTIVE,
        revision=1,
        tenant_id=TENANT,
    )
    b54 = AuthSessionSnapshot(
        session_id="b54session123",
        product_id=B54_PRODUCT,
        subject=subject,
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(hours=1),
        state=AuthSessionState.ACTIVE,
        revision=1,
        tenant_id=TENANT,
    )
    authority = MagicMock()
    authority.resolve_auth_session = AsyncMock(return_value=b62)
    authority.resolve_current_auth_session = AsyncMock(return_value=b54)
    authority.resolve_active_tenant_membership = AsyncMock(
        return_value=TenantMembership(
            tenant_id=TENANT,
            canonical_subject_id=SUBJECT,
            role=TenantMembershipRole.OWNER,
        )
    )
    return authority


def _shadow() -> Any:
    from unittest.mock import AsyncMock, MagicMock

    now = datetime.now(timezone.utc)
    store = MagicMock()
    store.load_projection = AsyncMock(
        return_value=IdentityShadowRecord(
            product_user_id=USER,
            canonical_subject_id="subject_test",
            auth_session_id="session_test123",
            session_revision=1,
            session_state="active",
            session_expires_at=now + timedelta(hours=1),
            observed_at=now,
        )
    )
    return store


def _client(store: Any, *, worker_env: Any = None) -> TestClient:
    from unittest.mock import MagicMock

    app = create_app(
        settings=_settings(), history_store=MagicMock(), claw_automation_store=store
    )
    app.state.identity_shadow_store = _shadow()
    app.state.control_plane_identity_authority = _authority()
    app.state.claw_automation_execution_target_authority = (
        worker_env if worker_env is not None else _TargetAuthority()
    )
    client = TestClient(app, base_url="https://chat.example.test")
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(_settings(), USER, canonical_session_id="session_test_a"),
        domain="chat.example.test",
        path="/",
    )
    return client


def _valid_body() -> dict[str, Any]:
    return {
        "name": "아침 알림 요약",
        "task": "매일 아침 어제의 알림을 요약해서 알려줘.",
        "schedule_kind": "cron",
        "schedule_expression": "0 9 * * *",
        "schedule_timezone": "UTC",
        "target_source": "memory",
        "output_type": "alert",
    }


@pytest.fixture(autouse=True)
def _switch_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Production configuration: the switch is simply not set."""

    monkeypatch.delenv(AUTOMATION_SCHEDULER_ENABLED_ENV, raising=False)


# ---------------------------------------------------------------------------
# the one answer
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "0", "false", "no", "off", False])
def test_the_switch_is_off_unless_it_is_explicitly_on(value: Any) -> None:
    assert automation_scheduler_enabled(None if value is None else {}) is False
    source = {} if value is None else {AUTOMATION_SCHEDULER_ENABLED_ENV: value}
    assert automation_scheduler_enabled(source) is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", " yes ", True])
def test_the_switch_is_on_only_for_the_reviewed_values(value: Any) -> None:
    assert automation_scheduler_enabled({AUTOMATION_SCHEDULER_ENABLED_ENV: value}) is True


def test_the_process_environment_is_the_host_source(monkeypatch: pytest.MonkeyPatch) -> None:
    assert scheduled_execution_state() == {"enabled": False, "state": "off"}
    monkeypatch.setenv(AUTOMATION_SCHEDULER_ENABLED_ENV, "true")
    assert scheduled_execution_state() == {"enabled": True, "state": "on"}


def test_a_worker_env_object_is_read_the_same_way() -> None:
    worker_env = SimpleNamespace(**{AUTOMATION_SCHEDULER_ENABLED_ENV: "false"})
    assert automation_scheduler_enabled(worker_env) is False
    on_env = SimpleNamespace(**{AUTOMATION_SCHEDULER_ENABLED_ENV: "true"})
    assert automation_scheduler_enabled(on_env) is True


def test_worker_and_local_cron_read_the_same_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gate keeps one parser: worker.py and local_cron.py both delegate."""

    import importlib.util
    import sys

    from app import local_cron

    root = Path(__file__).resolve().parents[3]
    workers = types.ModuleType("workers")
    workers.Request = object
    workers.Response = object
    workers.WorkerEntrypoint = object
    monkeypatch.setitem(sys.modules, "workers", workers)
    spec = importlib.util.spec_from_file_location(
        "padiem_chat_worker_schedule_gate", Path(__file__).resolve().parents[1] / "worker.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    assert root.exists()

    for value, expected in (
        (None, False), ("", False), ("false", False), ("1", True), ("true", True), (True, True)
    ):
        env = SimpleNamespace() if value is None else SimpleNamespace(
            **{AUTOMATION_SCHEDULER_ENABLED_ENV: value}
        )
        assert module._automation_source_enabled(env) is expected
        assert automation_scheduler_enabled(env) is expected
    assert local_cron._enabled("true") is True
    assert local_cron._enabled(None) is False
    assert local_cron._enabled("false") is False


# ---------------------------------------------------------------------------
# the rules list response (additive field, saving never blocked)
# ---------------------------------------------------------------------------


def test_rules_list_carries_the_off_state_when_the_switch_is_not_set() -> None:
    client = _client(_Store())
    body = client.get(LIST_PATH).json()

    assert body["ok"] is True
    assert body["scheduled_execution"] == {"enabled": False, "state": "off"}
    assert body["rules"] == []
    assert body["truncated"] is False


def test_rules_list_carries_the_on_state_when_the_switch_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(AUTOMATION_SCHEDULER_ENABLED_ENV, "true")
    client = _client(_Store())
    assert client.get(LIST_PATH).json()["scheduled_execution"] == {
        "enabled": True, "state": "on",
    }


def test_the_worker_binding_answers_for_the_worker_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Worker process carries its own env object; it decides, not os.environ."""

    monkeypatch.setenv(AUTOMATION_SCHEDULER_ENABLED_ENV, "true")
    worker_env = SimpleNamespace(**{AUTOMATION_SCHEDULER_ENABLED_ENV: "false"})
    store = _Store()
    client = _client(store, worker_env=worker_env)
    client.post(LIST_PATH, json=_valid_body(), headers=ORIGIN)
    body = client.get(LIST_PATH).json()
    assert body["scheduled_execution"] == {"enabled": False, "state": "off"}


def test_the_rule_rows_and_the_existing_list_fields_are_unchanged() -> None:
    store = _Store()
    client = _client(store)
    created = client.post(LIST_PATH, json=_valid_body(), headers=ORIGIN)
    assert created.status_code == 201
    body = client.get(LIST_PATH).json()

    assert set(body) == {"ok", "rules", "truncated", "scheduled_execution"}
    assert len(body["rules"]) == 1
    assert set(body["rules"][0]) == set(WEB_RULE_KEYS)


def test_saving_a_new_rule_is_not_blocked_while_scheduled_execution_is_off() -> None:
    store = _Store()
    client = _client(store)

    created = client.post(LIST_PATH, json=_valid_body(), headers=ORIGIN)

    assert created.status_code == 201
    assert created.json()["ok"] is True
    rule_id = created.json()["rule"]["rule_id"]
    toggled = client.patch(
        f"{LIST_PATH}/{rule_id}/enabled", json={"enabled": True}, headers=ORIGIN
    )
    assert toggled.status_code == 200
    assert client.get(LIST_PATH).json()["scheduled_execution"]["enabled"] is False


# ---------------------------------------------------------------------------
# the chat truth
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "매일 아침 9시에 어제 메일 요약해 줘",
    "매주 월요일마다 주간 보고 정리해 주세요",
    "every morning at 9 summarize my inbox",
])
def test_a_recurring_ask_is_recognised(text: str) -> None:
    assert automation_schedule_ask(text) is True


@pytest.mark.parametrize("text", [
    "오늘 날씨 어때?",
    "매일 쓰는 가방 추천해 줘",     # recurring word, no request
    "이 문서 요약해 줘",             # request, not recurring
    "",
    None,
])
def test_an_unrelated_turn_never_gets_the_note(text: Any) -> None:
    assert automation_schedule_ask(text) is False
    assert automation_schedule_note(text) == ""


def test_a_recurring_ask_gets_the_off_note_only_while_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ask = "매일 아침 9시에 어제 메일 요약해 줘"
    assert automation_schedule_note(ask) == AUTOMATION_SCHEDULE_OFF_NOTE
    monkeypatch.setenv(AUTOMATION_SCHEDULER_ENABLED_ENV, "true")
    assert automation_schedule_note(ask) == ""


def test_the_turn_note_reads_the_worker_env_only_when_there_is_one() -> None:
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    assert chat_routes.automation_turn_note(request, "매일 아침 9시에 요약해 줘") == (
        AUTOMATION_SCHEDULE_OFF_NOTE
    )
    request.app.state.claw_automation_execution_target_authority = SimpleNamespace(
        **{AUTOMATION_SCHEDULER_ENABLED_ENV: "true"}
    )
    assert chat_routes.automation_turn_note(request, "매일 아침 9시에 요약해 줘") == ""


class _ScriptedClient:
    def __init__(self) -> None:
        self.contexts: list[Any] = []

    async def stream_text_auto(
        self, messages: Any, *, skill: Any = None, additional_system_context: Any = None,
        **kwargs: Any,
    ) -> Any:
        self.contexts.append(additional_system_context)
        yield {"delta": "ok"}


def _stream_context(user_text: str) -> str:
    import httpx

    client = _ScriptedClient()
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = client
    app.state.usage_gate_enforced = False

    async def run() -> int:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as http:
            response = await http.post(
                "/api/chat/stream", json={"messages": [{"role": "user", "content": user_text}]}
            )
            return response.status_code

    assert asyncio.run(run()) == 200
    assert client.contexts, "the model client was never called"
    return client.contexts[0] or ""


def test_a_scheduling_chat_turn_carries_the_off_note() -> None:
    context = _stream_context("매일 아침 9시에 어제 메일 요약해 줘")
    assert AUTOMATION_SCHEDULE_OFF_NOTE in context
    assert "예약 실행" in AUTOMATION_SCHEDULE_OFF_NOTE


def test_an_ordinary_chat_turn_carries_no_automation_note() -> None:
    context = _stream_context("오늘 날씨 어때?")
    assert AUTOMATION_SCHEDULE_OFF_NOTE not in context


def test_the_switch_on_turn_carries_no_automation_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(AUTOMATION_SCHEDULER_ENABLED_ENV, "true")
    context = _stream_context("매일 아침 9시에 어제 메일 요약해 줘")
    assert AUTOMATION_SCHEDULE_OFF_NOTE not in context


# ---------------------------------------------------------------------------
# the screen in a headless browser (off/on x 390/1440)
# ---------------------------------------------------------------------------

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

AUTH_ENDPOINT = "/api/auth/status"
RULE_PAYLOAD = {
    "rule_id": "rule_0123456789abcdef0123456789abcdef",
    "name": "매일 아침 알림 요약",
    "enabled": True,
    "authority_status": "canonical",
    "background_eligible": True,
    "schedule_kind": "cron",
    "schedule_expression": "0 9 * * *",
    "schedule_timezone": "Asia/Seoul",
    "target_source": "memory",
    "output_type": "report",
    "notification_channels": ["web_alert_inbox"],
}


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args: Any) -> None:
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def _static_server():
    with _Server(("127.0.0.1", 0), _Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{web.server_address[1]}/index.html"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


def _open_automation(browser, server, *, width: int, height: int,
                     scheduled_execution: Any = ..., lang: str = "ko",
                     post_rule: bool = False):
    page = browser.new_page(viewport={"width": width, "height": height})
    state = {"rules": [RULE_PAYLOAD], "posts": [], "patches": []}

    def rules_response():
        body: dict[str, Any] = {"ok": True, "rules": state["rules"], "truncated": False}
        if scheduled_execution is not ...:
            body["scheduled_execution"] = scheduled_execution
        return body

    page.route(
        "**" + AUTH_ENDPOINT,
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({
                "ok": True, "ready": True, "authenticated": True,
                "user": {"name": "테스트"}, "history_ready": True,
                "project_files_ready": True,
            }),
        ),
    )

    def handle_rules(route):
        if route.request.method == "POST":
            state["posts"].append(route.request.post_data)
            state["rules"] = [RULE_PAYLOAD]
            route.fulfill(status=201, content_type="application/json",
                          body=json.dumps({"ok": True, "rule": RULE_PAYLOAD}))
            return
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(rules_response(), ensure_ascii=False))

    page.route("**" + LIST_PATH, handle_rules)
    page.route(
        "**" + LIST_PATH + "/*/enabled",
        lambda route: (state["patches"].append(route.request.post_data),
                       route.fulfill(status=200, content_type="application/json",
                                     body=json.dumps({"ok": True, "rule": RULE_PAYLOAD})))[1],
    )
    page.goto(server + ("?lang=en" if lang == "en" else ""), wait_until="domcontentloaded")
    page.wait_for_timeout(1000)
    page.evaluate("() => document.getElementById('automationNavButton').click()")
    page.wait_for_timeout(1000)
    return page, state


def _notice(page) -> dict[str, Any]:
    return page.evaluate("""() => {
      const n = document.getElementById('clawAutomationScheduleNotice');
      if (!n) return {present: false};
      const cs = getComputedStyle(n);
      const rect = n.getBoundingClientRect();
      const panel = document.getElementById('clawAutomation').getBoundingClientRect();
      return {
        present: true, hidden: n.hidden, display: cs.display,
        visible: !n.hidden && cs.display !== 'none' && cs.visibility !== 'hidden',
        text: n.textContent,
        width: Math.round(rect.width), height: Math.round(rect.height),
        insidePanel: rect.left >= panel.left - 1 && rect.right <= panel.right + 1,
        overflowX: document.documentElement.scrollWidth - window.innerWidth,
      };
    }""")


BROWSER_VIEWPORTS = ((390, 844), (1440, 900))


@requires_browser
@pytest.mark.parametrize("width,height", BROWSER_VIEWPORTS)
def test_off_shows_the_notice_on_the_screen(browser, _static_server, width, height) -> None:
    page, _state = _open_automation(
        browser, _static_server, width=width, height=height,
        scheduled_execution={"enabled": False, "state": "off"},
    )
    notice = _notice(page)
    assert notice["present"] is True
    assert notice["visible"] is True
    assert notice["text"] == KO_OFF_NOTICE
    assert notice["overflowX"] <= 0
    # Rendered, readable and inside the panel at both widths (never clipped).
    assert notice["height"] > 0 and notice["width"] > 0
    assert notice["insidePanel"] is True
    # The rule row and its controls are still there (saving is not blocked).
    assert page.query_selector(".claw-automation-rule-toggle") is not None
    assert "매일 아침 알림 요약" in page.inner_text("#clawAutomation")
    page.close()


@requires_browser
@pytest.mark.parametrize("width,height", BROWSER_VIEWPORTS)
def test_on_keeps_todays_screen_without_the_notice(
    browser, _static_server, width, height
) -> None:
    page, _state = _open_automation(
        browser, _static_server, width=width, height=height,
        scheduled_execution={"enabled": True, "state": "on"},
    )
    notice = _notice(page)
    assert notice["visible"] is False
    assert notice["text"] == ""
    assert notice["overflowX"] <= 0
    assert "규칙 설정: 켜짐" in page.inner_text("#clawAutomation")
    page.close()


@requires_browser
def test_an_older_server_response_keeps_todays_screen(
    browser, _static_server
) -> None:
    """A list answer without the new field must not change the screen."""

    page, _state = _open_automation(
        browser, _static_server, width=1440, height=900, scheduled_execution=...
    )
    notice = _notice(page)
    assert notice["visible"] is False
    assert notice["text"] == ""
    page.close()


@requires_browser
def test_toggling_a_rule_while_off_keeps_the_notice(
    browser, _static_server
) -> None:
    page, state = _open_automation(
        browser, _static_server, width=390, height=844,
        scheduled_execution={"enabled": False, "state": "off"},
    )
    page.query_selector(".claw-automation-rule-toggle").click()
    page.wait_for_timeout(700)
    assert len(state["patches"]) == 1
    assert _notice(page)["visible"] is True
    status = page.evaluate(
        "() => document.getElementById('clawAutomationToggleStatus').textContent"
    )
    assert "자동으로 작업하기 기능이 이미 켜졌다는 뜻이 아닙니다" in status
    page.close()


@requires_browser
def test_creating_a_rule_while_off_is_not_blocked(browser, _static_server) -> None:
    page, state = _open_automation(
        browser, _static_server, width=1440, height=900,
        scheduled_execution={"enabled": False, "state": "off"},
    )
    page.evaluate("() => document.getElementById('clawAutomationCreateOpen').click()")
    page.fill("#clawAutomationCreateName", "매일 아침 알림 요약")
    page.fill("#clawAutomationCreateTask", "어제 온 메일을 요약해 줘")
    page.evaluate("() => document.getElementById('clawAutomationCreateForm')"
                  ".dispatchEvent(new Event('submit', {cancelable: true}))")
    page.wait_for_timeout(900)
    assert len(state["posts"]) == 1
    assert _notice(page)["visible"] is True
    assert page.query_selector(".claw-automation-rule-toggle") is not None
    page.close()


@requires_browser
def test_the_notice_is_localised_in_english(browser, _static_server) -> None:
    page, _state = _open_automation(
        browser, _static_server, width=1440, height=900, lang="en",
        scheduled_execution={"enabled": False, "state": "off"},
    )
    notice = _notice(page)
    assert notice["visible"] is True
    assert notice["text"] == EN_OFF_NOTICE
    page.close()
