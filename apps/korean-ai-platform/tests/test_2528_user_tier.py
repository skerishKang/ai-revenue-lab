"""Lovetree #2528: the request grade (user_tier) on the translate window.

Providers are fake; no live network call. Every async step ends within a bound
(``asyncio.wait_for``), so a hung path fails the test instead of the run.
"""
from __future__ import annotations

import asyncio
import copy
import inspect
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from app.factory import create_app
from app.local_runtime import SqliteLedger
from app.pilot import tier_fallback
from app.pilot import translate as contract
from app.pilot import translate_routes
from app.pilot import translate_runtime as runtime
from app.pilot.router_core import RouteDecision
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV
from app.pilot.stream_types import StreamEvent
from app.pilot.translate import (
    InMemoryTranslateLedger,
    TranslateModel,
    TranslateRequestError,
    TranslateService,
    validate_translate_input,
)
from app.pilot.translate_runtime import D1TranslateStore, FormalFreeTranslateClient
from app.pilot.user_tier import (
    USER_TIERS,
    daily_limit_applies,
    normalize_user_tier,
)

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "a" * 64
SOURCE_TEXT = "안녕하세요. 봄날의 작은 공연입니다. #공연"
REQUEST = {
    "user_hash": USER_HASH,
    "content_type": "comment",
    "source_text": SOURCE_TEXT,
    "target_lang": "en",
}
GOOD = {
    "translated_text": "Hello. It is a small spring performance. #공연",
    "detected_lang": "ko",
}
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/translate"
OTHER_TIERS = ("plus", "pro", "max", "admin")
# Every way a caller can fail to name a known grade: each is free.
FREE_FORMS = [
    pytest.param({}, id="absent"),
    pytest.param({"user_tier": "free"}, id="free"),
    pytest.param({"user_tier": "member"}, id="old-member"),
    pytest.param({"user_tier": "beta"}, id="old-beta"),
    pytest.param({"user_tier": "ai_customer"}, id="old-ai-customer"),
    pytest.param({"user_tier": None}, id="null"),
    pytest.param({"user_tier": ""}, id="empty"),
    pytest.param({"user_tier": "ADMIN"}, id="wrong-case"),
    pytest.param({"user_tier": " admin"}, id="padded"),
    pytest.param({"user_tier": "vip"}, id="unknown-value"),
    pytest.param({"user_tier": 7}, id="number"),
    pytest.param({"user_tier": ["admin"]}, id="list"),
    pytest.param({"user_tier": {"friends": ["x"], "email": "x"}}, id="dict-with-private-keys"),
]
BOUND_SECONDS = 10


def req(**changes):
    value = copy.deepcopy(REQUEST)
    value.update(changes)
    return value


class FakeModel:
    def __init__(self, result=GOOD):
        self.result = result
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def complete(self, *, system, user):
        self.calls.append(user)
        return json.dumps(self.result, ensure_ascii=False)


def make_service(*, daily_limit=20, ledger=None, day="2026-12-11"):
    ledger = ledger if ledger is not None else InMemoryTranslateLedger()
    fake = FakeModel()
    service = TranslateService(
        TranslateModel(fake.complete, rank_source=fake), ledger,
        daily_limit=daily_limit, day_factory=lambda: day,
    )
    return service, fake, ledger


def bounded(coro, seconds=BOUND_SECONDS):
    return asyncio.run(asyncio.wait_for(coro, timeout=seconds))


async def _statuses(service, count, **changes):
    return [(await service.translate(req(**changes)))["status"] for _ in range(count)]


# --- the grade vocabulary -------------------------------------------------


def test_the_five_agreed_grades_and_nothing_else():
    assert USER_TIERS == ("free", "plus", "pro", "max", "admin")


@pytest.mark.parametrize("tier", USER_TIERS)
def test_a_known_grade_is_kept(tier):
    assert normalize_user_tier(tier) == tier


@pytest.mark.parametrize("changes", [p for p in FREE_FORMS if p.values[0]])
def test_an_unknown_grade_is_free(changes):
    assert normalize_user_tier(changes["user_tier"]) == "free"


def test_only_free_is_judged_against_the_daily_count():
    assert daily_limit_applies("free") is True
    assert [daily_limit_applies(tier) for tier in OTHER_TIERS] == [False, False, False, False]
    assert daily_limit_applies("vip") is True
    assert daily_limit_applies(None) is True


# --- request validation: the field is optional and never a 400 ------------


@pytest.mark.parametrize("tier", USER_TIERS)
def test_validation_keeps_each_grade_and_is_idempotent(tier):
    first = validate_translate_input(req(user_tier=tier))
    assert first["user_tier"] == tier
    assert validate_translate_input(first) == first


