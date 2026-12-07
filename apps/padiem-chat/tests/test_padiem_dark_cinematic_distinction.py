"""#1273 — Dark and Cinematic must be visually distinct at first glance.

Dark is a flat neutral-charcoal utility mode; Cinematic owns the filmic
atmosphere (deep blue-black canvas, radial haze, glass depth, blue/gold glow).
These tests lock the token-level divergence so a future palette edit cannot
silently re-converge the two themes.
"""

from __future__ import annotations

import re

from css_rules import parse_rules

# #8060: sheet reads live in the _support accessor. The assertions below stay
# unchanged: parsed token values, computed luma and source-structure ownership.
from _support import claw_static

THEMES_CSS = claw_static.sheet("padiem-themes.css")
SETTINGS_CSS = claw_static.sheet("padiem-settings.css")  # #7476-14
# #7187 R3 3차: --card-border moved to the token sheet (one owner per theme).
TOKENS_CSS = claw_static.sheet("padiem-tokens.css")
POLISH_CSS = claw_static.sheet("padiem-bright-readability.css")
THEME_JS = claw_static.sheet("theme.js")
THEME_INIT_JS = claw_static.sheet("theme-init.js")

FILMIC_TOKENS = (
    "--film-blue-glow",
    "--film-gold-glow",
    "--film-edge",
    "--film-vignette",
    "--film-grain",
)

SHARED_SURFACE_TOKENS = (
    "--bg",
    "--page-bg",
    "--panel",
    "--sidebar",
    "--card-bg",
    "--card-border",
    "--composer-bg",
    "--composer-border",
)


def _token_block(theme: str) -> str:
    # #7187 R3 5차: the theme palette (surfaces, semantic colours, shadows,
    # radii, typography) lives in padiem-tokens.css; the theme sheet keeps the
    # theme's surface/component rules.
    start = TOKENS_CSS.index(f'html[data-theme="{theme}"] {{')
    end = TOKENS_CSS.index("\n}", start)
    return TOKENS_CSS[start:end]


def _rule_section(theme: str) -> str:
    other = "cinematic" if theme == "dark" else "dark"
    start = THEMES_CSS.index(f'html[data-theme="{theme}"]')
    try:
        end = THEMES_CSS.index(f'html[data-theme="{other}"]', start + len(f'html[data-theme="{theme}"]'))
    except ValueError:
        end = len(THEMES_CSS)
    return THEMES_CSS[start:end]


def _token(block: str, name: str) -> str:
    m = re.search(re.escape(name) + r"\s*:\s*([^;]+);", block)
    assert m, f"missing token {name}"
    return m.group(1).strip()


def _hex_rgb(value: str) -> tuple[int, int, int]:
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", value)
    assert m, f"expected 6-digit hex token, got {value!r}"
    h = m.group(1).lower()
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _luma(rgb: tuple[int, int, int]) -> float:
    r, g, b = rgb
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_dark_and_cinematic_background_tokens_differ_meaningfully():
    dark = _token_block("dark")
    cin = _token_block("cinematic")
    dark_rgb = _hex_rgb(_token(dark, "--bg"))
    cin_rgb = _hex_rgb(_token(cin, "--bg"))
    assert _token(dark, "--bg") != _token(cin, "--bg")
    assert _token(dark, "--page-bg") != _token(cin, "--page-bg")
    # #7187 R3 5차: the token sheet now carries the value that actually applied.
    # dark's canvas is #10151c (padiem-dark-contrast.css used to override the
    # theme sheet's #131417), so the distinction is measured on the real values:
    # Dark stays a lighter charcoal, Cinematic a near-black filmic canvas.
    assert _luma(dark_rgb) - _luma(cin_rgb) >= 12
    assert _luma(dark_rgb) >= 15
    assert _luma(cin_rgb) <= 10


def test_dark_and_cinematic_surface_tokens_differ():
    dark = _token_block("dark")
    cin = _token_block("cinematic")
    for token in SHARED_SURFACE_TOKENS:
        assert _token(dark, token) != _token(cin, token), f"{token} must not be shared"
    # Dark surfaces are flat opaque solids.
    for token in ("--panel", "--sidebar", "--card-bg", "--composer-bg", "--user-bubble-bg"):
        assert _token(dark, token).startswith("#"), f"dark {token} must be a flat solid"
    # Cinematic surfaces are translucent glass.
    for token in ("--panel", "--sidebar", "--card-bg", "--composer-bg"):
        assert _token(cin, token).startswith("rgba("), f"cinematic {token} must be translucent glass"


def test_cinematic_defines_filmic_tokens_absent_from_dark():
    dark = _token_block("dark")
    cin = _token_block("cinematic")
    for token in FILMIC_TOKENS:
        assert token in cin, f"cinematic missing filmic token {token}"
        assert token not in dark, f"dark must not share filmic token {token}"
        if token == "--film-vignette":
            assert _token(cin, "--themes-c3-body-before-shadow") == "var(--film-vignette)"
            assert "box-shadow: var(--themes-c3-body-before-shadow)" in THEMES_CSS
        elif token == "--film-grain":
            assert _token(cin, "--themes-c3-body-grain-opacity") == "var(--film-grain)"
            assert "opacity: var(--themes-c3-body-grain-opacity)" in THEMES_CSS
        else:
            assert f"var({token})" in THEMES_CSS, f"{token} must be consumed by cinematic rules"


def test_dark_canvas_is_flat_utility_without_atmosphere():
    dark_rules = _rule_section("dark")
    assert "radial-gradient" not in dark_rules
    assert "blur(" not in dark_rules
    assert "backdrop-filter: none" in dark_rules
    assert "box-shadow: none" in dark_rules
    assert "text-shadow: none" in dark_rules


