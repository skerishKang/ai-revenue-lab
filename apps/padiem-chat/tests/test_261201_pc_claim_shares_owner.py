"""#261201: a claim that reports shares records them under the code's owner.

The claim passed an undefined name as the owner of the candidate shares, so every
claim that carried shares ended in a NameError (500) after its code was already
consumed. These tests pin the contract: a claim with shares succeeds with the same
status as a claim without them, the candidates land under the owner of the code and
nowhere else, and a share that cannot be recorded does not fail the claim.
Every store here is the real SQLite database with the real migrations applied.
"""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from app.pc_device_pairing_routes import PC_PAIRING_CLAIM_PATH, PC_PAIRING_PATH
from app.pc_device_pairing_store import PcPairingError

from _support.pc_device_pairing import (
    NODE,
    ORIGIN,
    OTHER,
    OWNER,
    app_with,
    client,
    run,
    store,
)

SHARE = "//NAS/Projects"
SHARE_MAPPED = "Z:=//NAS/Docs"


async def _issue(app, *, user_id: str) -> dict:
    async with client(app, user_id=user_id) as session:
        response = await session.post(PC_PAIRING_PATH, json={})
        assert response.status_code == 201, response.text
        return response.json()["pairing"]


async def _claim(app, *, code: str, shares=None):
    payload = {"code": code, "mesh_node_id": NODE}
    if shares is not None:
        payload["shares"] = shares
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=ORIGIN,
        headers={"Origin": ORIGIN},
    ) as anonymous:
        return await anonymous.post(PC_PAIRING_CLAIM_PATH, json=payload)


def _candidate_paths(links) -> list[str]:
    return sorted(
        candidate["path"]
        for link in links
        for candidate in link["share_candidates"]
    )


def test_a_claim_with_shares_succeeds_and_records_them_under_the_code_owner() -> None:
    async def journey():
        pairing = store()
        app = app_with(pairing)
        issued = await _issue(app, user_id=OWNER)
        claimed = await _claim(app, code=issued["code"], shares=[SHARE, SHARE_MAPPED])
        return (
            claimed.status_code,
            claimed.json(),
            await pairing.list_links(user_id=OWNER),
            await pairing.list_links(user_id=OTHER),
        )

    status, body, owner_links, other_links = run(journey())
    # The success status of a pending claim is 202 (the same as a claim without shares).
    assert status == 202, body
    assert body["ok"] is True
    assert body["link"]["state"] == "pending_verification"
    # End condition: both reported shares are stored as candidates of the owner's link.
    assert _candidate_paths(owner_links) == sorted([SHARE, "//NAS/Docs"])
    assert other_links == []


def test_shares_of_another_accounts_code_belong_only_to_that_account() -> None:
    async def journey():
        pairing = store()
        app = app_with(pairing)
        issued = await _issue(app, user_id=OTHER)
        claimed = await _claim(app, code=issued["code"], shares=[SHARE])
        return (
            claimed.status_code,
            await pairing.list_links(user_id=OTHER),
            await pairing.list_links(user_id=OWNER),
        )

    status, other_links, owner_links = run(journey())
    assert status == 202
    # End condition: the candidate is under the code's owner, and the other account has none.
    assert _candidate_paths(other_links) == [SHARE]
    assert owner_links == []


def test_a_claim_without_shares_keeps_its_existing_outcome() -> None:
    async def journey():
        pairing = store()
        app = app_with(pairing)
        issued = await _issue(app, user_id=OWNER)
        claimed = await _claim(app, code=issued["code"])
        return claimed.status_code, claimed.json(), await pairing.list_links(user_id=OWNER)

    status, body, links = run(journey())
    assert status == 202
    assert body["ok"] is True
    assert body["drives_status"] == "not_applied"
    # End condition: no share candidate is created when the claim reports none.
    assert [link["mesh_node_id"] for link in links] == [NODE]
    assert _candidate_paths(links) == []


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("store unavailable"), PcPairingError("share record refused")],
    ids=["unexpected-error", "refused-by-store"],
)
def test_a_share_that_cannot_be_recorded_does_not_fail_the_claim(monkeypatch, failure) -> None:
    async def refuse_shares(**_values):
        raise failure

    async def journey():
        pairing = store()
        monkeypatch.setattr(pairing, "seed_share_candidates", refuse_shares)
        app = app_with(pairing)
        issued = await _issue(app, user_id=OWNER)
        claimed = await _claim(app, code=issued["code"], shares=[SHARE])
        return claimed.status_code, claimed.json(), await pairing.list_links(user_id=OWNER)

    status, body, links = run(journey())
    # End condition: the claim is still a success, the link exists, and nothing was recorded.
    assert status == 202, body
    assert body["ok"] is True
    assert [link["mesh_node_id"] for link in links] == [NODE]
    assert _candidate_paths(links) == []
