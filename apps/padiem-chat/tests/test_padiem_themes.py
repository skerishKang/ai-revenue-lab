"""#4657-era theme contracts, run against parsed sheet values (#8060 38차).

The raw sheet reads live in ``_support/theme_sheets.py``; these tests receive
the structure audit tool's own parsed rules (selector → declarations),
per-theme token values and the parsed index tag order, and assert on those.
The user-visible copy checks (Light/Dark/… labels) stay as copy contracts on
the helper-provided page text. 의미는 1:1로 유지한다 — 원문 글자 단언은 없다.
"""
from __future__ import annotations

import pytest

from _support import theme_sheets as sheets

VALID_THEMES = ["light", "dark", "cinematic", "padiem-home"]


def test_theme_files_exist():
    # The sheets are still shipped and substantial (parsed rule count).
    assert len(sheets.rules("padiem-themes.css")) > 40
    assert len(sheets.theme_js()) > 500


def test_html_contains_inline_theme_init_and_no_flash():
    # load order from the parsed document: theme-init before the first CSS,
    # themes.css last, theme.js before app.js — and no inline script (CSP).
    resources = sheets.index_resources()
    scripts = sheets.index_scripts()
    links = sheets.index_links()
    assert "theme-init.js" in scripts
    assert "padiem-themes.css" in links
    assert "theme.js" in scripts
    assert resources.index(("script", "theme-init.js")) < resources.index(
        ("link", "styles.css"))
    assert resources.index(("link", "padiem-themes.css")) > resources.index(
        ("link", "padiem-cinematic-workspace.css"))
    inline_scripts = [
        attrs for tag, attrs in sheets.index_tags()
        if tag == "script" and not attrs.get("src")
    ]
    assert inline_scripts == []
    # theme.js before app.js to ensure theme set before app boot
    assert scripts.index("theme.js") < scripts.index("app.js")
    # theme-init must use URL param (policy-compliant, no localStorage) and
    # canonical Glass fallback.
    init = sheets.theme_init_js()
    assert "URLSearchParams" in init
    assert 'get("theme")' in init or "get('theme')" in init
    assert '"padiem-glass"' in init
    assert 's="padiem-glass"' in init or "s='padiem-glass'" in init
    assert "localStorage" not in init
    assert "sessionStorage" not in init


def test_html_theme_picker_enumeration_and_accessibility():
    # picker must expose exactly 4 themes (the picker's own order is layout)
    picks = [
        attrs.get("data-theme-value")
        for _tag, attrs in sheets.index_tags()
        if attrs.get("data-theme-value")
    ]
    assert sorted(picks) == sorted(VALID_THEMES)
    assert any(attrs.get("role") == "group" for _tag, attrs in sheets.index_tags())
    assert any(attrs.get("aria-label") == "테마 선택"
               for _tag, attrs in sheets.index_tags())
    # labels
    html = sheets.page_html()
    assert "Light" in html and "Dark" in html and "Cinematic" in html and "Padiem Home" in html
    # each button carries aria-pressed (hit target is checked by CSS elsewhere)
    assert any(attrs.get("aria-pressed") == "false"
               for _tag, attrs in sheets.index_tags())


def test_theme_js_enumeration_and_persistence():
    theme_js = sheets.theme_js()
    for t in VALID_THEMES:
        assert f'"{t}"' in theme_js, f"theme {t} not in JS"
    # policy-compliant URL persistence (no forbidden storage)
    assert "URLSearchParams" in theme_js
    assert "history.replaceState" in theme_js
    assert "localStorage" not in theme_js
    assert "sessionStorage" not in theme_js
    assert "indexedDB" not in theme_js
    assert "document.cookie" not in theme_js
    assert "prefers-color-scheme" in theme_js
    assert "matchMedia" in theme_js
    assert "getSystemFallback" in theme_js
    assert "getUrlTheme" in theme_js
    # theme switch must not reload
    assert "location.reload" not in theme_js
    assert "innerHTML" not in theme_js
    assert 'setAttribute("data-theme"' in theme_js
    assert "aria-pressed" in theme_js
    assert 'meta[name="color-scheme"]' in theme_js
    assert 'meta[name="theme-color"]' in theme_js