@pytest.mark.parametrize("changes", FREE_FORMS)
def test_a_missing_or_wrong_grade_validates_as_free(changes):
    assert validate_translate_input(req(**changes))["user_tier"] == "free"


def test_a_wrong_grade_does_not_hide_other_request_problems():
    with pytest.raises(TranslateRequestError) as caught:
        validate_translate_input(req(user_tier="vip", mystery_field="x", email="x"))
    assert ("mystery_field", "unknown_field") in caught.value.details
    assert ("email", "private_field") in caught.value.details
    assert all(field != "user_tier" for field, _reason in caught.value.details)


# --- the app-wide daily count: every grade, recorded by grade ------------------
# TRANSLATE_DAILY_LIMIT is the whole app's count and protects the provider. Lovetree
# keeps the per-member limit and the unlimited groups; this window only records the grade.

ALL_FORMS = FREE_FORMS + [pytest.param({"user_tier": tier}, id=tier) for tier in OTHER_TIERS]


@pytest.mark.parametrize("changes", ALL_FORMS)
def test_every_grades_21st_request_meets_the_app_wide_count(changes):
    service, fake, ledger = make_service(daily_limit=20)
    statuses = bounded(_statuses(service, 21, **changes))
    assert statuses == ["ok"] * 20 + ["limited"]
    assert len(fake.calls) == 20
    assert sum(ledger.usage.values()) == 20
    expected = normalize_user_tier(changes.get("user_tier"))
    assert {row["tier"] for row in ledger.rows} == {expected}
    assert ledger.rows[-1]["status"] == "limited" and ledger.rows[-1]["tier"] == expected


@pytest.mark.parametrize("tier", OTHER_TIERS)
def test_the_other_grades_are_limited_by_the_app_wide_count_too(tier):
    service, fake, ledger = make_service(daily_limit=20)
    statuses = bounded(_statuses(service, 25, user_tier=tier))
    assert statuses == ["ok"] * 20 + ["limited"] * 5
    assert len(fake.calls) == 20, "a limited request never reaches the provider"
    assert sum(ledger.usage.values()) == 20
    assert {row["tier"] for row in ledger.rows} == {tier}


def test_every_grade_draws_from_one_app_wide_count():
    service, fake, ledger = make_service(daily_limit=20)

    async def scenario():
        for tier, count in (("plus", 8), ("pro", 7), ("max", 5)):
            assert await _statuses(service, count, user_tier=tier) == ["ok"] * count
        out = {}
        for tier in USER_TIERS:
            out[tier] = await _statuses(service, 1, user_tier=tier)
        return out

    assert bounded(scenario()) == {tier: ["limited"] for tier in USER_TIERS}
    assert sum(ledger.usage.values()) == 20
    assert len(fake.calls) == 20


@pytest.mark.parametrize("tier", USER_TIERS)
def test_every_grade_fails_closed_when_the_usage_store_is_down(tier):
    class UsageDown(InMemoryTranslateLedger):
        async def reserve(self, **kwargs):
            raise RuntimeError("usage store unavailable")

    service, fake, ledger = make_service(ledger=UsageDown())
    assert bounded(_statuses(service, 1, user_tier=tier)) == ["unavailable"]
    assert fake.calls == [], "no provider spend when the count cannot be read"
    assert ledger.rows[0]["tier"] == tier


# --- the ledger keeps the grade and still no content ----------------------


def _local_d1(path: Path):
    binding = SqliteLedger(path)
    binding.apply_migrations()
    return binding, D1TranslateStore(binding)


def test_d1_rows_carry_the_grade_and_every_grade_uses_the_shared_count(tmp_path):
    path = tmp_path / "tier.sqlite3"
    binding, store = _local_d1(path)
    service, _fake, _ = make_service(daily_limit=8, ledger=store)

    async def scenario():
        out = {}
        for tier in ("free", *OTHER_TIERS):
            out[tier] = await _statuses(
                service, 3, user_tier=tier,
                source_text=SOURCE_TEXT + " source-marker-2528",
            )
        return out

    result = bounded(scenario())
    # 15 requests against an app-wide count of 8: the first 8 pass whatever the grade.
    assert result == {
        "free": ["ok", "ok", "ok"],
        "plus": ["ok", "ok", "ok"],
        "pro": ["ok", "ok", "limited"],
        "max": ["limited", "limited", "limited"],
        "admin": ["limited", "limited", "limited"],
    }
    connection = binding.connect()
    rows = connection.execute(
        "SELECT tier, status, COUNT(*) FROM translate_calls GROUP BY tier, status ORDER BY tier, status"
    ).fetchall()
    assert {(row[0], row[1]): row[2] for row in rows} == {
        ("free", "ok"): 3, ("plus", "ok"): 3,
        ("pro", "ok"): 2, ("pro", "limited"): 1, ("max", "limited"): 3, ("admin", "limited"): 3,
    }
    assert [tuple(row) for row in connection.execute("SELECT app_id, calls FROM translate_usage")] == [
        ("lovetree", 8),
    ]
    raw = path.read_bytes()
    for marker in (b"source-marker-2528", USER_HASH.encode()):
        assert marker not in raw
    binding.close()


