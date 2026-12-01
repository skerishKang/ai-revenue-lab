"""#261201: the identity keepwarm is off by default; one switch restores the old period.

The warm cycle used to run every 45 seconds on every host. It is now off unless
PADIEM_CHAT_IDENTITY_KEEPWARM_SECONDS names a period, so a quiet host sends no
warm-up RPCs. Setting the variable to 45 restores the previous behaviour.
"""
from __future__ import annotations

import pytest

import app.local_cpython as local_cpython
from app.local_service_bridge import HttpRpcBinding

ENV = "PADIEM_CHAT_IDENTITY_KEEPWARM_SECONDS"
ORIGIN = "https://identity.example.test"
SECRET = "com2-host-identity-secret-0123456789abcdef"


def test_unset_means_off(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert local_cpython._identity_keepwarm_seconds() == 0.0


@pytest.mark.parametrize("raw", ["", "   ", "0", "0.0", "abc", "-5"])
def test_zero_unreadable_or_negative_means_off(monkeypatch, raw):
    monkeypatch.setenv(ENV, raw)
    assert local_cpython._identity_keepwarm_seconds() == 0.0


def test_the_old_period_is_restored_by_one_switch(monkeypatch):
    monkeypatch.setenv(ENV, "45")
    assert local_cpython._identity_keepwarm_seconds() == 45.0


def test_another_period_is_taken_as_given(monkeypatch):
    monkeypatch.setenv(ENV, "600")
    assert local_cpython._identity_keepwarm_seconds() == 600.0


def test_a_binding_built_with_the_default_schedules_no_warm_cycle(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    binding = HttpRpcBinding(
        ORIGIN, SECRET, keepwarm_seconds=local_cpython._identity_keepwarm_seconds())
    assert binding._keepwarm == 0.0
    assert binding._warm_timer is None