def test_themes_css_extensibility_and_tokens():
    # each theme must define data-theme selector
    for t in VALID_THEMES:
        assert sheets.rules_with_selector("padiem-themes.css",
                                          f'html[data-theme="{t}"]'), f"missing CSS for {t}"
    # #7187 R3 5차: the shared palette moved to padiem-tokens.css (one owner
    # per theme). The theme sheet keeps the surface/component rules only.
    # Token presence is asserted per theme block via parsed token values.
    for token in ["--line", "--input-border-strong", "--focus-ring"]:
        assert sheets.token_value("cinematic", token) is not None, token
    # each theme block in the token sheet carries its own palette.
    for t in VALID_THEMES:
        for token in ("--bg", "--text", "--muted", "--panel", "--sidebar"):
            assert sheets.token_value(t, token) is not None, (t, token)
    # extensibility comment
    themes_text = sheets.sheet("padiem-themes.css")
    assert "NEW_THEME_ADDITION" in themes_text or "new theme" in themes_text.lower()
    # theme picker styles exist
    # #7476-14: the picker rules moved to the consolidated settings sheet.
    assert sheets.rules_with_selector("padiem-settings.css", ".theme-picker")
    assert sheets.rules_with_selector("padiem-settings.css", ".theme-option")
    # ensure 4 distinct background definitions
    assert len(sheets.rules_with_selector("padiem-themes.css", "html[data-theme=")) >= 4
    # mobile overflow fix: topbar must wrap and picker must not force document
    # overflow at 390 — the wrap declaration is a real parsed declaration.
    assert sheets.any_declaration("padiem-themes.css", "flex-wrap", "wrap")
    themes_text = sheets.sheet("padiem-themes.css")
    assert "@media (max-width: 640px)" in themes_text or "@media (max-width: 620px)" in themes_text


def test_theme_switch_does_not_reset_conversation_state():
    # app.js must not listen to theme change and reset state
    # theme.js changes only data-theme, not reloading or clearing messageList
    theme_js = sheets.theme_js()
    assert "padiem:themechange" in theme_js
    # app.js should not contain theme-related reload or messageList clearing
    app_js = sheets.sheet("app.js")
    assert "theme" not in app_js.lower() or "location.reload" not in app_js


def test_padiem_home_distinct_from_light():
    # Padiem Home must not equal Light's background: the token values differ.
    assert sheets.token_value("light", "--bg") == "#f8f8fb"
    assert sheets.token_value("padiem-home", "--bg") == "#e6e9ee"
    assert sheets.token_value("padiem-home", "--bg") != sheets.token_value("light", "--bg")
    # Padiem Home should mention atmospheric/cool gray cues
    assert sheets.rules_with_selector("padiem-themes.css", "padiem-home")


def test_light_preserves_violet_and_cinematic_preserves_blue_gold():
    # Light must use violet #6557e8, Cinematic/Dark must use blue #88c9ff and
    # gold #efc984 — read as each theme block's own token values.
    assert sheets.token_value("light", "--accent") == "#6557e8"
    assert sheets.token_value("cinematic", "--accent") == "#88c9ff"
    assert sheets.token_value("cinematic", "--gold") == "#efc984"


def test_no_hardcoded_secrets_or_provider_calls():
    theme_js = sheets.theme_js()
    assert "B14" not in theme_js
    assert "innerHTML" not in theme_js
    assert "eval(" not in theme_js
    # forbidden browser persistence must be absent from static JS
    theme_init = sheets.theme_init_js()
    for forbidden in ["localStorage", "sessionStorage", "indexedDB", "document.cookie",
                      "cookieStore", "serviceWorker", "CacheStorage"]:
        assert forbidden not in theme_js, f"forbidden {forbidden} in theme.js"
        assert forbidden not in theme_init, f"forbidden {forbidden} in theme-init.js"


