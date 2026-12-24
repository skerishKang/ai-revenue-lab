"""Global Classroom(global-classroom) 제품 등록: 계정 번호 발급·조회 전용.

공통 로그인은 처음 보는 사람의 계정 번호를 이 권위에 요청하고, 제품 ID로
클라이언트 ID를 보낸다. 제품이 검토된 집합에 없으면 처음 로그인하는 사람이
모두 실패한다(#7541). 북AI와 같은 링크 전용 등급이라 세션·역조회는 닫혀 있다.

연결 제거 집합에도 들어 있다. 빠지면 이 연결을 지울 길이 없어, 교실에 한 번
로그인한 사람의 공통 계정이 탈퇴 뒤에도 끝까지 지워지지 않는다.

실제 생성자를 거친 실제 권위로 확인한다.
"""

from __future__ import annotations

import pathlib
import re
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_bookai_identity_registration import (  # noqa: E402
    _KEY,
    B62,
    MISMATCH,
    USER,
    _AlarmStorage,
    _worker_mod,
    authority,
    link,
    run,
)

from identity_authority_durable import CloudflareCanonicalIdentityAuthorityStore  # noqa: E402
from padiem_control_plane.contracts import SubjectType  # noqa: E402

CLASSROOM = "global-classroom"
OPERATION = "11111111-1111-4111-8111-111111111111"
PREVIOUS_PRODUCTS = _worker_mod._ALLOWED_PRODUCTS - {CLASSROOM}


def removal(account, *, product=CLASSROOM, operation=None):
    return {
        "product_id": product,
        "product_user_id": USER,
        "canonical_subject_id": account,
        "account_deletion_operation_id": operation,
    }


def test_the_previous_products_are_still_exactly_the_reviewed_ones() -> None:
    assert PREVIOUS_PRODUCTS == frozenset({"b62", "b54-padiem-claw", "lovetree-4-0", "b61"})
    assert _worker_mod._LINK_ONLY_PRODUCTS - {CLASSROOM} == frozenset({"b61"})
    assert _worker_mod._LINK_REMOVAL_PRODUCTS - {CLASSROOM} == PREVIOUS_PRODUCTS


def test_the_previous_deployed_list_no_longer_starts_with_this_code() -> None:
    env = types.SimpleNamespace(
        CONTROL_PLANE_ALLOWED_PRODUCTS=",".join(sorted(PREVIOUS_PRODUCTS)),
        CONTROL_PLANE_LINK_REMOVAL_PRODUCTS=",".join(sorted(PREVIOUS_PRODUCTS)),
        CONTROL_PLANE_IDENTITY_LOOKUP_KEY=_KEY,
        GOOGLE_CONNECT_TICKET_KEY=_KEY,
    )
    with pytest.raises(RuntimeError, match="product boundary"):
        _worker_mod.CanonicalIdentityDurableObject(types.SimpleNamespace(storage=_AlarmStorage()), env)


def test_first_login_is_given_an_account_number_and_found_again() -> None:
    do = authority()
    first = link(do, product=CLASSROOM)
    # Exactly what the common login checks before it accepts the account.
    assert first["ok"] is True
    assert first["link"]["state"] == "active"
    assert first["link"]["product_id"] == CLASSROOM
    assert first["link"]["product_user_id"] == USER
    assert re.fullmatch(r"sub_[A-Za-z0-9_-]+", first["link"]["canonical_subject_id"])
    again = link(do, product=CLASSROOM)
    assert again["link"]["canonical_subject_id"] == first["link"]["canonical_subject_id"]


@pytest.mark.parametrize("almost", ["global-classroom-", "Global-Classroom", "global_classroom", "global-classroo"])
def test_a_product_id_that_is_almost_right_is_refused(almost) -> None:
    refused = link(authority(), product=almost)
    assert refused["ok"] is False
    assert refused["error"]["code"] == MISMATCH


@pytest.mark.parametrize("first,second", [(CLASSROOM, B62), (B62, CLASSROOM)])
def test_one_person_keeps_one_number_across_chat_and_classroom(first, second) -> None:
    do = authority()
    account = link(do, product=first)["link"]["canonical_subject_id"]
    other = link(do, product=second, expected=account)
    assert other["ok"] is True
    assert other["link"]["canonical_subject_id"] == account
    listed = run(do.list_active_product_links_for_subject({"canonical_subject_id": account}))
    assert [item["product_id"] for item in listed["links"]] == [B62, CLASSROOM]


def test_no_session_or_reverse_lookup_is_opened() -> None:
    do = authority()
    account = link(do, product=CLASSROOM)["link"]["canonical_subject_id"]
    now = datetime.now(timezone.utc)
    refused = {
        "establish_auth_session": run(do.establish_auth_session({
            "product_id": CLASSROOM,
            "subject": {"subject_type": SubjectType.USER.value, "subject_id": account},
            "authenticated_at": now.isoformat(),
            "not_after": (now + timedelta(hours=1)).isoformat(),
        })),
        "resolve_product_user_for_subject": run(do.resolve_product_user_for_subject({
            "product_id": CLASSROOM, "canonical_subject_id": account,
        })),
    }
    for method, answer in refused.items():
        assert answer["ok"] is False, method
        assert answer["error"]["code"] == MISMATCH, method


def test_withdrawal_can_remove_the_classroom_link_and_finish_the_account() -> None:
    do = authority()
    account = link(do, product=CLASSROOM)["link"]["canonical_subject_id"]
    link(do, product=B62, expected=account)
    removed = run(do.remove_product_link(removal(account)))
    assert removed["ok"] is True
    assert removed["remaining_links"] == 1
    assert removed["common_account_deleted"] is False
    final = run(do.remove_product_link(removal(account, product=B62, operation=OPERATION)))
    assert final["ok"] is True
    assert final["common_account_deleted"] is True


def test_the_previous_product_set_cannot_list_an_account_with_a_classroom_link() -> None:
    # Why a rollback stops at the common login: once somebody has signed in to
    # the classroom, the previous authority refuses that person's whole listing,
    # and the listing is what Chat's withdrawal starts from.
    do = authority()
    account = link(do, product=CLASSROOM)["link"]["canonical_subject_id"]
    link(do, product=B62, expected=account)
    do._store = CloudflareCanonicalIdentityAuthorityStore(
        do._storage, lookup_key=b"K" * 32,
        allowed_product_ids=PREVIOUS_PRODUCTS,
        link_only_product_ids=frozenset({"b61"}),
        removable_product_ids=PREVIOUS_PRODUCTS,
    )
    listed = run(do.list_active_product_links_for_subject({"canonical_subject_id": account}))
    assert listed["ok"] is False
    assert listed["error"]["code"] == "identity_authority_storage_error"
