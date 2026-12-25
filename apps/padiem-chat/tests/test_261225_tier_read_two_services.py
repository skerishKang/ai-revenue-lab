"""등급 읽기 API를 서비스마다 다른 키로 연다: 러브트리와 글로벌 클래스룸."""
from __future__ import annotations

import asyncio
import importlib.util
import logging
from pathlib import Path

import pytest

from app import member_tier_read_routes as tier_read
from test_2592_member_tier_read import ACCOUNT_ID, _state, body_of, submit

LOVETREE_ENV = "PADIEM_TIER_READ_KEY_LOVETREE"
CLASSROOM_ENV = "PADIEM_TIER_READ_KEY_GLOBAL_CLASSROOM"
LOVETREE_KEY = "unit-test-lovetree-placeholder"
CLASSROOM_KEY = "unit-test-classroom-placeholder"
HOST = Path(__file__).resolve().parents[3] / "deploy/host-com2/chat"


def put(monkeypatch, *, lovetree=None, classroom=None):
    for name, value in ((LOVETREE_ENV, lovetree), (CLASSROOM_ENV, classroom)):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)


def ask(key):
    response = asyncio.run(submit(_state(), key=key))
    return response.status_code, body_of(response)


def config_check():
    spec = importlib.util.spec_from_file_location("chat_check_config_261225", HOST / "check_config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


OPEN = {"ok": True, "tier": "max", "reason": "approved", "cache_seconds": 60}


@pytest.mark.parametrize("key,site", [(LOVETREE_KEY, "lovetree"), (CLASSROOM_KEY, "global-classroom")])
def test_each_service_reads_with_its_own_key_and_the_log_names_only_the_service(
        monkeypatch, caplog, key, site):
    put(monkeypatch, lovetree=LOVETREE_KEY, classroom=CLASSROOM_KEY)
    with caplog.at_level(logging.INFO, logger="app.member_tier_read_routes"):
        assert ask(key) == (200, OPEN)
    lines = [row.getMessage() for row in caplog.records if "tier_read" in row.getMessage()]
    assert len(lines) == 1 and f"tier_read site={site} " in lines[0]
    for hidden in (LOVETREE_KEY, CLASSROOM_KEY, ACCOUNT_ID):
        assert hidden not in caplog.text


@pytest.mark.parametrize("only,works,refused", [
    ({"lovetree": LOVETREE_KEY}, LOVETREE_KEY, CLASSROOM_KEY),
    ({"classroom": CLASSROOM_KEY}, CLASSROOM_KEY, LOVETREE_KEY),
])
def test_one_key_alone_opens_only_its_service(monkeypatch, only, works, refused):
    put(monkeypatch, **only)
    assert ask(works) == (200, OPEN)
    assert ask(refused)[0] == 401


@pytest.mark.parametrize("weak", ["", " " * 40, "short", "a" * 15, "a" * 15 + "  "])
def test_a_blank_or_short_key_lets_nobody_in_and_leaves_the_other_service_alone(monkeypatch, weak):
    put(monkeypatch, classroom=weak)
    assert ask(weak or "x")[0] == 503
    put(monkeypatch, lovetree=weak)
    assert ask(weak or "x")[0] == 503
    put(monkeypatch, lovetree=LOVETREE_KEY, classroom=weak)
    assert ask(weak or "x")[0] == 401
    assert ask(LOVETREE_KEY) == (200, OPEN)


@pytest.mark.parametrize("second", [LOVETREE_KEY, LOVETREE_KEY + " "])
def test_the_same_key_for_both_turns_reading_off(monkeypatch, second):
    put(monkeypatch, lovetree=LOVETREE_KEY, classroom=second)
    status, body = ask(LOVETREE_KEY)
    assert (status, body["error"]["code"]) == (503, "tier_read_not_configured")


def test_every_key_is_compared_even_after_a_match(monkeypatch):
    put(monkeypatch, lovetree=LOVETREE_KEY, classroom=CLASSROOM_KEY)
    compared, real = [], tier_read.hmac.compare_digest
    monkeypatch.setattr(tier_read.hmac, "compare_digest",
                        lambda a, b: compared.append((len(a), len(b))) or real(a, b))
    for key in (LOVETREE_KEY, CLASSROOM_KEY, "wrong"):
        compared.clear()
        ask(key)
        assert compared == [(32, 32), (32, 32)]


def test_the_config_check_names_the_problem_and_never_a_value(monkeypatch):
    check = config_check()
    assert check.TIER_READ_KEY_ENVS == tuple(tier_read.SITE_KEY_ENVS.values())
    assert check.TIER_READ_KEY_MIN_CHARS == tier_read.MIN_KEY_CHARS
    example = (HOST / ".env.example").read_text(encoding="utf-8").splitlines()
    for name in check.TIER_READ_KEY_ENVS:
        assert example.count(name + "=") == 1

    for fine in ({}, {"lovetree": LOVETREE_KEY}, {"lovetree": LOVETREE_KEY, "classroom": CLASSROOM_KEY}):
        put(monkeypatch, **fine)
        assert check.tier_read_key_warnings() == []
    put(monkeypatch, classroom="short-secret")
    (line,) = check.tier_read_key_warnings()
    assert CLASSROOM_ENV in line and "short-secret" not in line
    put(monkeypatch, lovetree=LOVETREE_KEY, classroom=LOVETREE_KEY)
    (line,) = check.tier_read_key_warnings()
    assert LOVETREE_ENV in line and CLASSROOM_ENV in line and LOVETREE_KEY not in line
