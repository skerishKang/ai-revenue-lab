"""Connected tiles use the existing success ink, not a source-text contract."""

from css_rules import declaration, find_rules_with_selector, rule_selector_list_contains, rules_for_sheet


def test_connected_tile_uses_existing_success_rule() -> None:
    selector = '#connectorsViewBody .capability-card[data-connector-status="connected"]'
    rules = find_rules_with_selector(rules_for_sheet("standalone-views.css"), selector + " .connector-tile-status")
    rules = [rule for rule in rules if rule.media is None]
    assert len(rules) == 1
    assert rule_selector_list_contains(rules[0], selector + " .capability-workspace")
    assert declaration(rules[0], "color") == "var(--standalone-connected-text)"
