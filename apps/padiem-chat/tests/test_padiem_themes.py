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
    # #9646: the one reviewed localStorage use is the background-motion flag:
    # one key declaration and the closed getItem shape the audit pins.
    assert init.count('var GLASS_BG_MOTION_KEY = "padiem.glass.bgMotion";') == 1
    for line in init.splitlines():
        if "localStorage" in line:
            assert "window.localStorage.getItem(GLASS_BG_MOTION_KEY)" in line, line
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
    # #9646: the one reviewed localStorage use is the background-motion flag.
    assert theme_js.count('var GLASS_BG_MOTION_KEY = "padiem.glass.bgMotion";') == 1
    for line in theme_js.splitlines():
        if "localStorage" in line:
            assert (
                "window.localStorage.getItem(GLASS_BG_MOTION_KEY)" in line
                or 'window.localStorage.setItem(GLASS_BG_MOTION_KEY,"on")' in line
                or 'window.localStorage.setItem(GLASS_BG_MOTION_KEY,"off")' in line
            ), line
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
    # #9566: 다섯 테마의 accent 채움이 같은 남색(#2f6f99)으로 통일됐다 —
    # 라이트의 보라 #6557e8은 이 통일에서 걷혔다. 시네마틱의 금색 #efc984는
    # 브랜드 색이 아니라 그대로 둔다.
    for theme in ("light", "dark", "cinematic", "padiem-home", "padiem-glass"):
        assert sheets.token_value(theme, "--accent") == "#2f6f99"
    assert sheets.token_value("cinematic", "--gold") == "#efc984"


def test_no_hardcoded_secrets_or_provider_calls():
    theme_js = sheets.theme_js()
    assert "B14" not in theme_js
    assert "innerHTML" not in theme_js
    assert "eval(" not in theme_js
    # forbidden browser persistence must be absent from static JS, apart from
    # the one reviewed #9646 background-motion key pinned above.
    theme_init = sheets.theme_init_js()
    for forbidden in ["sessionStorage", "indexedDB", "document.cookie",
                      "cookieStore", "serviceWorker", "CacheStorage"]:
        assert forbidden not in theme_js, f"forbidden {forbidden} in theme.js"
        assert forbidden not in theme_init, f"forbidden {forbidden} in theme-init.js"