def test_bright_theme_chat_state_regression():
    # This class of defect: bright themes showing dark composer/bubble/avatar in
    # chat state. Every bright-theme chat-state override must exist as its own
    # parsed rule.
    for theme in ["light", "padiem-home"]:
        prefix = f'html[data-theme="{theme}"] .app-shell[data-state="chat"]'
        for sel in [".message-bubble", ".assistant-avatar", ".composer"]:
            assert sheets.rules_with_selector("padiem-themes.css",
                                              f"{prefix} {sel}"), f"missing bright chat override {prefix} {sel}"
    # Chat answer text resolves through the original per-theme answer ink,
    # in both the default and explicit chat surfaces.
    bright_answer = 'html:is([data-theme="light"],[data-theme="padiem-home"])'
    for suffix in (
        " .assistant-content",
        ' .app-shell[data-state="chat"] .assistant-content',
    ):
        assert [
            sheets.decl_map(rule)
            for rule in sheets.rules("padiem-themes.css")
            if rule.selector.strip() == bright_answer + suffix
        ] == [{"color": "var(--themes-answer-ink)"}], suffix
    for theme, original_ink in (("light", "#1e1e22"), ("padiem-home", "#1e2a3a")):
        ink_owner = ":root" if theme == "light" else f'html[data-theme="{theme}"]'
        inks = [
            declaration.value
            for rule in sheets.rules("padiem-tokens.css")
            if rule.selector.strip() == ink_owner
            for declaration in rule.decls if declaration.prop == "--themes-answer-ink"
        ]
        assert inks == [original_ink], (theme, inks)
        for suffix in (" .assistant-content",
                       ' .app-shell[data-state="chat"] .assistant-content'):
            assert not any(
                rule.selector.strip() == f'html[data-theme="{theme}"]' + suffix
                for rule in sheets.rules("padiem-themes.css")
            ), (theme, suffix)

    # Shared theme-match retains the old important-free consumer and each
    # theme still resolves its exact original muted-text role.
    common_meta = (
        'html:is([data-theme="light"],[data-theme="padiem-home"]) '
        '.app-shell[data-state="chat"] .assistant-meta'
    )
    meta = [
        rule for rule in sheets.rules("padiem-themes.css")
        if rule.selector.strip() == common_meta
    ]
    assert len(meta) == 1
    assert sheets.decl_map(meta[0]) == {"color": "var(--muted)"}
    for theme, expected in (("light", "#6f7079"), ("padiem-home", "#5a6578")):
        assert sheets.token_value(theme, "--muted") == expected
        assert not sheets.rules_with_selector(
            "padiem-themes.css",
            f'html[data-theme="{theme}"] .app-shell[data-state="chat"] .assistant-meta'
        )

    # #7811 C3: the bright chat-state fade behind the composer and the note
    # colour are no longer override rules. The chat-state base rules in
    # padiem-rich.css read tokens, and each bright theme gives those tokens its
    # own value — so the same defect class is now caught on the token values.
    bright_fade = {
        "light": "linear-gradient(to bottom, transparent, var(--bg) 28%, var(--bg))",
        "padiem-home": ("linear-gradient(to bottom, transparent, "
                        "rgba(230,233,238,.84) 32%, var(--bg) 78%)"),
    }
    for theme, fade in bright_fade.items():
        assert sheets.token_value(theme, "--rich-composer-fade") == fade, theme
        assert sheets.token_value(theme, "--rich-composer-note") == "var(--muted)", theme
    chat = '.app-shell[data-state="chat"]'
    wrap = sheets.rules_with_selector("padiem-rich.css", f"{chat} .composer-wrap")
    assert any(sheets.decl_map(rule).get("background") == "var(--rich-composer-fade)" for rule in wrap)
    note = sheets.rules_with_selector("padiem-rich.css", f"{chat} .composer-note")
    assert any(sheets.decl_map(rule).get("color") == "var(--rich-composer-note) !important" for rule in note)
    assert sheets.rules_with_selector(
        "padiem-themes.css",
        'html[data-theme="light"] .app-shell[data-state="chat"] .message-bubble')
    assert sheets.rules_with_selector(
        "padiem-themes.css",
        'html[data-theme="padiem-home"] .app-shell[data-state="chat"] .message-bubble')
    # Chat uses a bright composer, not the dark cinematic one.
    assert sheets.rules_with_selector(
        "padiem-themes.css",
        'html[data-theme="light"] .app-shell[data-state="chat"] .composer')
    # Dark keeps its stronger theme-specific note. Cinematic now reads the
    # historical .72 white ink from a role assigned to both dark/cinematic.
    dark = [
        rule for rule in sheets.rules("padiem-dark-contrast.css")
        if 'html[data-theme="dark"]' in rule.selector and "color" in sheets.decl_map(rule)
        and ".composer-note" in rule.selector
    ]
    assert len(dark) == 1
    assert " ".join(dark[0].selector.split()) == (
        'html[data-theme="dark"] body .app-shell :is(.recent-section h2,'
        '.section-heading-row h2,.sidebar-footer,.sidebar-bottom small,.eyebrow,'
        '.assistant-meta,.empty-copy,.composer-note)')
    # #7811 C3: the dark note colour now lives in a dark-only role token, so
    # the bright themes cannot pick it up. The rule still reads it with the
    # flag that outranks the shared role consumer, and the token keeps the
    # exact pre-move value and exists in the dark block only.
    assert sheets.decl_map(dark[0]) == {
        "color": "var(--dark-contrast-sidebar-footer-base-ink) !important"}
    assert sheets.token_value("dark", "--dark-contrast-sidebar-footer-base-ink") == "#bdcdda"
    assert sheets.token_value("light", "--dark-contrast-sidebar-footer-base-ink") is None
    assert sheets.token_value("padiem-home", "--dark-contrast-sidebar-footer-base-ink") is None
    notes = [
        rule for rule in sheets.rules_with_selector("accessibility-polish.css", ".composer-note")
        if "html:root" in rule.selector and "color" in sheets.decl_map(rule)
    ]
    assert len(notes) == 1
    # First-use light surfaces must beat the global muted-text important rule.
    assert sheets.decl_map(notes[0])["color"] == "var(--c3-small-copy-ink) !important"
    palette = [
        rule for rule in sheets.rules("accessibility-polish.css")
        if rule.selector.strip() == 'html:is([data-theme="dark"], [data-theme="cinematic"])'
        and "--c3-small-copy-ink" in sheets.decl_map(rule)
    ]
    assert len(palette) == 1
    assert sheets.decl_map(palette[0])["--c3-small-copy-ink"] == "rgba(255, 255, 255, .72)"
    for theme in ("dark", "cinematic"):
        assert not sheets.rules_with_selector(
            "padiem-themes.css", f'html[data-theme="{theme}"] .composer-note'), theme