def test_the_shared_count_is_not_a_second_authority_for_the_grade(tmp_path):
    """The table holds the label only: no hash, no text, no per-user key."""
    binding, store = _local_d1(tmp_path / "cols.sqlite3")
    columns = [row[1] for row in binding.connect().execute("PRAGMA table_info(translate_calls)")]
    assert columns[-1] == "tier"
    assert not {"user_hash", "source_text", "translated_text"} & set(columns)
    binding.close()


# --- the HTTP window ------------------------------------------------------


def _app(monkeypatch, *, daily_limit=20):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    service, fake, ledger = make_service(daily_limit=daily_limit)
    app.state.translate_service = service
    return app, fake, ledger


async def _post(app, body, *, headers=AUTH, content=None):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        if content is not None:
            return await client.post(PATH, content=content, headers=headers)
        return await client.post(PATH, json=body, headers=headers)


async def _post_many(app, count, **changes):
    out = []
    for _ in range(count):
        response = await _post(app, req(**changes))
        out.append((response.status_code, response.json()["status"]))
    return out


@pytest.mark.parametrize("changes", FREE_FORMS)
def test_route_a_missing_or_wrong_grade_is_free_and_never_a_400(monkeypatch, changes):
    app, fake, _ledger = _app(monkeypatch)
    out = bounded(_post_many(app, 21, **changes))
    assert out == [(200, "ok")] * 20 + [(200, "limited")]
    assert len(fake.calls) == 20


@pytest.mark.parametrize("tier", OTHER_TIERS)
def test_route_the_other_grades_meet_the_app_wide_count_at_the_21st_request(monkeypatch, tier):
    app, fake, _ledger = _app(monkeypatch)
    out = bounded(_post_many(app, 21, user_tier=tier))
    assert out == [(200, "ok")] * 20 + [(200, "limited")]
    assert len(fake.calls) == 20


def test_the_grade_never_reaches_the_model_prompt_or_the_answer(monkeypatch):
    app, fake, _ledger = _app(monkeypatch)
    response = bounded(_post(app, req(user_tier="admin")))
    # #9742 added the resolved target language to the answer; the grade still never appears.
    assert set(response.json()) == {
        "status", "translated_text", "detected_lang", "target_lang", "target_lang_name",
    }
    assert "admin" not in fake.calls[0]
    assert "user_tier" not in fake.calls[0]


# --- the system protections do not read the grade -------------------------


@pytest.mark.parametrize("tier", USER_TIERS)
def test_route_still_requires_the_app_key_for_every_grade(monkeypatch, tier):
    app, fake, _ledger = _app(monkeypatch)
    response = bounded(_post(app, req(user_tier=tier), headers={"x-padiem-app-id": "lovetree"}))
    assert response.status_code == 401
    response = bounded(_post(
        app, req(user_tier=tier),
        headers={"x-padiem-app-id": "lovetree", "x-padiem-app-key": "wrong"},
    ))
    assert response.status_code == 401
    assert fake.calls == []


@pytest.mark.parametrize("tier", USER_TIERS)
def test_route_still_bounds_source_text_and_body_size_for_every_grade(monkeypatch, tier):
    app, fake, _ledger = _app(monkeypatch)
    too_long = bounded(_post(app, req(user_tier=tier, source_text="x" * 4001)))
    assert too_long.status_code == 400
    assert {"field": "source_text", "reason": "too_long"} in too_long.json()["error"]["details"]
    too_large = bounded(_post(
        app, None, content=b"x" * 70000,
        headers={**AUTH, "content-type": "application/json"},
    ))
    assert too_large.status_code == 400
    assert too_large.json()["error"]["details"] == [{"field": "body", "reason": "too_large"}]
    assert fake.calls == []


