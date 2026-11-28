"""#8022 / #8954-12 — legacy glass dialog ink and standalone connector edge.

The old Connectors dialog retains its ink hairline. The standalone Connectors
screen now uses each theme's own card surface and neutral border for unselected
tiles; only keyboard focus/hover gets the existing accent border. No new rule.
"""

from __future__ import annotations

from pathlib import Path

from css_rules import declaration, parse_rules
from _support.claw_static import sheet

STATIC = Path(__file__).resolve().parents[1] / "static"
STANDALONE_CSS = (STATIC / "standalone-views.css").read_bytes().decode("utf-8", errors="replace")
CAPABILITY_CSS = (STATIC / "capability-nav.css").read_bytes().decode("utf-8", errors="replace")

MIX = "color-mix(in srgb, var(--text-deep-ink) 50%, transparent)"
HAIRLINE = """color-mix(in srgb,
    var(--connector-card-hairline,
      light-dark(
        color-mix(in srgb, var(--line) 58%, var(--text)),
        color(from var(--line) srgb r g b / calc(alpha * 0.8 + 0.2))
      )) 80%,
    var(--text))"""


def _normalize(value: str) -> str:
    return "".join(value.split())
# #7811 C2: the dialog mirror's fallback literal moved into a :root token;
# the view sheet points at its own standalone token. Both resolve to the same .14 ink in
# every non-glass theme (pinned by the capability-nav token contract).
HAIRLINE_DIALOG = "var(--connector-card-hairline, var(--capability-nav-connectors-edge))"


def _rules(css: str):
    return parse_rules(css)


def _glass_scoped(rules: list, suffix: str, label: str):
    matched = [rule for rule in rules
               if rule.media is None
               and any(selector.endswith(suffix) for selector in rule.selectors)
               and (declaration(rule, "border-color") or "").find("--connector-card-hairline") >= 0]
    assert len(matched) == 1, f"{label}: glass 스코프 규칙 1개, 실제 {len(matched)}개"
    return matched[0]


def test_unselected_standalone_connectors_keep_the_proven_glass_ink_edge() -> None:
    rules = _rules(STANDALONE_CSS)
    for selector in ("#connectorsViewBody .capability-card",
                     "#connectorsViewBody .connector-retry"):
        matched = [rule for rule in rules if rule.media is None
                   and selector in rule.selectors
                   and _normalize(declaration(rule, "border-color") or "") == _normalize(HAIRLINE)]
        assert len(matched) == (2 if selector.endswith(".capability-card") else 1), selector
    tile_rules = _rules(sheet("connector-pages.css"))
    highlighted = [rule for rule in tile_rules
                   if '#connectorsGrid .capability-card.connector-tile:focus-visible' in rule.selectors
                   and '#connectorsGrid .capability-card.connector-tile:hover' in rule.selectors]
    assert len(highlighted) == 1
    assert declaration(highlighted[0], "border-color") == "var(--accent-strong)"


def test_glass_connector_dialog_mirror_matches_the_view() -> None:
    rules = _rules(CAPABILITY_CSS)
    for suffix, label in [
        ("#connectorsDialog .capability-card", "연결 카드(다이얼로그)"),
        ("#connectorsDialog .connector-retry", "재시도 단추(다이얼로그)"),
    ]:
        rule = _glass_scoped(rules, suffix, label)
        assert _mix(rule) == HAIRLINE_DIALOG, label


def test_glass_theme_defines_the_hairline_variable() -> None:
    tokens = (STATIC / "padiem-tokens.css").read_bytes().decode("utf-8", errors="replace")
    assert f"--connector-card-hairline: {MIX};" in tokens


def test_standalone_card_surface_retains_glass_hairline_with_theme_fallback() -> None:
    rules = _rules(STANDALONE_CSS)
    card = [rule for rule in rules
            if rule.media is None
            and rule.selectors == ["#connectorsViewBody .capability-card"]]
    assert len(card) == 1
    assert _normalize(declaration(card[0], "border-color") or "") == _normalize(HAIRLINE)
    assert declaration(card[0], "background") == "var(--card-bg)"


def _mix(rule):
    raw = declaration(rule, "border-color")
    assert raw is not None, "border-color 선언이 없다"
    return raw.replace("!important", "").strip()
