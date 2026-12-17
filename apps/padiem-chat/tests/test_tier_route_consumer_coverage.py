"""#2800: the shared tier declaration must not be able to change without running Chat.

`app/model_policy.py` resolves every Plus/Pro/Max request through
`padiem_control_plane.product_tier_routes.active_route_for()`, so editing the declaration
alone changes which provider Chat sends users to. `B62 Padiem Chat CI` used to list only
`apps/padiem-chat/**`, `apps/korean-ai-platform/**` and `packages/padiem-ai-core/**`, so that
edit ran no Chat test at all.

The workflow lists its own file in the Chat PR path list (.github/scripts/b62_chat_pr_paths.py,
the classifier's filter since the Chat merge gate), which makes this test self-guarding:
deleting the entry is the change that runs the suite which then fails.

Text parsing only — no YAML dependency is added to the B62 lockfile.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.model_policy import (
    DEFAULT_B14_MODEL_ID,
    EXECUTABLE_B14_MODEL_IDS,
    LOW_B14_MODEL_ID,
)
from padiem_control_plane.product_tier_routes import (
    ProductTierLabel,
    ProductRouteStatus,
    get_tier,
)
from padiem_control_plane.product_tier_routes_private import (
    effective_active_route_for,
    effective_product_tier_routes,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github/workflows/b62-padiem-chat-ci.yml"
CONTRACT_PATH = "packages/padiem-control-plane/padiem_control_plane/product_tier_routes.py"


PR_PATHS = REPO_ROOT / ".github/scripts/b62_chat_pr_paths.py"


def _pull_request_path_filters(text: str) -> list[str]:
    """Return the Chat PR path list, in file order.

    Chat merge gate: the workflow runs on every ready PR (no `paths:` filter)
    and its classifier skips the Chat lanes for a PR outside CHAT_PR_PATHS,
    so that list is the trigger this test guards. `text` is the workflow.
    """
    lines = text.splitlines()
    start = next(
        (index for index, line in enumerate(lines) if re.match(r"^  pull_request:\s*$", line)),
        None,
    )
    assert start is not None, "workflow has no pull_request trigger"
    assert "b62_chat_pr_paths.py" in text, "workflow no longer names its PR path list"
    source = PR_PATHS.read_text(encoding="utf-8")
    block = source[source.index("CHAT_PR_PATHS = (") :]
    block = block[: block.index("\n)\n")]
    return [match.group(1) for match in re.finditer(r'^    "([^"]+)",\s*$', block, re.M)]


def test_chat_ci_runs_when_the_shared_tier_declaration_changes() -> None:
    assert CONTRACT_PATH in _pull_request_path_filters(WORKFLOW.read_text(encoding="utf-8")), (
        "Chat resolves product tiers from this file, so its suite must run when it changes; "
        "see #2800"
    )


def test_trigger_stays_narrow_to_the_declaration_file() -> None:
    filters = _pull_request_path_filters(WORKFLOW.read_text(encoding="utf-8"))
    assert not [entry for entry in filters if entry.endswith("padiem-control-plane/**")], (
        "watching the whole control-plane package would run B62 on unrelated edits"
    )


def test_chat_current_route_expectation_is_derived_not_restated() -> None:
    # A successor-pending product may have zero executable routes. Chat must mirror
    # that declaration instead of retaining a stale provider/model literal.
    # #5009: Free stays Beam, Plus/Pro/Max resolve Muse Spark from the same table.
    assert effective_active_route_for(ProductTierLabel.PLUS) is not None
    assert DEFAULT_B14_MODEL_ID == effective_active_route_for(ProductTierLabel.FREE).model_id
    assert LOW_B14_MODEL_ID == effective_active_route_for(ProductTierLabel.PLUS).model_id
    # The separate B62 Free model is a product-local executable route;
    # Plus/Pro/Max follow the shared cross-product declaration.
    assert set(EXECUTABLE_B14_MODEL_IDS) == {
        route.model_id
        for tier in effective_product_tier_routes()
        for route in tier.routes
        if route.status is ProductRouteStatus.EXECUTABLE
    }
    # #3767: the frozen ``== frozenset()`` restatement below used to duplicate the
    # derivation above while encoding the empty-route state; the derivation is the
    # contract, so only it is asserted now.


def test_owner_policy_invariants_are_not_traded_for_coverage() -> None:
    for tier in (ProductTierLabel.PLUS, ProductTierLabel.PRO, ProductTierLabel.MAX):
        definition = get_tier(tier)
        assert definition.silent_fallback_allowed is False
        assert "auto" not in definition.label.value.lower()
        assert "fallback" not in definition.label.value.lower()
        executable = [
            route for route in definition.routes if route.status is ProductRouteStatus.EXECUTABLE
        ]
        assert len(executable) <= 1
