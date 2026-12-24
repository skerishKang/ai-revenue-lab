"""Leaving every service with a Global Classroom link on the account.

The classroom keeps its conversations in the member's browser and stores no member data on a
server, so the whole withdrawal only has to remove the link. A product nobody reviewed still
stops the withdrawal before anything is deleted. Real route, real migrations, a fake authority.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import locale_bundle
from _support.account_deletion import (
    BASE, DELETER_EMAIL, CanonicalAuthority, build_app, call, seed_db, token_for,
)

CLASSROOM = "global-classroom"
SUBJECT = "sub_classroom_member"
PREPARE, COMPLETE, ABORT = (
    "/internal/account-delete/" + step for step in ("prepare", "complete", "abort"))


class Authority(CanonicalAuthority):
    """The authority with the read-only removal check, and one product it may fail on."""

    def __init__(self, *products):
        super().__init__()
        self.links = [{"product_id": product, "product_user_id": user, "state": "active"}
                      for product, user in products]
        self.checked, self.refuses, self.breaks = [], None, None

    async def remove_product_link(self, *, product_id, validate_only=False, **target):
        if validate_only:
            self.checked.append(product_id)
            if product_id == self.refuses:
                raise RuntimeError("synthetic refusal")
            return {"ok": True, "removable": True}
        if product_id == self.breaks:
            raise RuntimeError("synthetic removal failure")
        return await super().remove_product_link(product_id=product_id, **target)

    def products(self):
        return [link["product_id"] for link in self.links]


@pytest.fixture
def member():
    db, accounts = seed_db()
    app, settings = build_app(db)
    user = accounts["deleter"]
    db.conn.execute("UPDATE users SET provider_subject=? WHERE id=?", ("shared:" + SUBJECT, user))
    authority = Authority(("b62", user), (CLASSROOM, "usr_classroom_member"))
    app.state.control_plane_identity_authority = authority
    paths = []

    async def transport(**kwargs):
        paths.append(kwargs["path"])
        answer = {PREPARE: {"ok": True, "prepared": True, "revoked_sessions": 1},
                  ABORT: {"ok": True, "aborted": True}}.get(kwargs["path"], {"ok": True, "deleted": True})
        return SimpleNamespace(status_code=200, json=lambda: answer)

    app.state.account_delete_rpc_transport = transport

    def leave(path):
        return call(app, settings, "POST", path, token=token_for(settings, user),
                    body={"confirm": DELETER_EMAIL}, origin=BASE)

    def exists():
        return db.conn.execute("SELECT 1 FROM users WHERE id=?", (user,)).fetchone() is not None

    return SimpleNamespace(db=db, authority=authority, paths=paths, leave=leave, exists=exists)


ALL, CHAT_ONLY = "/api/account/shared-delete", "/api/account/delete"


def test_leaving_every_service_removes_the_classroom_link_and_the_common_account(member):
    response = member.leave(ALL)
    assert response.status_code == 200, response.text
    assert response.json()["common_account_deleted"] is True
    assert member.authority.products() == [] and not member.exists()
    # The classroom link goes before the Chat link, and no classroom server is called.
    assert [removed[0] for removed in member.authority.removed] == [CLASSROOM, "b62"]
    assert member.paths == [PREPARE, COMPLETE]


def test_leaving_only_chat_keeps_the_classroom_link_and_the_common_account(member):
    response = member.leave(CHAT_ONLY)
    assert response.status_code == 200, response.text
    assert response.json()["common_account_deleted"] is False
    assert member.authority.products() == [CLASSROOM] and not member.exists()
    assert member.paths == []


def test_a_link_that_cannot_be_removed_stops_before_anything_is_deleted_and_can_be_retried(member):
    member.authority.refuses = CLASSROOM
    refused = member.leave(ALL)
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "shared_account_service_unavailable"
    assert member.exists() and member.authority.products() == ["b62", CLASSROOM]
    assert member.paths == []
    member.authority.refuses = None
    assert member.leave(ALL).status_code == 200
    assert member.authority.products() == [] and not member.exists()


def test_a_chat_failure_keeps_both_links_releases_the_lock_and_can_be_retried(member):
    batch = member.db.batch

    async def fail_once(statements):
        member.db.batch = batch
        raise RuntimeError("synthetic Chat deletion failure")

    member.db.batch = fail_once
    failed = member.leave(ALL)
    assert failed.status_code == 503
    assert failed.json()["error"]["code"] == "account_delete_failed"
    assert member.exists() and member.authority.products() == ["b62", CLASSROOM]
    assert member.paths == [PREPARE, ABORT]
    retried = member.leave(ALL)
    assert retried.status_code == 200 and retried.json()["common_account_deleted"] is True
    assert member.paths == [PREPARE, ABORT, PREPARE, COMPLETE]


@pytest.mark.parametrize("breaks,left", [(CLASSROOM, ["b62", CLASSROOM]), ("b62", ["b62"])])
def test_a_removal_that_breaks_half_way_never_reports_success(member, breaks, left):
    member.authority.breaks = breaks
    response = member.leave(ALL)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "shared_account_unlink_failed"
    assert member.authority.products() == left
    assert member.paths == [PREPARE, ABORT]


def test_a_product_nobody_reviewed_still_stops_the_whole_withdrawal(member):
    member.authority.links.append(
        {"product_id": "global-classroom-2", "product_user_id": "usr_unknown", "state": "active"})
    response = member.leave(ALL)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "shared_account_service_unavailable"
    assert member.exists() and len(member.authority.links) == 3
    assert member.authority.checked == [] and member.paths == []


def test_the_screen_says_what_stays_in_the_classroom_browser():
    key = "account-shared-delete-description"
    korean, english = locale_bundle.keys("ko")[key], locale_bundle.keys("en")[key]
    assert "글로벌 클래스룸에서 직접 지워 주세요" in korean and "계정 연결만 지웁니다" in korean
    assert "from Global Classroom yourself" in english and "just its account link" in english
    help_page = (locale_bundle.STATIC / "help.html").read_text(encoding="utf-8")
    assert "글로벌 클래스룸에서 직접 지워 주세요" in help_page