def _decision(primary_id, fallback_ids):
    return RouteDecision(
        route_mode="manual",
        selected_provider="fake-provider",
        selected_model=primary_id,
        selected_upstream_model=f"up-{primary_id}",
        selected_route_id=f"platform:{primary_id}",
        reason_codes=["manual_selection"],
        fallback_allowed=bool(fallback_ids),
        eligible_fallback=[
            {
                "model_id": fallback,
                "upstream_model": f"up-{fallback}",
                "provider": "fake-provider",
                "platform_provider_id": "fake-provider",
                "route_id": f"platform:{fallback}",
                "reason": "owner_selected_tier_fallback",
            }
            for fallback in fallback_ids
        ],
        excluded_candidates=[],
        credential_available=True,
        credential_status="key_available",
        evidence_status="resolved_not_called",
        request_id="b14req_fake",
        provider_mode="live",
        credential_source="platform_secret",
        platform_provider_id="fake-provider",
    )


@pytest.mark.parametrize("tier", USER_TIERS)
def test_the_whole_call_time_budget_binds_every_grade(monkeypatch, tier):
    import app.pilot.router_core as router_core

    monkeypatch.setattr(
        router_core, "resolve_manual_route",
        lambda model_id, product_tier="free": _decision("free-primary-placeholder", ["free-fallback-placeholder"]),
    )
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")

    async def late_stream():
        await asyncio.sleep(0.2)
        yield StreamEvent(delta_content=json.dumps(GOOD, ensure_ascii=False))
        yield StreamEvent(done=True)

    client_model = FormalFreeTranslateClient(
        caller=lambda **kwargs: late_stream(),
        first_byte_seconds=0.01, attempt_seconds=0.03, budget_seconds=0.045,
    )
    ledger = InMemoryTranslateLedger()
    service = TranslateService(
        TranslateModel(client_model.complete, rank_source=client_model), ledger,
    )
    answer = bounded(service.translate(req(user_tier=tier)))
    assert answer["status"] == "unavailable"
    assert ledger.rows[0]["tier"] == tier and ledger.rows[0]["status"] == "unavailable"


def test_no_protection_code_reads_the_grade():
    for owner in (
        runtime.FormalFreeTranslateClient,
        runtime.translate_max_output_tokens,
        translate_routes._read_json,
    ):
        assert "user_tier" not in inspect.getsource(owner)
    # The app-wide count protects the provider: the reserve step never branches on the grade.
    assert "daily_limit_applies" not in inspect.getsource(contract.TranslateService.translate)
    assert contract.TRANSLATE_BUDGET_SECONDS == 20
    assert contract.TRANSLATE_SOURCE_MAX_CHARS == 4000
    assert translate_routes.TRANSLATE_REQUEST_BODY_MAX_BYTES == 65536


# --- migration 0014 (after 0013 from #9750) -------------------------------


def test_0014_backfills_free_and_keeps_the_grade_a_closed_category(tmp_path):
    source = Path(__file__).resolve().parents[1] / "migrations"
    before = tmp_path / "before_0014"
    before.mkdir()
    for path in sorted(source.glob("*.sql")):
        if path.name[:4] < "0014":
            (before / path.name).write_bytes(path.read_bytes())
    db = tmp_path / "upgrade.sqlite3"
    old = SqliteLedger(db, migrations_dir=before)
    old.apply_migrations()
    old.connect().execute(
        "INSERT INTO translate_calls (app_id,content_type,target_lang,status,elapsed_ms,"
        "source_chars,translated_chars) VALUES ('lovetree','title','en','ok',1,1,1)"
    )
    old.close()

    current = SqliteLedger(db)
    # 0014 plus the later Lovetree 0015 ask-lane widening, the 0016
    # find/tree_review widening, and the 0017 generic-task tables.
    assert current.apply_migrations() == 4
    assert [name[:4] for name in current.recorded_migrations()][-4:] == ["0014", "0015", "0016", "0017"]
    connection = current.connect()
    assert connection.execute("SELECT tier FROM translate_calls").fetchone()[0] == "free"
    columns = [row[1] for row in connection.execute("PRAGMA table_info(translate_calls)")]
    assert columns[-1] == "tier"
    # The assistant ledger is outside this change.
    assistant = {row[1] for row in connection.execute("PRAGMA table_info(lovetree_assistant_calls)")}
    assert "tier" not in assistant
    for tier in USER_TIERS:
        connection.execute(
            "INSERT INTO translate_calls (app_id,content_type,target_lang,status,elapsed_ms,"
            "source_chars,translated_chars,tier) VALUES ('lovetree','title','en','ok',1,1,1,?)",
            (tier,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO translate_calls (app_id,content_type,target_lang,status,elapsed_ms,"
            "source_chars,translated_chars,tier) VALUES ('lovetree','title','en','ok',1,1,1,'vip')"
        )
    current.close()
