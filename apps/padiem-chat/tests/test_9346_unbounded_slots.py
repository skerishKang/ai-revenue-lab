"""#9346: credential slots and the model preview roster have no count of ours.

The admin slot table takes any number of slots and any number of providers per
slot; the slot name keeps its strict shape. The owner preview reads any number
of B14 model rows; each row keeps its identity checks.
"""
from __future__ import annotations

import pytest

from app.credential_slots_routes import _safe_slot, _safe_slots
from app.owner_model_preview_routes import _validated_models


def _slot(number: int, providers: int = 1) -> dict:
    return {
        "slot": f"PADIEM_B14_CREDENTIAL_{number:02d}",
        "slot_number": number,
        "provider_ids": [f"provider-{n:04d}" for n in range(1, providers + 1)],
        "configured": False,
        "state": "empty",
        "state_detail": "",
        "length": None,
        "last4": None,
        "file_modified_at": None,
        "file_modified_source": "none",
        "last_success_at": None,
        "recent_error_codes": [],
    }


def test_one_hundred_fifty_slots_are_all_kept():
    rows = _safe_slots({"slots": [_slot(n) for n in range(1, 151)]})
    assert rows is not None
    assert len(rows) == 150
    assert rows[-1]["slot"] == "PADIEM_B14_CREDENTIAL_150"


def test_a_slot_shared_by_fifty_providers_is_kept():
    row = _safe_slot(_slot(3, providers=50))
    assert row is not None
    assert len(row["provider_ids"]) == 50


@pytest.mark.parametrize("name", [
    "PADIEM_B14_CREDENTIAL_0",
    "PADIEM_B14_CREDENTIAL_00",
    "PADIEM_B14_CREDENTIAL_001",
    "PADIEM_B14_CREDENTIAL_1a",
])
def test_a_malformed_slot_name_is_still_refused(name: str):
    row = {**_slot(1), "slot": name}
    assert _safe_slot(row) is None


def test_a_roster_of_one_thousand_models_is_read_whole():
    models = [{"model_id": f"padiem/model-{n:04d}", "name": f"Model {n:04d}"}
              for n in range(1, 1001)]
    assert len(_validated_models(models)) == 1000


def test_a_duplicate_model_row_is_still_refused():
    models = [{"model_id": "padiem/model-0001", "name": "A"},
              {"model_id": "padiem/model-0001", "name": "B"}]
    with pytest.raises(ValueError):
        _validated_models(models)
