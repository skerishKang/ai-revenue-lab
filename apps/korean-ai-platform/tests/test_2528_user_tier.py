"""#2528 grade unit checks (the translate window contract was retired in #9938)."""
from __future__ import annotations

import pytest

from app.pilot.user_tier import (
    USER_TIERS,
    daily_limit_applies,
    normalize_user_tier,
)

OTHER_TIERS = ("plus", "pro", "max", "admin")
FREE_FORMS = [
    pytest.param(None, id="absent"),
    pytest.param("free", id="free"),
    pytest.param("member", id="old-member"),
    pytest.param("beta", id="old-beta"),
    pytest.param("ai_customer", id="old-ai-customer"),
    pytest.param("", id="empty"),
    pytest.param("ADMIN", id="wrong-case"),
    pytest.param(" admin", id="padded"),
    pytest.param("vip", id="unknown-value"),
    pytest.param(7, id="number"),
    pytest.param(["admin"], id="list"),
    pytest.param({"friends": ["x"], "email": "x"}, id="dict-with-private-keys"),
]


def test_the_five_agreed_grades_and_nothing_else():
    assert USER_TIERS == ("free", "plus", "pro", "max", "admin")


@pytest.mark.parametrize("tier", USER_TIERS)
def test_a_known_grade_is_kept(tier):
    assert normalize_user_tier(tier) == tier


@pytest.mark.parametrize("value", FREE_FORMS)
def test_an_unknown_grade_is_free(value):
    assert normalize_user_tier(value) == "free"


def test_only_free_is_judged_against_the_daily_count():
    assert daily_limit_applies("free") is True
    assert [daily_limit_applies(tier) for tier in OTHER_TIERS] == [False, False, False, False]
    assert daily_limit_applies("vip") is True
    assert daily_limit_applies(None) is True
