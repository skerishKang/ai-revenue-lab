"""#9911 keys: deleting a custom key moves it to a 30-day trash.

The key row stays recoverable until the window closes: trashed keys are
never used and never listed as live, restore brings the same sealed key
back, permanent delete removes the row behind its purging claim, and the
daily expired purge empties the trash. All keys are fixture values.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from _support import byok_product_e2e as support
from app.credential_trash_purge import purge_expired_credentials

OWNER = support.OWNER
OTHER = support.OTHER
PROVIDER = "openai"
RAW_KEY = "sk-test-9911-owner-key-CCCC3333"

TRASH_MIGRATIONS = (
    "161_byok_key_first4.sql",
    "162_byok_credential_events.sql",
    "169_byok_credential_event_scope_tier.sql",
    "175_byok_credential_trash.sql",
)


@pytest.fixture
def migrations(monkeypatch):
    monkeypatch.setattr(support, "MIGRATIONS", support.MIGRATIONS + TRASH_MIGRATIONS)


@pytest.fixture
def app_store(migrations):
    return build()


def build():
    app, d1, _history, store, _recorder = support.build_app()
    return app, d1, store


async def save_key(app, uid=OWNER, key=RAW_KEY):
    response = await support.request(
        app,
        "PUT",
        "/api/chat/custom/credential",
        uid=uid,
        json_body={"provider": PROVIDER, "api_key": key},
    )
    assert response.status_code == 200, response.text
    return response


async def test_delete_trashes_the_key_and_hides_it_everywhere(app_store):
    app, _d1, store = app_store
    await save_key(app)
    assert await store.api_key(OWNER, PROVIDER) == RAW_KEY

    response = await support.request(
        app, "DELETE", f"/api/chat/custom/credential?provider={PROVIDER}", uid=OWNER,
    )
    assert response.status_code == 200 and response.json()["deleted"] is True

    # Trashed means unusable and unlisted, but still present for restore.
    assert await store.api_key(OWNER, PROVIDER) is None
    assert await store.status(OWNER) == []
    trashed = await store.trashed_status(OWNER)
    assert [row["provider"] for row in trashed] == [PROVIDER]
    assert trashed[0]["key_last4"] == RAW_KEY[-4:]


async def test_restore_brings_the_same_sealed_key_back(app_store):
    app, _d1, store = app_store
    await save_key(app)
    await store.delete(OWNER, PROVIDER)
    assert await store.restore(OWNER, PROVIDER) is True
    assert await store.api_key(OWNER, PROVIDER) == RAW_KEY
    assert await store.trashed_status(OWNER) == []


async def test_permanent_delete_removes_the_row_for_good(app_store):
    app, _d1, store = app_store
    await save_key(app)
    await store.delete(OWNER, PROVIDER)
    response = await support.request(
        app, "DELETE", f"/api/chat/custom/credential/permanent?provider={PROVIDER}", uid=OWNER,
    )
    assert response.status_code == 200 and response.json()["purge"] is True
    assert await store.trashed_status(OWNER) == []
    assert await store.restore(OWNER, PROVIDER) is False


async def test_expired_trash_cannot_be_restored(app_store):
    app, d1, store = app_store
    await save_key(app)
    await store.delete(OWNER, PROVIDER)
    old = (datetime.now(timezone.utc) - timedelta(days=31)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    d1.conn.execute(
        "UPDATE chat_custom_provider_credentials SET deleted_at=? WHERE user_id=? AND provider_id=?",
        (old, OWNER, PROVIDER),
    )
    d1.conn.commit()
    assert await store.restore(OWNER, PROVIDER) is False
    assert await store.trashed_status(OWNER) != []


async def test_daily_purge_empties_expired_trash(app_store):
    app, d1, store = app_store
    await save_key(app)
    await store.delete(OWNER, PROVIDER)
    old = (datetime.now(timezone.utc) - timedelta(days=31)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    d1.conn.execute(
        "UPDATE chat_custom_provider_credentials SET deleted_at=? WHERE user_id=? AND provider_id=?",
        (old, OWNER, PROVIDER),
    )
    d1.conn.commit()
    result = await purge_expired_credentials(d1)
    assert result["credentials"] == 1
    assert await store.trashed_status(OWNER) == []


async def test_fresh_save_over_a_trashed_row_revives_it(app_store):
    app, _d1, store = app_store
    await save_key(app)
    await store.delete(OWNER, PROVIDER)
    await save_key(app)
    assert await store.api_key(OWNER, PROVIDER) == RAW_KEY
    assert await store.trashed_status(OWNER) == []


async def test_another_owner_cannot_restore_or_purge(app_store):
    app, _d1, store = app_store
    await save_key(app)
    await store.delete(OWNER, PROVIDER)
    assert await store.restore(OTHER, PROVIDER) is False
    assert await store.purge(OTHER, PROVIDER) is False
    assert [row["provider"] for row in await store.trashed_status(OWNER)] == [PROVIDER]


async def test_restore_and_purge_routes_audit_their_actions(app_store):
    app, d1, store = app_store
    await save_key(app)
    await support.request(
        app, "DELETE", f"/api/chat/custom/credential?provider={PROVIDER}", uid=OWNER,
    )
    restored = await support.request(
        app, "POST", f"/api/chat/custom/credential/restore?provider={PROVIDER}", uid=OWNER,
    )
    assert restored.status_code == 200 and restored.json()["restore"] is True
    await support.request(
        app, "DELETE", f"/api/chat/custom/credential?provider={PROVIDER}", uid=OWNER,
    )
    purged = await support.request(
        app, "DELETE", f"/api/chat/custom/credential/permanent?provider={PROVIDER}", uid=OWNER,
    )
    assert purged.status_code == 200 and purged.json()["purge"] is True
    # #9911: the trash step rides in `trash_action`; `action` keeps the
    # pre-#9911 register/delete vocabulary, so both columns are checked.
    events = [
        (row[0], row[1])
        for row in d1.conn.execute(
            "SELECT action, trash_action FROM chat_custom_credential_events ORDER BY rowid"
        )
    ]
    assert ("register", "restore") in events
    assert ("delete", "purge") in events
