"""A signed call consumes its id and runs in one trip, and is refused exactly when and how it was before."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from admission_rig import Rig

UNAVAILABLE = "engine_entitlement_identity_unavailable"


def run(work):
    return asyncio.run(asyncio.wait_for(work, timeout=30))


def code(answer):
    status, body = answer
    return status, body.get("error", {}).get("code") if isinstance(body, dict) else None


def receipt(rig, **changes):
    return {"usage_event": {
        "event_id": "evt-1", "idempotency_key": "use-1", "billing_semantic_id": "orchestration.run",
        "product_id": rig.product, "subject": {"subject_type": "user", "subject_id": rig.subject},
        "execution_id": "run-1", "outcome": "succeeded", "billing_disposition": "non_billable",
        "occurred_at": datetime.now(UTC).isoformat(), "route": {"status": "unknown"}, "cost": None,
        "tokens": {"input_tokens": None, "output_tokens": None, "total_tokens": None}, **changes}}


def test_an_admission_waits_for_one_trip_to_its_store_and_the_two_identity_reads():
    rig = Rig()
    status, body = run(rig.post("admit_usage", rig.admission()))
    print("TRIPS admit", rig.serial, rig.trips, dict(rig.statements))
    assert status == 200 and set(body) == {"ok", "snapshot", "reservation"} and body["reservation"]["admitted"] is True
    assert rig.trips == [
        "admission DO.claim_and_run",
        "identity Worker.resolve_product_user_for_subject", "identity DO.resolve_product_user_for_subject",
        "identity Worker.resolve_current_auth_session", "identity DO.resolve_current_auth_session"]
    assert rig.serial == 5 and rig.reservations() == [1]


def test_a_receipt_waits_for_one_trip_and_is_counted_once():
    rig = Rig()
    event = receipt(rig)
    first = run(rig.post("record_usage", event))
    print("TRIPS record", rig.serial, rig.trips, dict(rig.statements))
    assert first == (200, {"ok": True, "receipt": {"accepted": True, "event_id": "evt-1"}})
    assert rig.trips == ["admission DO.claim_and_run"]
    assert run(rig.post("record_usage", event)) == first and rig.events() == 1
    event["usage_event"]["outcome"] = "failed"
    assert code(run(rig.post("record_usage", event))) == (200, "usage_event_conflict") and rig.events() == 1


@pytest.mark.parametrize("ending", ["sign_out", "suspend"])
def test_a_member_whose_session_or_link_ended_is_refused(ending):
    rig = Rig()
    assert code(run(rig.post("admit_usage", rig.admission()))) == (200, None)
    getattr(rig, ending)()
    # An answer given before is not used again.
    assert code(run(rig.post("admit_usage", rig.admission()))) == (200, UNAVAILABLE)
    assert rig.reservations() == [1]


@pytest.mark.parametrize("ending", ["sign_out", "suspend"])
@pytest.mark.parametrize("at, refused", [
    ("identity DO.resolve_product_user_for_subject", True), ("identity DO.resolve_current_auth_session", True)])
def test_a_session_that_ends_before_its_read_is_refused_in_the_same_request(ending, at, refused):
    rig = Rig()
    rig.before[at] = getattr(rig, ending)
    assert (code(run(rig.post("admit_usage", rig.admission()))) == (200, UNAVAILABLE)) is refused
    assert rig.reservations() == []


def test_a_request_over_its_limit_is_reserved_as_refused():
    """The limit here is the most units of one request. Nothing counts down between requests."""
    rig = Rig(voice=True)
    grants = run(rig.post("admit_usage", rig.admission()))[1]["snapshot"]["grants"]
    [(key, most)] = [(grant["key"], grant["limit"]) for grant in grants if grant["limit"] is not None]

    async def together(*units):
        return await asyncio.gather(*(rig.post("admit_usage", rig.admission(
            billing_semantic_id=key, estimated_units=count)) for count in units))

    answers = run(together(most, most, most + 1))
    assert [body["reservation"]["admitted"] for _status, body in answers] == [True, True, False]
    unknown = run(rig.post("admit_usage", rig.admission(billing_semantic_id="not.granted")))
    assert unknown[1]["reservation"]["admitted"] is False
    assert rig.reservations() == [1, 1, 1, 0, 0]


def test_the_same_reservation_twice_is_one_row_and_a_changed_one_is_refused():
    rig = Rig()
    asked = rig.admission(idempotency_key="res-one-question")
    first, again = run(rig.post("admit_usage", asked)), run(rig.post("admit_usage", asked))
    assert first == again and rig.reservations() == [1]
    changed = rig.admission(idempotency_key="res-one-question", request_fingerprint="c" * 64)
    assert code(run(rig.post("admit_usage", changed))) == (200, "usage_reservation_replay_mismatch")
    assert rig.reservations() == [1]


def test_two_at_the_same_moment_are_judged_one_by_one():
    rig = Rig()

    async def together(first, second):
        return await asyncio.gather(rig.post("admit_usage", first), rig.post("admit_usage", second))

    same = rig.admission(idempotency_key="res-both")
    one, two = run(together(same, same))
    assert one == two and rig.reservations() == [1]
    one, two = run(together(rig.admission(), rig.admission(billing_semantic_id="not.granted")))
    assert [one[1]["reservation"]["admitted"], two[1]["reservation"]["admitted"]] == [True, False]


@pytest.mark.parametrize("together", [False, True])
def test_a_request_sent_twice_runs_once(together):
    rig = Rig()
    asked, name = rig.admission(), "req-0000000000000001"

    async def twice():
        calls = [rig.post("admit_usage", asked, service_id=name) for _ in range(2)]
        return await asyncio.gather(*calls) if together else [await call for call in calls]

    assert sorted(map(code, run(twice()))) == [(200, None), (409, "rpc_replay_detected")]
    assert rig.reservations() == [1]
    assert rig.trips.count("identity DO.resolve_current_auth_session") == 1


def test_a_request_that_is_not_ours_reaches_nothing():
    rig = Rig()
    assert code(run(rig.post("admit_usage", rig.admission(), secret="y" * 40))) == (403, "rpc_proof_invalid")
    assert code(run(rig.post("install_entitlement_snapshot", {}))) == (404, "rpc_unknown_method")
    assert code(run(rig.post("claim_and_run", {}))) == (404, "rpc_unknown_method")
    assert rig.trips == []


def test_a_signed_body_that_is_no_object_still_spends_its_id():
    rig = Rig()
    for raw in (b"[1]", b"{"):
        name = "req-" + raw.hex().rjust(16, "0")
        assert code(run(rig.post("admit_usage", None, raw=raw, service_id=name))) == (400, "rpc_invalid_json")
        assert code(run(rig.post("admit_usage", rig.admission(), service_id=name))) == (409, "rpc_replay_detected")
    assert rig.reservations() == []


def test_a_call_that_breaks_after_its_id_was_spent_is_a_failed_call():
    rig = Rig()

    async def broken(_payload):
        raise RuntimeError("storage")

    rig.authority.admit_usage = broken
    name = "req-0000000000000002"
    assert code(run(rig.post("admit_usage", rig.admission(), service_id=name))) == (500, "rpc_failed")
    assert code(run(rig.post("admit_usage", rig.admission(), service_id=name))) == (409, "rpc_replay_detected")


def test_a_store_that_cannot_keep_the_id_runs_nothing():
    rig = Rig()

    async def broken(*_args, **_more):
        raise RuntimeError("storage")

    rig.authority._service_ids.claim = broken
    assert code(run(rig.post("admit_usage", rig.admission()))) == (503, "rpc_replay_guard_error")
    assert rig.reservations() == [] and not any(name.startswith("identity") for name in rig.trips)


def test_a_store_still_on_the_code_before_is_asked_the_way_it_knows():
    """While a new version rolls out the gateway may be newer than the store."""
    rig = Rig()

    async def unknown(_payload):
        raise TypeError("no such method")

    rig.authority.claim_and_run = unknown
    status, body = run(rig.post("admit_usage", rig.admission()))
    assert status == 200 and body["reservation"]["admitted"] is True and rig.reservations() == [1]
    assert rig.trips[:3] == ["admission DO.claim_and_run", "admission DO.claim_service_id", "admission DO.admit_usage"]


def test_a_trip_that_broke_after_the_call_ran_is_not_run_again():
    rig = Rig()
    whole = rig.authority.claim_and_run

    async def lost(payload):
        await whole(payload)
        raise RuntimeError("the connection to the store was lost")

    rig.authority.claim_and_run = lost
    assert code(run(rig.post("admit_usage", rig.admission()))) == (409, "rpc_replay_detected")
    assert rig.reservations() == [1] and rig.trips.count("admission DO.admit_usage") == 0


def test_a_product_on_the_private_binding_calls_as_before():
    rig = Rig()
    answer = run(rig.gateway.admit_usage(rig.admission()))
    assert answer["reservation"]["admitted"] is True
    assert rig.trips[0] == "admission DO.admit_usage"


def test_the_store_runs_only_the_engines_four_calls_for_a_signed_id():
    rig = Rig()
    signed = {"service_id": "req-0000000000000003", "expires_at": 9999999999, "payload": {}}
    for method in ("install_entitlement_snapshot", "claim_service_id", "claim_and_run", None):
        answer = run(rig.authority.claim_and_run({**signed, "method": method}))
        assert answer["ok"] is False and answer["error"]["code"] == "invalid_engine_admission_authority_rpc"
