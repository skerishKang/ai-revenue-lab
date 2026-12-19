"""PR-B: the paired owner's connector context row is ensured once, by the authority, after judgement."""
from __future__ import annotations

import asyncio
import pytest

from test_identity_connector_account_key_read_rpc import (
    authority, owner, link, read, run, code, B62, B54, OWNER_SCOPE, CONTEXT, USER_A, USER_B,
)
from canonical_connector_account_write_rpc import (
    CONNECTOR_ACCOUNT_KEY_WRITE_METHODS, CONNECTOR_CONTEXT_ENSURE_DISABLED,
    CONNECTOR_CONTEXT_ENSURE_SWITCH, CONNECTOR_CONTEXT_WRITE_METHODS,
)

ENSURE = "ensure_connector_context_for_product_user"


def ready():
    do = authority()
    setattr(do.env, CONNECTOR_CONTEXT_ENSURE_SWITCH, "true")
    return do


def ensure(do, user=USER_A, **changes):
    payload = {"product_id": B62, "product_user_id": user} | changes
    return run(getattr(do, ENSURE)(payload))


def rows(do, subject):
    return do._storage.connection.execute(
        "SELECT count(*) FROM canonical_connector_context WHERE product_id=? AND subject_id=?",
        (B62, subject),
    ).fetchone()[0]


def snapshot(do):
    return tuple(do._storage.connection.iterdump())


def test_the_ensure_is_its_own_write_and_the_account_keyed_set_stays_pinned():
    assert CONNECTOR_CONTEXT_WRITE_METHODS == {ENSURE}
    assert ENSURE not in CONNECTOR_ACCOUNT_KEY_WRITE_METHODS
    assert CONNECTOR_CONTEXT_ENSURE_SWITCH == "CONTROL_PLANE_CONNECTOR_CONTEXT_ENSURE_RPC_ENABLED"


@pytest.mark.parametrize("switch", [None, "", "false", "1"])
def test_a_closed_switch_refuses_without_any_mutation(switch):
    do = authority()
    if switch is not None:
        setattr(do.env, CONNECTOR_CONTEXT_ENSURE_SWITCH, switch)
    subject = link(do, product=B62, user=USER_A, person="person-a")
    before = snapshot(do)
    assert code(ensure(do)) == CONNECTOR_CONTEXT_ENSURE_DISABLED
    assert snapshot(do) == before
    assert rows(do, subject) == 0


def test_first_pairing_creates_one_context_row_and_the_owner_scope_then_passes():
    do = ready()
    subject, _tenant, _sid = owner(do, context=False)
    assert rows(do, subject) == 0
    assert code(read(do, OWNER_SCOPE, subject)) == "canonical_scope_not_established"
    assert ensure(do) == {"ok": True}
    assert rows(do, subject) == 1
    scope = read(do, OWNER_SCOPE, subject)
    assert scope["ok"] is True and "scope" in scope


def test_repeating_the_ensure_keeps_the_same_single_row():
    do = ready()
    subject, _tenant, _sid = owner(do, context=False)
    assert ensure(do) == {"ok": True}
    first = read(do, CONTEXT, subject)
    assert ensure(do) == {"ok": True}
    assert rows(do, subject) == 1
    assert read(do, CONTEXT, subject) == first


def test_two_concurrent_ensures_return_the_same_single_context():
    do = ready()
    subject, _tenant, _sid = owner(do, context=False)

    async def concurrent():
        payload = {"product_id": B62, "product_user_id": USER_A}
        return await asyncio.gather(
            getattr(do, ENSURE)(dict(payload)), getattr(do, ENSURE)(dict(payload)),
        )

    answers = run(concurrent())
    assert answers == [{"ok": True}, {"ok": True}]
    assert rows(do, subject) == 1
    context = read(do, CONTEXT, subject)
    assert context["ok"] is True
    assert ensure(do) == {"ok": True}
    assert rows(do, subject) == 1
    assert read(do, CONTEXT, subject) == context


def test_each_owner_gets_only_their_own_row():
    do = ready()
    a, _tenant_a, _ = owner(do, user=USER_A, person="person-a", context=False)
    b, _tenant_b, _ = owner(do, user=USER_B, person="person-b", context=False)
    assert ensure(do, user=USER_A) == {"ok": True}
    assert rows(do, a) == 1 and rows(do, b) == 0
    assert ensure(do, user=USER_B) == {"ok": True}
    assert rows(do, a) == 1 and rows(do, b) == 1


def test_an_unknown_product_user_is_refused_before_any_mutation():
    do = ready()
    owner(do, context=False)
    before = snapshot(do)
    assert code(ensure(do, user="usr_" + "c" * 32)) == "canonical_product_identity_link_not_found"
    assert snapshot(do) == before


def test_a_link_without_an_active_membership_is_refused_before_any_mutation():
    do = ready()
    subject = link(do, product=B62, user=USER_B, person="person-b")
    before = snapshot(do)
    assert code(ensure(do, user=USER_B)) == "canonical_tenant_membership_not_found"
    assert snapshot(do) == before
    assert rows(do, subject) == 0


def test_the_ensure_is_pinned_to_the_chat_product():
    do = ready()
    subject, _tenant, _sid = owner(do, context=False)
    before = snapshot(do)
    assert code(ensure(do, product_id=B54)) == "connector_account_product_denied"
    assert snapshot(do) == before
    assert rows(do, subject) == 0


def test_extra_or_missing_fields_are_refused_before_any_mutation():
    do = ready()
    owner(do, context=False)
    before = snapshot(do)
    assert code(ensure(do, tenant_id="private-tenant-fixture")) == "invalid_identity_authority_rpc"
    assert code(run(getattr(do, ENSURE)({"product_id": B62}))) == "invalid_identity_authority_rpc"
    assert snapshot(do) == before
