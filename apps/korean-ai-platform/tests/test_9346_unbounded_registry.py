"""#9346: the B14 registry has no entry count of ours.

Registering models and providers is an administrator path (#9097); the registry
reads any number of providers, public models and routes. Shape checks stay.
"""
from __future__ import annotations

import pytest

from app.pilot.registry_v2 import (
    REGISTRY_V2_SCHEMA,
    RegistryV2Error,
    registry_v2_from_dict,
)


def _payload(providers: int, models: int, routes_per_model: int) -> dict:
    provider_ids = [f"provider-{n:04d}" for n in range(1, providers + 1)]
    model_rows = [
        {
            "model_id": f"padiem/model-{n:04d}",
            "display_name": f"Model {n:04d}",
            "context_window": None,
            "max_output_tokens": None,
        }
        for n in range(1, models + 1)
    ]
    routes = []
    for n in range(1, models + 1):
        for k in range(routes_per_model):
            provider = provider_ids[(n + k) % providers]
            routes.append({
                "route_id": f"{provider}:model-{n:04d}:{k}",
                "model_id": f"padiem/model-{n:04d}",
                "provider_id": provider,
                "upstream_model": f"upstream/model-{n:04d}",
                "enabled": True,
                "route_class": "external",
                "region": "GLOBAL",
            })
    return {
        "schema_version": REGISTRY_V2_SCHEMA,
        "providers": [{"provider_id": p, "display_name": p} for p in provider_ids],
        "models": model_rows,
        "routes": routes,
    }


def test_a_registry_far_past_the_old_counts_is_read_whole():
    registry = registry_v2_from_dict(_payload(providers=1000, models=5000, routes_per_model=2))
    assert len(registry.providers) == 1000
    assert len(registry.models) == 5000
    assert len(registry.routes) == 10000


@pytest.mark.parametrize("field", ["providers", "models", "routes"])
def test_an_empty_set_is_still_refused(field: str):
    payload = _payload(providers=2, models=2, routes_per_model=1)
    payload[field] = []
    with pytest.raises(RegistryV2Error):
        registry_v2_from_dict(payload)