def test_bright_theme_assistant_answer_subtree_contrast():
    # Regression for the SECOND-CENTRAL-VERDICT defect class: the descendant
    # .rich-response (and answer-action / reference-note) inherited the
    # surface's !important near-white colour, so the actual paragraph and
    # button text stayed near-white on LIGHT and PADIEM_HOME. The fix lives in
    # the bright shared-state block and uses descendant selectors with
    # !important so the surface !important rule loses on specificity.
    bright_tokens = {"light": "#1e1e22", "padiem-home": "#1e2a3a"}
    subtree = [
        ".assistant-content .rich-response",
        ".assistant-content .rich-response .rich-response-paragraph",
        ".assistant-content .rich-response .rich-response-heading",
        ".assistant-content .rich-response .rich-response-list",
        ".assistant-content .rich-response .rich-response-quote",
        ".answer-action",
        ".reference-note",
    ]
    prefix = (
        'html:is([data-theme="light"],[data-theme="padiem-home"]) '
        '.app-shell:is([data-state="chat"],[data-state="claw"])'
    )
    # Exactly one themed important consumer, with the same specificity as
    # both previous theme-specific selectors.
    winning = sheets.rules_with_selector(
        "padiem-themes.css", f"{prefix} {subtree[0]}")
    assert len(winning) == 1
    decls = sheets.decl_map(winning[0])
    assert decls == {"color": "var(--themes-answer-ink) !important"}
    for sel in subtree:
        matches = sheets.rules_with_selector("padiem-themes.css", f"{prefix} {sel}")
        assert len(matches) == 1, (sel, len(matches))
    for theme, token in bright_tokens.items():
        # Redundant per-theme paint overrides must not return.
        old_prefix = (
            f'html[data-theme="{theme}"] '
            '.app-shell:is([data-state="chat"],[data-state="claw"])'
        )
        for sel in subtree:
            assert not sheets.rules_with_selector(
                "padiem-themes.css", f"{old_prefix} {sel}"), (theme, sel)
        # The exact old five-theme palette is still tested at token ownership.
        owner = ":root" if theme == "light" else f'html[data-theme="{theme}"]'
        token_values = [
            decl.value
            for rule in sheets.rules_with_selector("padiem-tokens.css", owner)
            for decl in rule.decls if decl.prop == "--themes-answer-ink"
        ]
        assert token_values == [token], (theme, token, token_values)
    # Dark and cinematic must NOT have these descendant overrides — their dark
    # rules remain untouched so they stay visually unchanged.
    for theme in ["dark", "cinematic"]:
        forbidden = (f'html[data-theme="{theme}"] .app-shell[data-state="chat"] '
                     f'.assistant-content .rich-response')
        assert not sheets.rules_with_selector("padiem-themes.css", forbidden), theme


