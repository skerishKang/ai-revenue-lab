"""#9346 BYOK 1단계: 키 저장·가린 목록·검증·삭제·감사 계약.

모든 키는 가짜 값이다. 실제 공급자에 나가는 호출은 MockTransport로 막고,
응답·DB·감사 표·로그 어느 곳에도 원문 키가 없음을 전수로 확인한다.
"""
from __future__ import annotations

import base64
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from _support import byok_product_e2e as support
from app.byok_audit import (
    BYOK_AUDIT_RETENTION_DAYS,
    record_credential_event,
)
from app.byok_credentials import (
    BYOK_MASK_VISIBLE_CHARS,
    CUSTOM_PROVIDERS,
    CustomProvider,
)
from app.byok_probe_limit import (
    PROBE_LIMIT_PER_HOUR,
    PROBE_WINDOW_SECONDS,
    ProbeRateLimited,
    ProbeRateLimiter,
)

OWNER = support.OWNER
OTHER = support.OTHER
PROVIDER = "openai"
RAW_KEY = "sk-test-9346-owner-key-AAAA1111"
OTHER_KEY = "sk-test-9346-other-key-BBBB2222"

NEW_MIGRATIONS = ("161_byok_key_first4.sql", "162_byok_credential_events.sql")


@pytest.fixture
def migrations(monkeypatch):
    monkeypatch.setattr(support, "MIGRATIONS", support.MIGRATIONS + NEW_MIGRATIONS)


def models_upstream(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": [{"id": "gpt-test-a"}, {"id": "gpt-test-b"}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})


def build(recorder=None):
    app, d1, history, store, recorder = support.build_app(recorder)
    return app, d1, store, recorder


def audit_rows(d1) -> list[dict]:
    return [
        dict(row)
        for row in d1.conn.execute(
            "SELECT user_id,provider_id,action,result,created_at "
            "FROM chat_custom_credential_events ORDER BY rowid"
        )
    ]


def db_text(d1) -> str:
    parts = []
    for table in ("chat_custom_provider_credentials", "chat_custom_credential_events"):
        for row in d1.conn.execute(f"SELECT * FROM {table}"):
            parts.append(repr(tuple(row)))
    return "".join(parts)


async def save(app, uid=OWNER, key=RAW_KEY):
    response = await support.request(
        app,
        "PUT",
        "/api/chat/custom/credential",
        uid=uid,
        json_body={"provider": PROVIDER, "api_key": key},
    )
    assert response.status_code == 200, response.text
    return response


def assert_raw_key_absent(d1, key: str) -> None:
    assert key not in db_text(d1), "DB에 원문 키가 남았다"
    for row in d1.conn.execute(
        "SELECT sealed_credential FROM chat_custom_provider_credentials"
    ):
        assert key not in row[0]
        assert key.encode("utf-8").hex() not in row[0]
        # 봉투는 base64(iv + ciphertext)다. 봉인을 끈 변이가 봉투 안 평문을
        # 그대로 숨겨도 잡히도록 디코딩한 바이트까지 본다.
        decoded = base64.b64decode(row[0])
        assert key.encode("utf-8") not in decoded


@pytest.mark.asyncio
async def test_save_masks_key_and_seals_db_value(migrations, caplog):
    caplog.set_level(logging.INFO)
    app, d1, store, recorder = build()
    response = await save(app)
    credential = response.json()["credential"]
    assert credential["key_first4"] == RAW_KEY[:4]
    assert credential["key_last4"] == RAW_KEY[-4:]
    assert credential["key_masked"] == f"{RAW_KEY[:4]}…{RAW_KEY[-4:]}"
    assert RAW_KEY not in response.text

    listed = await support.request(app, "GET", "/api/chat/custom/credential", uid=OWNER)
    assert listed.status_code == 200
    assert listed.json()["credentials"][0]["key_masked"] == f"{RAW_KEY[:4]}…{RAW_KEY[-4:]}"
    assert RAW_KEY not in listed.text

    row = dict(
        d1.conn.execute(
            "SELECT key_first4,key_last4,sealed_credential "
            "FROM chat_custom_provider_credentials WHERE user_id=? AND provider_id=?",
            (OWNER, PROVIDER),
        ).fetchone()
    )
    assert row["key_first4"] == RAW_KEY[:4]
    assert row["key_last4"] == RAW_KEY[-4:]
    assert_raw_key_absent(d1, RAW_KEY)
    # 봉인은 서버 직접 경로에서만 다시 풀린다(그 결과는 응답으로 내지 않는다).
    assert await store.api_key(OWNER, PROVIDER) == RAW_KEY
    assert [row["action"] for row in audit_rows(d1)] == ["register"]
    assert audit_rows(d1)[0]["result"] == "success"
    assert RAW_KEY not in caplog.text


@pytest.mark.asyncio
async def test_old_row_without_first4_only_shows_last4(migrations):
    app, d1, store, recorder = build()
    await save(app)
    d1.conn.execute(
        "UPDATE chat_custom_provider_credentials SET key_first4=NULL WHERE user_id=?",
        (OWNER,),
    )
    d1.conn.commit()
    # PRAGMA 결과를 다시 읽어 기존 행도 목록에 남는지 확인한다.
    listed = await support.request(app, "GET", "/api/chat/custom/credential", uid=OWNER)
    credential = listed.json()["credentials"][0]
    assert credential["key_first4"] is None
    assert credential["key_masked"] == f"…{RAW_KEY[-4:]}"
    assert RAW_KEY not in listed.text


@pytest.mark.asyncio
async def test_verify_success_probes_once_and_does_not_store(migrations):
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, store, recorder = build(recorder)
    response = await support.request(
        app,
        "POST",
        "/api/chat/custom/credential/verify",
        uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["verified"] is True
    assert payload["models_count"] == 2
    # #9346 2단계: the one probe's model list rides back so the member can
    # choose a model before saving (no second upstream call, no store).
    assert payload["models"] == ["gpt-test-a", "gpt-test-b"]
    assert payload["key_masked"] == f"{RAW_KEY[:4]}…{RAW_KEY[-4:]}"
    assert RAW_KEY not in response.text
    assert len(recorder.requests) == 1, "verification must make exactly one upstream request"
    assert recorder.requests[0].url.path.endswith("/models")
    # 검증은 저장하지 않는다.
    assert list(d1.conn.execute("SELECT * FROM chat_custom_provider_credentials")) == []
    assert await store.api_key(OWNER, PROVIDER) is None
    assert [(r["action"], r["result"]) for r in audit_rows(d1)] == [("verify", "success")]
    assert_raw_key_absent(d1, RAW_KEY)


@pytest.mark.asyncio
async def test_verify_failure_message_and_audit_never_carry_key(migrations, caplog):
    caplog.set_level(logging.INFO)

    def refusing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": f"invalid key {RAW_KEY}", "code": "bad_key"}},
        )

    recorder = support.ProviderRecorder(refusing)
    app, d1, store, recorder = build(recorder)
    response = await support.request(
        app,
        "POST",
        "/api/chat/custom/credential/verify",
        uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY},
    )
    assert response.status_code in (401, 403, 502)
    payload = response.json()
    assert payload["ok"] is False
    assert RAW_KEY not in response.text
    assert RAW_KEY[:8] not in response.text
    assert RAW_KEY not in caplog.text
    assert [(r["action"], r["result"]) for r in audit_rows(d1)] == [("verify", "failure")]
    assert_raw_key_absent(d1, RAW_KEY)


