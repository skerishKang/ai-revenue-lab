"""#7241: a registry document that installs the native-wire Provider row.

The shared placeholder document (``fixtures/models_private_fixture.json``)
declares placeholder Providers only. The native tool wire (generateContent) is
served by the Provider row whose own adapter declares it, so a suite that drives
that wire cannot run against the placeholder alone: its Provider row, its
origin, its allowed host, its credential binding NAME and its model roster are
that adapter's own constants and table, read here off the module instead of
written into a test file.

The grade declarations (``tiers``) stay the placeholder ones: only the native
Provider row and its models are added, so every other suite-visible answer of
the placeholder document is unchanged.
"""
from __future__ import annotations

import json
from pathlib import Path

from _registry_values import adapter_constants, adapter_modules, native_wire_owner

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "models_private_fixture.json"

#: The install-evidence fields a private-v1 model row must carry.
_MODEL_ROW_SHAPE = (str, str, str, int, int | float, int | float, frozenset, int)


def _adapter_model_table(module) -> tuple[tuple, ...]:
    """The adapter's own declared model table.

    The table is selected by its shape -- ``(model_id, upstream, display_name,
    context_window, usd_per_1m_in, usd_per_1m_out, capabilities, sort_order)``
    rows -- so the module's private naming of it is not restated here.
    """
    for value in vars(module).values():
        if not isinstance(value, tuple) or not value:
            continue
        if all(
            isinstance(row, tuple) and len(row) == len(_MODEL_ROW_SHAPE)
            and all(isinstance(item, shape) for item, shape in zip(row, _MODEL_ROW_SHAPE))
            for row in value
        ):
            return value
    raise AssertionError("the native wire adapter declares no model table")


def _accepts_caller_reasoning_effort(model_id: str) -> bool:
    """Whether a caller may send ``reasoning_effort`` on this exact route.

    Asked of the app's own option table instead of restated here, so the tool
    route below is chosen by a code identity and not by a model name.
    """
    from app.pilot.model_native_parameters import (
        UnsupportedModelParameter, validate_native_parameters,
    )

    try:
        validate_native_parameters(model_id, {"reasoning_effort": "low"})
    except UnsupportedModelParameter:
        return False
    return True


def native_wire_document() -> dict:
    """The placeholder document plus the native-wire Provider row and models.

    One native route also declares the tool capability: the first native model
    that accepts a caller's documented reasoning option. A tool turn on these
    routes may carry that option, and a route that refuses it before dispatch
    could not express the tool-turn contract at all.
    """
    provider_id = native_wire_owner()
    module = adapter_modules()[provider_id]
    constants = adapter_constants(
        provider_id, "BASE_ORIGIN", "ALLOWED_HOST", "CREDENTIAL_BINDING",
        "SOURCE_CHECKED_AT",
    )
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    document["providers"][provider_id] = {
        "base_origin": constants["BASE_ORIGIN"],
        "allowed_hosts": [constants["ALLOWED_HOST"]],
        "credential_binding": constants["CREDENTIAL_BINDING"],
    }
    tool_route_declared = False
    for (model_id, upstream, display, context_window, price_in, price_out,
         capabilities, _sort_order) in _adapter_model_table(module):
        declared = set(capabilities)
        if not tool_route_declared and _accepts_caller_reasoning_effort(model_id):
            declared.add("tools")
            tool_route_declared = True
        document["models"].append({
            "id": model_id,
            "provider_id": provider_id,
            "upstream_model": upstream,
            "capabilities": sorted(declared),
            "enabled": True,
            "display_name": display,
            # The adapter's own display prefix is the Provider's product name.
            "provider_name": display.split(":", 1)[0].strip(),
            "context_window": context_window,
            "input_price_usd_per_1m": price_in,
            "output_price_usd_per_1m": price_out,
            "source": "Native wire adapter declaration",
            "source_checked_at": constants["SOURCE_CHECKED_AT"],
        })
    return document