def test_bright_theme_status_badge_is_readable_in_chat_and_claw():
    # Status badge: the runtime status badge (.demo-label) carried near-white
    # text on a bright page in the Claw shell. The same rule now covers both
    # product states, and the dark/cinematic surfaces keep their near-white
    # badge on their dark background.
    for theme in ["light", "padiem-home"]:
        selector = (
            f'html[data-theme="{theme}"] '
            '.app-shell:is([data-state="chat"],[data-state="claw"]) .demo-label'
        )
        head = sheets.rules_with_selector("padiem-themes.css", selector)
        assert head, f"missing bright status badge override {selector}"
        decls = [decl for rule in head for decl in rule.decls]
        assert any(decl.prop == "color" for decl in decls), selector
        # The Chat-only selector was the source of the defect.
        chat_only = f'html[data-theme="{theme}"] .app-shell[data-state="chat"] .demo-label'
        assert not sheets.rules_with_selector("padiem-themes.css", chat_only), chat_only
    glass = (
        'html[data-theme="padiem-glass"] '
        '.app-shell:is([data-state="chat"],[data-state="claw"]) .demo-label'
    )
    glass_head = sheets.rules_with_selector("padiem-glass-portrait.css", glass)
    assert glass_head, "missing glass status badge override"
    assert any(decl.prop == "color" and "#78838c" in decl.value
               for rule in glass_head for decl in rule.decls), glass
    assert not sheets.rules_with_selector(
        "padiem-glass-portrait.css",
        'html[data-theme="padiem-glass"] .app-shell[data-state="chat"] .demo-label')
    # The shared editorial badge shape covers both product states.
    assert sheets.rules_with_selector(
        "padiem-editorial.css",
        '.app-shell:is([data-state="chat"],[data-state="claw"]) .demo-label')
    assert not sheets.rules_with_selector(
        "padiem-editorial.css", '.app-shell[data-state="chat"] .demo-label')
    # The unscoped dark-surface badge stays: dark and cinematic themes still
    # need a near-white badge on their dark background.
    assert sheets.rules_with_selector("padiem-surfaces.css", ".demo-label")

def test_c3_home_answer_and_demo_label_no_important():
    """These theme-qualified rules outrank the later generic base owners."""
    wanted = {
        'html[data-theme="padiem-home"] .app-shell:is([data-state="chat"],[data-state="claw"]) .demo-label': {
            'background': 'var(--themes-home-glass-wash)',
            'border-color': 'var(--themes-home-ink-rule)',
            'color': 'var(--muted)',
        },
    }
    actual = {
        rule.selector: sheets.decl_map(rule)
        for rule in sheets.rules('padiem-themes.css')
        if rule.selector in wanted
    }
    assert actual == wanted
    assert all('!important' not in value for props in actual.values() for value in props.values())
    # The chat answer uses the exact former home ink through its role token.
    shared_answer = (
        'html:is([data-theme="light"],[data-theme="padiem-home"]) '
        '.app-shell[data-state="chat"] .assistant-content'
    )
    assert [
        sheets.decl_map(rule) for rule in sheets.rules("padiem-themes.css")
        if rule.selector.strip() == shared_answer
    ] == [{"color": "var(--themes-answer-ink)"}]
    assert sheets.token_value("padiem-home", "--themes-answer-ink") == "#1e2a3a"
    meta = sheets.rules_with_selector(
        "padiem-themes.css",
        'html:is([data-theme="light"],[data-theme="padiem-home"]) '
        '.app-shell[data-state="chat"] .assistant-meta'
    )
    assert len(meta) == 1
    assert sheets.decl_map(meta[0]) == {"color": "var(--muted)"}
