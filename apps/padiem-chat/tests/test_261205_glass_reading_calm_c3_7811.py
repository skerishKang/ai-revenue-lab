"""#7811 C3: the Glass reading-calm sheet keeps its exact declarations.

``padiem-glass-reading.css`` repeats no pure colour/px value three or more
times, so no role token is extracted this round; the four reading-mode surface
tokens stay sheet-owned because ``padiem-glass-portrait.css`` owns the base
values of the same names. The three ``!important`` declarations stay — the
reasons live as comments beside them in the sheet. The baseline digest covers
all 14 selectors and 36 declarations in source order, including the media
blocks, so any value, order or importance change fails here.
"""
from __future__ import annotations

import hashlib
import json

from _support import theme_sheets as sheets

SHEET = "padiem-glass-reading.css"
GLASS = 'html[data-theme="padiem-glass"]'
READING = GLASS + '[data-glass-mode="reading"]'
BASELINE = "bdd910f7034d7069f328f1f031e225a4fc0161306b51c715c2b2a126eae6639a"

KEPT_IMPORTANTS = (
    ("background-color", "rgba(249, 250, 251, .94) !important"),
    ("transform", "none !important"),
    ("transition", "none !important"),
)

# The reading-mode overrides of the portrait/frame surface tokens. They stay
# in the sheet: the Glass block in padiem-tokens.css must not grow a copy.
READING_SURFACE_TOKENS = {
    "--glass-chat-surface": "rgba(246, 248, 250, .96)",
    "--glass-chat-border": "rgba(255, 255, 255, .74)",
    "--glass-card-surface": "rgba(247, 249, 250, .91)",
    "--glass-composer-surface": "rgba(247, 249, 250, .94)",
}


def test_sheet_stays_glass_only_with_the_original_rule_and_declaration_count() -> None:
    rules = sheets.rules(SHEET)
    assert len(rules) == 14
    assert sum(len(rule.decls) for rule in rules) == 36
    for rule in rules:
        assert rule.selector.strip().startswith(GLASS), rule.selector


def test_the_three_kept_importants_keep_their_exact_declarations() -> None:
    found = [
        (decl.prop, decl.value)
        for rule in sheets.rules(SHEET)
        for decl in rule.decls
        if decl.important
    ]
    assert found == list(KEPT_IMPORTANTS)


def test_reading_surface_tokens_stay_sheet_owned_and_out_of_the_glass_block() -> None:
    (owner,) = [
        rule
        for rule in sheets.rules(SHEET)
        if rule.selector.strip() == READING
    ]
    values = {decl.prop: decl.value for decl in owner.decls}
    assert values == READING_SURFACE_TOKENS
    for name in READING_SURFACE_TOKENS:
        assert sheets.token_value("padiem-glass", name) is None, name


def test_every_declaration_still_matches_the_main_baseline_digest() -> None:
    restored = [
        (
            rule.selector.strip(),
            [(decl.prop, decl.value, bool(decl.important)) for decl in rule.decls],
        )
        for rule in sheets.rules(SHEET)
    ]
    encoded = json.dumps(restored, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(encoded.encode("utf-8")).hexdigest() == BASELINE