def test_cinematic_canvas_is_atmospheric_filmic():
    cin_rules = _rule_section("cinematic")
    cin_tokens = _token_block("cinematic")
    dark_tokens = _token_block("dark")
    canvas = _token(cin_tokens, "--themes-c3-page-background")
    haze = _token(cin_tokens, "--themes-c3-body-before-surface")
    assert "radial-gradient" in canvas
    assert "radial-gradient" in haze
    assert "rgba(108,190,255,.28)" in canvas
    assert "rgba(239,201,132,.20)" in canvas
    assert "rgba(136,201,255,.08)" in haze
    assert _token(dark_tokens, "--themes-c3-page-background") == "#10151c"
    assert "radial-gradient" not in _token(dark_tokens, "--themes-c3-page-background")
    assert "backdrop-filter: blur(" in cin_rules
    assert _token(cin_tokens, "--themes-c3-body-before-shadow") == "var(--film-vignette)"
    assert _token(cin_tokens, "--themes-c3-body-grain-opacity") == "var(--film-grain)"
    assert "var(--film-edge)" in cin_rules
    assert "var(--film-blue-glow)" in cin_rules


def test_cinematic_atmosphere_is_absorbed_into_theme_owner_only():
    # The exact atmospheric colours remain in the theme-owned palette and
    # the shared backdrop consumer, never in the readability override sheet.
    assert 'html[data-theme="cinematic"] body {' not in POLISH_CSS
    assert 'html[data-theme="cinematic"] body::before {' not in POLISH_CSS
    assert 'html[data-theme="cinematic"] body {' not in THEMES_CSS
    assert 'html[data-theme="cinematic"] body::before {' not in THEMES_CSS
    assert "var(--themes-c3-page-background)" in THEMES_CSS
    assert "var(--themes-c3-body-before-surface)" in THEMES_CSS
    tokens = _token_block("cinematic")
    assert "rgba(108,190,255,.28)" in _token(tokens, "--themes-c3-page-background")
    assert "rgba(239,201,132,.20)" in _token(tokens, "--themes-c3-page-background")
    assert "rgba(136,201,255,.08)" in _token(tokens, "--themes-c3-body-before-surface")
    assert _token(tokens, "--themes-c3-body-before-shadow") == "var(--film-vignette)"
    assert 'html[data-theme="dark"] body {' not in POLISH_CSS
    assert 'html[data-theme="dark"] .composer {' not in POLISH_CSS


def test_settings_theme_controls_differ_between_dark_and_cinematic():
    # #7811 C6: the old data-theme selected-chip overrides never painted —
    # the ID-specificity .settings-choice rule won in every theme. Those dead
    # blocks are gone, so this test now pins the rule that actually paints and
    # the exact dark/cinematic role values it resolves to. The assertion is
    # narrower in source location and no weaker: a leaked, changed or missing
    # role still fails it.
    selected = [
        rule for rule in parse_rules(SETTINGS_CSS)
        if '#settingsDialog .settings-choice[aria-pressed="true"]' in rule.selectors
    ]
    assert len(selected) == 1
    declared = selected[0].declarations
    assert declared["background"] == "var(--accent-soft)"
    assert declared["border-color"] == "var(--accent-strong)"
    assert declared["box-shadow"] == "inset 0 0 0 1px var(--accent-strong)"
    assert declared["color"] == "var(--accent-strong)"
    assert "!important" not in " ".join(declared.values())

    # #9566: 다섯 테마 accent 통일로 dark·cinematic의 선택 칩도 같은 공용 값을
    # 읽는다 — 채움 #2f6f99, 그 위 글자는 어두운 판용 밝은 톤 #79bce7(두 테마가
    # 같은 값), 눌림 바탕은 공용 rgba(121,188,231,.16). 두 어두운 테마의 구별은
    # accent가 아니라 표면·배경 토큰이 담당한다.
    dark = _token_block("dark")
    cinematic = _token_block("cinematic")
    for block in (dark, cinematic):
        assert _token(block, "--accent") == "#2f6f99"
        assert _token(block, "--accent-soft") == "rgba(121, 188, 231, .16)"
        assert _token(block, "--accent-strong") == "#79bce7"
    assert _token(dark, "--accent-strong") == _token(cinematic, "--accent-strong")
    for theme in ("light", "padiem-home", "padiem-glass"):
        assert _token(_token_block(theme), "--accent-strong") == "#26587e"
    for theme in ("dark", "cinematic"):
        assert f'html[data-theme="{theme}"] .theme-option[aria-pressed="true"]' not in SETTINGS_CSS


def test_theme_color_meta_map_matches_updated_backgrounds():
    # #7187 R3 5차: the token sheet now carries the applied dark --bg
    # (#10151c, the value the old dark-contrast override used). The meta
    # theme-color map has always kept the pre-contrast base (#131417); that is
    # existing browser-chrome behavior, not a page pixel, so the migration
    # keeps it pinned instead of silently changing it.
    dark_meta = "#131417"
    light_bg = _token(_token_block("light"), "--bg")
    cin_bg = _token(_token_block("cinematic"), "--bg")
    home_bg = _token(_token_block("padiem-home"), "--bg")
    assert f'light:"{light_bg}"' in THEME_JS
    assert f'dark:"{dark_meta}"' in THEME_JS
    assert f'cinematic:"{cin_bg}"' in THEME_JS
    assert f'"padiem-home":"{home_bg}"' in THEME_JS
    assert f'light:"{light_bg}"' in THEME_INIT_JS
    assert f'dark:"{dark_meta}"' in THEME_INIT_JS
    assert f'cinematic:"{cin_bg}"' in THEME_INIT_JS
