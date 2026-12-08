"""#9601 PR B: who may select which model, enforced on the server.

Verified administrators may select every registered model. Max members are
bounded by the operator allowlist (private config), falling back to the
grade roster when no config is present. Other member grades cannot select:
a request that names a model outside the caller's range is refused with
403 `model_not_selectable` instead of silently falling back to the default.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app import conversation_model_options as options

PRIMARY = "fixture/primary"
SECOND = "fixture/second"
THIRD = "fixture/third"
FOURTH = "fixture/fourth"
ALL_MODELS = (PRIMARY, SECOND, THIRD, FOURTH)
ROUTE = SimpleNamespace(ok=True, model_id=PRIMARY, fallback_model_id=SECOND)


def _row(model_id: str) -> dict:
    return {
        "model_id": model_id,
        "name": f"fixture {model_id}",
        "visible_tiers": None,
        "b14_enabled": True,
        "owner_excluded": False,
        "conversation_policy": {"free": {}, "plus": {}, "pro": {}, "max": {}, "admin": {}},
    }


class _Resolver:
    def __init__(self):
        self.rows = [_row(model_id) for model_id in ALL_MODELS]
        self.toggles: dict = {}
        self.rosters = {
            "free": (PRIMARY,),
            "plus": (PRIMARY,),
            "pro": (PRIMARY,),
            "max": (PRIMARY, SECOND),
            "admin": (PRIMARY, SECOND),
        }

    async def conversation_catalog(self):
        return list(self.rows), self.toggles, self.rosters


def _request() -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                b14_model_choice_resolver=_Resolver(),
                central_model_policy_store=None,
                settings=SimpleNamespace(session_secret="x" * 40),
            )
        )
    )


def _as_admin(monkeypatch, value: bool) -> None:
    async def fake_admin(request, user_id):
        return value

    monkeypatch.setattr(options, "is_model_admin", fake_admin)


def _as_member_grade(monkeypatch, grade: str) -> None:
    async def fake_grade(request, user_id, access=None):
        return grade

    monkeypatch.setattr(options, "verified_member_grade", fake_grade)


def _load(request, grade: str, uid: str = "user-1"):
    return asyncio.run(options.load_grade_options(request, uid, grade, route=ROUTE))


def _ref_for(loaded, model_id: str) -> str:
    inverse = {model: ref for ref, model in loaded.references().items()}
    return inverse[model_id]


def _prepare(request, grade: str, ref=None, uid: str = "user-1", basis=None):
    raw = {"tier": grade}
    if ref is not None:
        raw["conversation_options"] = {"tier": grade, "model": ref}
        if basis is not None:
            raw["conversation_options"]["basis"] = basis
    return asyncio.run(
        options.prepare_conversation_turn(request, uid, raw, "안녕하세요", None, route=ROUTE)
    )


def test_administrator_role_selects_every_registered_model(monkeypatch):
    _as_admin(monkeypatch, True)
    monkeypatch.setattr(options, "ADMIN_B14_MODEL_ID", PRIMARY)
    loaded = _load(_request(), "admin")
    assert set(loaded.models) == set(ALL_MODELS)
    refusal, plan = _prepare(_request(), "admin", _ref_for(loaded, FOURTH), basis=loaded.basis(FOURTH))
    assert refusal is None
    assert plan.model_id == FOURTH


def test_max_member_is_bounded_by_the_private_allowlist(monkeypatch, tmp_path):
    _as_admin(monkeypatch, False)
    _as_member_grade(monkeypatch, "max")
    allow = tmp_path / "allowlist.json"
    allow.write_text(json.dumps({"max": [THIRD]}), encoding="utf-8")
    monkeypatch.setenv("PADIEM_CHAT_MODEL_ALLOWLIST_PATH", str(allow))
    loaded = _load(_request(), "max")
    assert set(loaded.models) == {PRIMARY, THIRD}
    refusal, plan = _prepare(_request(), "max", _ref_for(loaded, THIRD), basis=loaded.basis(THIRD))
    assert refusal is None
    assert plan.model_id == THIRD
    refusal, plan = _prepare(_request(), "max", "outside-ref")
    assert plan is None
    assert refusal.status_code == 403
    assert json.loads(refusal.body)["error"]["code"] == "model_not_selectable"


def test_max_without_private_config_uses_the_roster(monkeypatch):
    _as_admin(monkeypatch, False)
    _as_member_grade(monkeypatch, "max")
    monkeypatch.delenv("PADIEM_CHAT_MODEL_ALLOWLIST_PATH", raising=False)
    loaded = _load(_request(), "max")
    assert set(loaded.models) == {PRIMARY, SECOND}
    refusal, plan = _prepare(_request(), "max", "outside-ref")
    assert plan is None
    assert refusal.status_code == 403
    assert json.loads(refusal.body)["error"]["code"] == "model_not_selectable"


@pytest.mark.parametrize("grade", ["free", "plus", "pro"])
def test_lower_member_grades_cannot_select(monkeypatch, grade):
    _as_admin(monkeypatch, False)
    _as_member_grade(monkeypatch, grade)
    monkeypatch.delenv("PADIEM_CHAT_MODEL_ALLOWLIST_PATH", raising=False)
    loaded = _load(_request(), grade)
    assert set(loaded.models) == {PRIMARY}
    refusal, plan = _prepare(_request(), grade, "outside-ref")
    assert plan is None
    assert refusal.status_code == 403
    assert json.loads(refusal.body)["error"]["code"] == "model_not_selectable"
    refusal, plan = _prepare(_request(), grade)
    assert refusal is None
    assert plan.model_id == PRIMARY


def test_verified_administrator_explicit_grade_is_honored(monkeypatch):
    _as_admin(monkeypatch, True)
    monkeypatch.setattr(options, "ADMIN_B14_MODEL_ID", PRIMARY)
    refusal, plan = _prepare(_request(), "free")
    assert refusal is None
    assert plan.wire.grade == "free"
    assert plan.model_id == PRIMARY
    refusal, plan = _prepare(_request(), "max")
    assert refusal is None
    assert plan.wire.grade == "max"


def test_verified_administrator_without_selection_uses_admin_grade(monkeypatch):
    _as_admin(monkeypatch, True)
    monkeypatch.setattr(options, "ADMIN_B14_MODEL_ID", PRIMARY)
    loaded = _load(_request(), "admin")
    assert loaded.grade == "admin"
    assert set(loaded.models) == set(ALL_MODELS)
    refusal, plan = asyncio.run(
        options.prepare_conversation_turn(_request(), "user-1", {}, "안녕하세요", None, route=ROUTE)
    )
    assert refusal is None
    assert plan.wire.grade == "admin"


def test_member_naming_a_different_grade_is_refused(monkeypatch):
    _as_admin(monkeypatch, False)
    _as_member_grade(monkeypatch, "free")
    refusal, plan = _prepare(_request(), "max")
    assert plan is None
    assert refusal.status_code == 403
    assert json.loads(refusal.body)["error"]["code"] == "grade_not_selectable"


def test_verified_administrator_stale_max_ref_is_refused(monkeypatch):
    _as_admin(monkeypatch, True)
    monkeypatch.setattr(options, "ADMIN_B14_MODEL_ID", PRIMARY)
    # A stale member-grade ref supplied with the turn is outside the
    # administrator scope: refused, never silently routed to a member order.
    refusal, plan = _prepare(_request(), "max", "stale-max-ref")
    assert plan is None
    assert refusal.status_code == 403
    assert json.loads(refusal.body)["error"]["code"] == "model_not_selectable"