def test_bright_theme_chat_state_regression():
    legacy = "padiem-themes.css"
    chat = '.app-shell[data-state="chat"]'
    for theme, fill, muted, avatar_shadow in (
        ("light", "#6557e8", "#6f7079", "0 6px 18px rgba(85,70,214,.12)"),
        ("padiem-home", "#1a2230", "#5a6578", "0 6px 18px rgba(26,34,48,.08)"),
    ):
        prefix = f'html[data-theme="{theme}"] {chat}'
        assert sheets.rules_with_selector(legacy, f"{prefix} .composer"), theme
        for selector in (".message-bubble", ".assistant-avatar", ".assistant-content", ".assistant-meta"):
            assert not sheets.rules_with_selector(legacy, f"{prefix} {selector}"), (theme, selector)
        assert sheets.token_value(theme, "--user-bubble-bg") == fill
        assert sheets.token_value(theme, "--user-bubble-text") == "#ffffff"
        assert sheets.token_value(theme, "--editorial-chat-bubble-fill") == "var(--surfaces-message-bubble-fill)"
        assert sheets.token_value(theme, "--editorial-chat-bubble-ink") == "var(--surfaces-message-bubble-ink)"
        assert sheets.token_value(theme, "--editorial-chat-bubble-edge") == "var(--surfaces-message-bubble-edge)"
        assert sheets.token_value(theme, "--muted") == muted
        assert sheets.token_value(theme, "--editorial-chat-meta-ink") == "var(--muted)"
        assert sheets.token_value(theme, "--editorial-chat-avatar-shadow") == avatar_shadow

    editorial = "padiem-editorial.css"
    bubble = sheets.rule_declarations(editorial, f"{chat} .message-bubble")
    assert " ".join(bubble["background"].split()) == (
        "var(--editorial-chat-bubble-fill, linear-gradient(135deg, "
        "var(--editorial-bubble-wash-strong), var(--editorial-bubble-wash)), var(--editorial-bubble-bg))"
    )
    assert bubble["color"] == "var(--editorial-chat-bubble-ink, var(--editorial-bubble-text))"
    assert bubble["border"] == "1px solid var(--editorial-chat-bubble-edge, var(--editorial-bubble-border))"
    assert " ".join(bubble["box-shadow"].split()) == (
        "var(--editorial-chat-bubble-shadow, inset 0 1px 0 var(--editorial-bubble-wash), "
        "0 14px 44px var(--editorial-bubble-shadow))"
    )
    assert bubble["backdrop-filter"] == "var(--editorial-chat-bubble-filter, blur(18px))"
    avatar = sheets.rule_declarations(editorial, '.app-shell:is([data-state="chat"],[data-state="claw"]) .assistant-avatar')
    assert " ".join(avatar["box-shadow"].split()) == (
        "var(--chat-avatar-shadow, inset 0 1px 0 var(--editorial-avatar-hi), "
        "0 0 0 4px var(--editorial-avatar-ring), 0 8px 26px var(--editorial-avatar-shadow))"
    )
    assert sheets.rule_declarations(editorial, f"{chat} .conversation")["--chat-avatar-shadow"] == (
        "var(--editorial-chat-avatar-shadow)"
    )
    assert sheets.rule_declarations("padiem-foundation.css", ".brand-mark,\n.assistant-avatar")["color"] == (
        # #9572 직전 복원: 마크·아바타 공용 블록의 색은 아바타 잉크 토큰을
        # 읽고 없으면 흰 글자를 쓴다. 테마 덮개가 테마별 마크·아바타를 칠한다.
        "var(--chat-avatar-ink, var(--foundation-strong-text))"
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
        # #9555 readability: bright note ink strengthened for AA (painted
        # contrast pinned by test_9555_readability_contrast_browser.py).
        assert sheets.token_value(theme, "--rich-composer-note") == "var(--standalone-subtle-text)", theme
    chat = '.app-shell[data-state="chat"]'
    wrap = sheets.rules_with_selector("padiem-rich.css", f"{chat} .composer-wrap")
    assert any(sheets.decl_map(rule).get("background") == "var(--rich-composer-fade)" for rule in wrap)
    note = sheets.rules_with_selector("padiem-rich.css", f"{chat} .composer-note")
    assert any(sheets.decl_map(rule).get("color") == "var(--rich-composer-note) !important" for rule in note)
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
        '.section-heading-row h2,.sidebar-footer,.sidebar-bottom small,'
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
    workspace = "padiem-cinematic-workspace.css"
    rich = "padiem-rich.css"
    assert sheets.rule_declarations(workspace, ".assistant-content .rich-response")["--rich-answer-ink"] == (
        "var(--conversation-answer-ink)"
    )
    for selector, fallback in (
        (".rich-response", "--rich-text"),
        (".rich-response-heading", "--rich-heading-text"),
        (".rich-response-quote", "--text-veil-haze"),
    ):
        assert sheets.rule_declarations(rich, selector, property_name="color")["color"] == (
            f"var(--rich-answer-ink, var({fallback}))"
        )
    links = sheets.rule_declarations("padiem-surfaces.css", ".assistant-content a,\n.rich-response a,\n.source-card a")
    assert links["color"] == "var(--rich-answer-ink, var(--surfaces-answer-link-text))"
    for selector in (".rich-response-paragraph", ".rich-response-list"):
        assert "color" not in sheets.rule_declarations("rich-response.css", selector)
    assert "color" not in sheets.rule_declarations(rich, ".rich-response-list")
    for selector in (".rich-response", ".answer-action", ".reference-note"):
        assert not sheets.rules_with_selector("padiem-themes.css", selector), selector

    owner = '.app-shell:is([data-state="chat"],[data-state="claw"]) .conversation'
    assert sheets.rule_declarations(workspace, owner) == {
        "--conversation-answer-ink": "var(--surfaces-answer-ink)",
    }
    for sheet, selector in ((workspace, ".answer-action"), ("padiem-editorial.css", ".reference-note")):
        assert sheets.rule_declarations(sheet, selector)["--ws-small-text-ink"] == "var(--conversation-answer-ink)"
    floor = sheets.rules_with_selector(workspace, 'html:not([data-glass-mode]) .answer-action,\n.reference-note,')
    assert len(floor) == 1
    assert sheets.decl_map(floor[0]) == {"color": "var(--ws-small-text-ink, var(--ws-control-muted-text)) !important"}


def test_bright_theme_status_badge_is_readable_in_chat_and_claw():
    # A shared badge rule keeps Claw on the same bright palette as Chat.
    badge = '.app-shell:is([data-state="chat"],[data-state="claw"]) .demo-label'
    assert not sheets.rules_with_selector("padiem-themes.css", ".demo-label")
    base_badge = sheets.rules_with_selector("padiem-editorial.css", ".demo-label")
    assert [rule.selector for rule in base_badge] == [badge]
    assert sheets.decl_map(base_badge[0]) == {
        "padding": "3px 8px 2px",
        "border": "1px solid var(--editorial-status-badge-edge, var(--editorial-chip-edge))",
        "border-radius": "6px",
        "background": "var(--editorial-status-badge-surface, var(--surface-veil-faint))",
        "color": "var(--editorial-status-badge-ink, var(--editorial-faint-text))",
        "font-size": "11px",
        "font-weight": "550",
        "letter-spacing": ".025em",
    }

    token_values = {
        "--editorial-status-badge-surface": ("var(--accent-soft)", "var(--themes-home-glass-wash)"),
        "--editorial-status-badge-edge": ("var(--line)", "var(--themes-home-ink-rule)"),
        "--editorial-status-badge-ink": ("var(--muted)", "var(--muted)"),
    }
    for token, values in token_values.items():
        owners = [
            (rule.selector, decl.value)
            for rule in sheets.rules("padiem-tokens.css")
            for decl in rule.decls if decl.prop == token
        ]
        assert owners == [
            (f'html[data-theme="{theme}"]', value)
            for theme, value in zip(("light", "padiem-home"), values, strict=True)
        ], token
    glass = f'html[data-theme="padiem-glass"] {badge}'
    glass_head = sheets.rules_with_selector("padiem-glass-portrait.css", glass)
    assert glass_head, "missing glass status badge override"
    assert any(decl.prop == "color" and "#78838c" in decl.value
               for rule in glass_head for decl in rule.decls), glass
    assert not sheets.rules_with_selector(
        "padiem-glass-portrait.css",
        'html[data-theme="padiem-glass"] .app-shell[data-state="chat"] .demo-label')
    # The unscoped dark-surface badge stays: dark and cinematic themes still
    # need a near-white badge on their dark background.
    assert sheets.rules_with_selector("padiem-surfaces.css", ".demo-label")

def test_c3_home_answer_ink_and_meta_no_important():
    editorial = "padiem-editorial.css"
    shared = '.app-shell:is([data-state="chat"],[data-state="claw"])'
    assert sheets.rule_declarations(editorial, f"{shared} .assistant-content", property_name="color")["color"] == (
        "var(--chat-content-ink, var(--editorial-assistant-text))"
    )
    assert sheets.rule_declarations(editorial, f"{shared} .assistant-meta")["color"] == (
        "var(--chat-meta-ink, var(--text-veil-haze))"
    )
    chat = sheets.rule_declarations(editorial, '.app-shell[data-state="chat"] .conversation')
    assert chat["--chat-content-ink"] == "var(--surfaces-answer-ink)"
    assert chat["--chat-meta-ink"] == "var(--editorial-chat-meta-ink)"
    assert sheets.token_value("padiem-home", "--themes-answer-ink") == "#1e2a3a"
    assert sheets.token_value("padiem-home", "--surfaces-answer-ink") == "var(--themes-answer-ink)"
    assert sheets.token_value("padiem-home", "--editorial-chat-meta-ink") == "var(--muted)"