@pytest.mark.asyncio
async def test_verify_models_drop_key_bearing_and_invalid_ids(migrations):
    """#9346 2단계: 검증 응답 모델 목록은 키를 품은 id와 형식 위반 id를 버린다."""
    def poisoned(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [
            {"id": f"{RAW_KEY}-leak"}, {"id": "not a model!!"}, {"id": "gpt-test-a"},
            {"id": "gpt-test-a"},
        ]})

    recorder = support.ProviderRecorder(poisoned)
    app, d1, store, recorder = build(recorder)
    response = await support.request(
        app,
        "POST",
        "/api/chat/custom/credential/verify",
        uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["models"] == ["gpt-test-a"]
    assert payload["models_count"] == 1
    assert RAW_KEY not in response.text
    assert await store.api_key(OWNER, PROVIDER) is None


@pytest.mark.asyncio
async def test_other_member_neither_sees_nor_deletes_owner_key(migrations):
    app, d1, store, recorder = build()
    await save(app)
    await save(app, uid=OTHER, key=OTHER_KEY)

    other_view = await support.request(app, "GET", "/api/chat/custom/credential", uid=OTHER)
    credentials = other_view.json()["credentials"]
    assert len(credentials) == 1
    assert credentials[0]["key_last4"] == OTHER_KEY[-4:]
    assert RAW_KEY not in other_view.text
    assert RAW_KEY[-4:] not in other_view.text

    # 다른 회원이 삭제를 요청하더라도 본인 행에만 적용된다(소유자 지정 인자는 없다).
    deleted = await support.request(
        app, "DELETE", f"/api/chat/custom/credential?provider={PROVIDER}", uid=OTHER
    )
    assert deleted.status_code == 200
    assert OTHER_KEY not in deleted.text
    assert await store.api_key(OWNER, PROVIDER) == RAW_KEY
    assert await store.api_key(OTHER, PROVIDER) is None
    assert_raw_key_absent(d1, OTHER_KEY)


@pytest.mark.asyncio
async def test_key_is_unusable_after_delete(migrations):
    app, d1, store, recorder = build()
    await save(app)
    deleted = await support.request(
        app, "DELETE", f"/api/chat/custom/credential?provider={PROVIDER}", uid=OWNER
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert await store.api_key(OWNER, PROVIDER) is None
    models = await support.request(
        app, "GET", f"/api/chat/custom/models?provider={PROVIDER}", uid=OWNER
    )
    assert models.status_code == 409
    assert models.json()["error"]["code"] == "custom_credential_required"
    assert RAW_KEY not in models.text
    assert [(r["action"], r["result"]) for r in audit_rows(d1)] == [
        ("register", "success"),
        ("delete", "success"),
    ]


@pytest.mark.asyncio
async def test_simple_register_audits_success_without_key(migrations, caplog):
    caplog.set_level(logging.INFO)
    recorder = support.ProviderRecorder(models_upstream)
    app, d1, store, recorder = build(recorder)
    response = await support.request(
        app,
        "POST",
        "/api/byok/register",
        uid=OWNER,
        json_body={"key": RAW_KEY},
    )
    assert response.status_code == 200, response.text
    assert response.json()["credential"]["key_masked"] == f"{RAW_KEY[:4]}…{RAW_KEY[-4:]}"
    assert RAW_KEY not in response.text
    assert await store.api_key(OWNER, PROVIDER) == RAW_KEY
    assert [(r["action"], r["result"]) for r in audit_rows(d1)] == [("register", "success")]
    assert_raw_key_absent(d1, RAW_KEY)
    assert RAW_KEY not in caplog.text


class PlaintextCipher:
    """변이체: 봉인을 꺼 키를 봉투에 그대로 쓴다."""

    def random_bytes(self, size: int) -> bytes:
        return b"x" * size

    async def encrypt(self, *, key, iv, plaintext, additional_data):
        return plaintext

    async def decrypt(self, *, key, iv, ciphertext, additional_data):
        return ciphertext


@pytest.mark.asyncio
async def test_mutation_unencrypted_storage_is_caught(migrations):
    app, d1, store, recorder = build()
    store.cipher = PlaintextCipher()
    await store.save(user_id=OWNER, provider_id=PROVIDER, api_key=RAW_KEY)
    with pytest.raises(AssertionError):
        assert_raw_key_absent(d1, RAW_KEY)


@pytest.mark.asyncio
async def test_mutation_audit_preserves_only_action_and_result(migrations):
    app, d1, store, recorder = build()
    await save(app)
    rows = audit_rows(d1)
    assert rows and set(rows[0]) == {"user_id", "provider_id", "action", "result", "created_at"}
    assert rows[0]["action"] in {"register", "delete", "verify"}
    assert rows[0]["result"] in {"success", "failure"}
    with pytest.raises(Exception):
        d1.conn.execute(
            "INSERT INTO chat_custom_credential_events "
            "(user_id,provider_id,action,result,created_at) VALUES (?,?,?,?,?)",
            (OWNER, PROVIDER, "key_material", "success", 0),
        )


@pytest.mark.asyncio
async def test_decision_advanced_put_verifies_before_save_or_fails_clearly(
    migrations, monkeypatch
):
    """결정 1: 검증 실패·불가 공급자는 저장 행을 만들지 않는다."""
    app, d1, store, recorder = build(support.ProviderRecorder(models_upstream))
    refusing = support.ProviderRecorder(
        lambda request: httpx.Response(401, json={"error": "refused"})
    )
    app, d1, store, recorder = build(refusing)
    response = await support.request(
        app,
        "PUT",
        "/api/chat/custom/credential",
        uid=OWNER,
        json_body={"provider": PROVIDER, "api_key": RAW_KEY},
    )
    assert response.status_code in (401, 403, 502)
    assert response.json()["error"]["code"] != "custom_credential_save_failed"
    assert RAW_KEY not in response.text
    assert list(d1.conn.execute("SELECT * FROM chat_custom_provider_credentials")) == []
    assert [row["result"] for row in audit_rows(d1)] == ["failure"]
    unsupported = CustomProvider(
        provider_id="no-probe-test",
        display_name="No probe test",
        base_origin="https://no-probe.example.test",
        wire="openai-chat",
        auth="bearer",
        models_path=None,
    )
    monkeypatch.setitem(CUSTOM_PROVIDERS, unsupported.provider_id, unsupported)
    app, d1, _, _ = build(support.ProviderRecorder(models_upstream))
    response = await support.request(
        app,
        "PUT",
        "/api/chat/custom/credential",
        uid=OWNER,
        json_body={"provider": unsupported.provider_id, "api_key": RAW_KEY},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "custom_key_verification_unsupported"
    assert RAW_KEY not in response.text
    assert list(d1.conn.execute("SELECT * FROM chat_custom_provider_credentials")) == []


@pytest.mark.asyncio
async def test_decision_mask_exposes_exactly_four_edges(migrations):
    """결정 2: 앞·뒤 표시는 모두 같은 이름 있는 4자 상수를 쓴다."""
    assert BYOK_MASK_VISIBLE_CHARS == 4
    app, d1, store, recorder = build()
    response = await save(app)
    payload = response.json()["credential"]
    assert payload["key_first4"] == RAW_KEY[:BYOK_MASK_VISIBLE_CHARS]
    assert payload["key_last4"] == RAW_KEY[-BYOK_MASK_VISIBLE_CHARS:]
    assert payload["key_masked"] == (
        RAW_KEY[:BYOK_MASK_VISIBLE_CHARS] + "…" + RAW_KEY[-BYOK_MASK_VISIBLE_CHARS:]
    )
    assert RAW_KEY not in response.text


@pytest.mark.asyncio
async def test_decision_old_row_is_never_backfilled_by_decrypting(migrations, monkeypatch):
    """결정 3: 앞 4자리 복구를 위해 봉인을 풀지 않고 다음 저장 때 채운다."""
    app, d1, store, recorder = build()
    await save(app)
    d1.conn.execute(
        "UPDATE chat_custom_provider_credentials SET key_first4=NULL WHERE user_id=?",
        (OWNER,),
    )
    d1.conn.commit()

    async def forbidden_decrypt(**kwargs):
        raise AssertionError("목록 채움은 봉인 해제를 하면 안 된다")

    monkeypatch.setattr(store.cipher, "decrypt", forbidden_decrypt)
    row = (await store.status(OWNER))[0]
    assert row["key_first4"] is None
    assert row["key_masked"] == f"…{RAW_KEY[-4:]}"
    original = store.cipher
    monkeypatch.undo()
    # undo도 테스트 의존성 밖으로 나가게 두지 않고, 다음 저장은 원래 봉인기로 한다.
    monkeypatch.setattr(store, "cipher", original)
    saved = await store.save(user_id=OWNER, provider_id=PROVIDER, api_key=RAW_KEY)
    assert saved["key_first4"] == RAW_KEY[:4]


@pytest.mark.asyncio
async def test_decision_byok_audit_expires_after_ninety_days(migrations):
    """결정 4: 90일 지난 감사만 기존 보관 정리로 삭제한다."""
    from app.retention_purge import purge_expired_by_retention

    app, d1, _, _ = build()
    moment = datetime(2026, 12, 8, tzinfo=timezone.utc)
    await record_credential_event(
        d1, user_id=OWNER, provider_id=PROVIDER, action="verify", result="success",
        now=(moment - timedelta(days=BYOK_AUDIT_RETENTION_DAYS - 1)).timestamp(),
    )
    await record_credential_event(
        d1, user_id=OWNER, provider_id=PROVIDER, action="verify", result="failure",
        now=(moment - timedelta(days=BYOK_AUDIT_RETENTION_DAYS + 1)).timestamp(),
    )
    assert BYOK_AUDIT_RETENTION_DAYS == 90
    await purge_expired_by_retention(d1, now=moment)
    rows = audit_rows(d1)
    assert [(r["action"], r["result"]) for r in rows] == [("verify", "success")]
    assert RAW_KEY not in repr(rows)


@pytest.mark.asyncio
async def test_decision_verification_limit_is_separate_owner_budget(migrations):
    """결정 5: 등급표가 아니라 소유자별 시간 창이 10회에 11번째를 거절한다."""
    app, d1, _, _ = build()
    assert PROBE_LIMIT_PER_HOUR == 10
    assert PROBE_WINDOW_SECONDS == 3600
    from padiem_ai_core import tier_limits

    assert "PROBE_LIMIT_PER_HOUR" not in vars(tier_limits)
    limiter = ProbeRateLimiter(d1, clock=lambda: 1_700_000_000)
    for _ in range(PROBE_LIMIT_PER_HOUR):
        await limiter.check_and_record(OWNER)
    with pytest.raises(ProbeRateLimited):
        await limiter.check_and_record(OWNER)
    await limiter.check_and_record(OTHER)
