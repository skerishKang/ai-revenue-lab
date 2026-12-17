"""Owner decision 2026-12-17: each grade may carry an ordered image model list.

``image_order`` is optional. Every entry must be a registered model that
declares the image capability, or the whole document is refused with a reason
code that names no model. A document without the key loads exactly as before.
All identities are the placeholder fixture's own.
"""
from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path

import pytest

from padiem_control_plane import product_tier_routes_private
from padiem_control_plane.models_registry import (
    REGISTRY_OVERRIDE_ENV,
    REGISTRY_PATH_ENV,
    TIER_IMAGE_ORDER_KEY,
    PrivateRegistryUnavailable,
    load_snapshot,
    tier_image_order,
    validate_document,
)

FIXTURE = Path(__file__).parent / "fixtures" / "models_private_fixture.json"


def _document() -> dict:
    """The placeholder document with its second model able to read an image."""
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    document["models"][1]["capabilities"] = [*document["models"][1]["capabilities"], "image"]
    return document


def _ids(document: dict) -> list[str]:
    return [row["id"] for row in document["models"]]


def _code(document: dict) -> str:
    with pytest.raises(PrivateRegistryUnavailable) as caught:
        validate_document(document)
    return caught.value.code


def test_a_document_without_the_key_loads_unchanged() -> None:
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    registry = validate_document(document)

    assert all(TIER_IMAGE_ORDER_KEY not in tier for tier in registry.tiers.values())
    assert tier_image_order(registry, "free") == ()
    assert tier_image_order(registry, "admin") == ()


def test_an_image_order_of_image_models_loads_in_order() -> None:
    document = _document()
    image_model = _ids(document)[1]
    document["tiers"]["plus"][TIER_IMAGE_ORDER_KEY] = [image_model]
    document["tiers"]["free"][TIER_IMAGE_ORDER_KEY] = []
    registry = validate_document(document)

    assert tier_image_order(registry, "plus") == (image_model,)
    assert tier_image_order(registry, "free") == ()
    assert tier_image_order(registry, "pro") == ()


def test_a_model_that_cannot_read_an_image_refuses_the_document() -> None:
    document = _document()
    document["tiers"]["free"][TIER_IMAGE_ORDER_KEY] = [_ids(document)[1], _ids(document)[0]]

    assert _code(document) == "registry_tier_image_order_not_image"


@pytest.mark.parametrize("value", [
    "not-a-list",
    [{"id": "x"}],
    "duplicate",
])
def test_a_malformed_image_order_refuses_the_document(value) -> None:
    document = _document()
    if value == "duplicate":
        value = [_ids(document)[1], _ids(document)[1]]
    document["tiers"]["max"][TIER_IMAGE_ORDER_KEY] = value

    assert _code(document) == "registry_tier_image_order"


def test_an_unknown_image_model_refuses_the_document() -> None:
    document = _document()
    document["tiers"]["pro"][TIER_IMAGE_ORDER_KEY] = ["example-provider/not-registered"]

    assert _code(document) == "registry_tier_unknown_model"


def test_any_other_tier_key_is_still_refused() -> None:
    document = _document()
    document["tiers"]["free"]["image"] = [_ids(document)[1]]

    assert _code(document) == "registry_tier_keys"


def _private_file(tmp_path: Path, document: dict) -> Path:
    target = tmp_path / "models-private.json"
    target.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    os.chmod(target, 0o600)
    return target


def test_a_refused_document_logs_the_code_and_no_model_identity(tmp_path, caplog) -> None:
    document = _document()
    refused = _ids(document)[0]
    document["tiers"]["free"][TIER_IMAGE_ORDER_KEY] = [refused]
    caplog.set_level(logging.WARNING)

    load = load_snapshot(_private_file(tmp_path, document))

    assert load.loaded is False
    assert load.code == "registry_tier_image_order_not_image"
    text = caplog.text
    assert "registry_tier_image_order_not_image" in text
    assert refused not in text
    assert "example-provider" not in text


def test_the_switch_aware_reader_answers_the_grade_order(tmp_path, monkeypatch) -> None:
    document = _document()
    image_model = _ids(document)[1]
    document["tiers"]["free"][TIER_IMAGE_ORDER_KEY] = [image_model]
    monkeypatch.delenv(REGISTRY_OVERRIDE_ENV, raising=False)
    monkeypatch.setenv(REGISTRY_PATH_ENV, str(_private_file(tmp_path, document)))

    assert product_tier_routes_private.tier_image_order("free") == (image_model,)
    assert product_tier_routes_private.tier_image_order("plus") == ()


def test_without_the_switch_the_reader_answers_empty(monkeypatch) -> None:
    monkeypatch.delenv(REGISTRY_OVERRIDE_ENV, raising=False)
    monkeypatch.delenv(REGISTRY_PATH_ENV, raising=False)

    assert product_tier_routes_private.tier_image_order("free") == ()


def test_the_input_document_is_not_changed_by_validation() -> None:
    document = _document()
    document["tiers"]["free"][TIER_IMAGE_ORDER_KEY] = [_ids(document)[1]]
    before = copy.deepcopy(document)
    validate_document(document)

    assert document == before
