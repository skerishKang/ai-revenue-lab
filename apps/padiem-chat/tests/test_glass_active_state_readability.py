"""Active Glass surfaces keep a bright, legible foreground (#8060).

The contract is asserted on parsed CSS rules instead of pinned source text, so
a formatter or a reordered declaration list cannot break it while the painted
result stays the same.
"""
from css_rules import declaration, find_rules_with_selector, rules_for_sheet

SHEET = "padiem-glass-brand-polish.css"
RULES = rules_for_sheet(SHEET)


def _base_rule(selector: str):
    matches = [rule for rule in find_rules_with_selector(RULES, selector) if rule.media is None]
    assert len(matches) == 1, (selector, len(matches))
    return matches[0]


def test_active_chat_keeps_bright_glass_composer_surface() -> None:
    rule = _base_rule('html[data-theme="padiem-glass"] body .app-shell[data-state="chat"] .composer')
    background = declaration(rule, "background")
    assert background is not None and "rgba(255, 255, 255, .94)" in background
    assert background is not None and "var(--glass-composer-surface)" in background
    # #8008 15차: 값만 단정한다. 중요도 캡은 계산값을 바꾸지 않는 구현 detail.
    assert declaration(rule, "color") == "var(--glass-brand-ink)"


def test_active_chat_textarea_stays_transparent_with_dark_foreground() -> None:
    rule = _base_rule(
        'html[data-theme="padiem-glass"] body .app-shell[data-state="chat"] .composer textarea'
    )
    assert declaration(rule, "background") == "transparent"
    assert declaration(rule, "color") == "var(--glass-brand-ink)"
    assert declaration(rule, "caret-color") == "var(--glass-brand-ink)"
    assert "#ffffff" not in " ".join(rule.declarations.values())


def test_glass_error_surface_uses_dark_foreground_on_light_tint() -> None:
    # #7811 C3(261205): 값은 glass 블록 토큰이 갖고(새 시험
    # test_261205_glass_brand_paint_roles_c3_7811.py가 토큰 값을 고정한다),
    # 규칙은 그 토큰을 읽는다.
    rule = _base_rule('html[data-theme="padiem-glass"] body .error-box')
    background = declaration(rule, "background")
    assert background == "var(--glass-error-canvas)"
    assert declaration(rule, "color") == "var(--glass-error-ink)"
    assert (
        declaration(_base_rule('html[data-theme="padiem-glass"] body .error-box strong'), "color")
        == "var(--glass-error-strong-ink)"
    )
    assert (
        declaration(
            _base_rule('html[data-theme="padiem-glass"] body .error-box .retry-button'), "color"
        )
        == "var(--glass-error-retry-ink)"
    )
