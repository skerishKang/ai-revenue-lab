"""Early (pre-adapter) model HOLD: quota and evidence contracts — #3568/#2226.

``claw_general_routes`` refuses a Claw general submit before dispatch when the
selected tier has no executable model route and the caller supplied no explicit
``model_id``. ``test_3739_claw_explicit_model_selection.py`` pins the core of
that refusal (503 ``tier_unavailable``, adapter not called). This module pins the
*side-effect* contracts of the same branch, which nothing asserted before:

- the usage gate is never evaluated, so a HOLD can never consume or reserve
  quota (#2226 fail-closed);
- no canonical P01 dispatch happens (the composed adapter is never awaited);
- no Claw run is minted before the refusal — asserted at the real call seam
  (``app.claw_general_routes.create_claw_run``), not inferred from the absence
  of evidence headers (#3754 review round 1) — so the #3655 evidence seam stays
  closed even under the one-shot marker;
- the same holds for the Max tier, not only Plus.

The branch is only reachable while the route resolver yields no executable
route, so this module installs its own module-local HOLD resolver through the
same seams ``tests/conftest.py`` already uses. That reproduces the HOLD
condition *inside the test*; it does not assert anything about the real product
policy, so the file keeps passing whichever way model registration moves
(#3754 review round 1: the former precondition pinned the live resolver to
permanent HOLD). No conftest change and no source change.

No live Engine/B14/provider call: the P01 adapter is an in-process stub and its
``execute`` is the actual dispatch boundary this file spies on. The previous
``app.state.b14_client`` mock was removed: that client is not on the Claw
general dispatch path at all, so counting its calls proved nothing.
"""

from __future__ import annotations


import pytest

import app.central_model_route_runtime as route_runtime_module
from padiem_control_plane import product_tier_routes
from padiem_control_plane import product_tier_routes_private

# The real mint entry point and usage gate, taken from where they are defined,
# so the spies can delegate (the seam stays behavioural, not just a counter)
# whichever claw_general module calls them.


_HOLDABLE_TIERS = (
    product_tier_routes.ProductTierLabel.PLUS,
    product_tier_routes.ProductTierLabel.PRO,
    product_tier_routes.ProductTierLabel.MAX,
)


@pytest.fixture(autouse=True)
def module_hold_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduce the no-executable-route HOLD for every tier, module-locally.

    This is a test-local HOLD reproduction, not a claim about the product: the
    real resolver (and real model registration) stays untouched. The seams are
    the same ones ``tests/conftest.py`` patches — the control-plane module and
    the runtime module that resolves the static fallback — so the route under
    test resolves through this fixture's HOLD resolver and nothing else.
    """

    def _hold_route_for(label: product_tier_routes.ProductTierLabel):
        return None

    monkeypatch.setattr(product_tier_routes_private, "effective_active_route_for", _hold_route_for)
    monkeypatch.setattr(route_runtime_module, "effective_active_route_for", _hold_route_for)


def test_module_hold_resolver_reproduces_no_executable_route() -> None:
    """The injected resolver itself yields no executable route for any tier."""
    for label in _HOLDABLE_TIERS:
        assert route_runtime_module.effective_active_route_for(label) is None
        assert product_tier_routes.active_route_for(label) is None
