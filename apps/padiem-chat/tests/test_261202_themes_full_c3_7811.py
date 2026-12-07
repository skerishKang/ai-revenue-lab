"""C3 theme-rule consolidation: exact values, matches and source ownership.

These contracts prevent a removed override from returning or an original
theme-specific colour, glow, or priority from silently drifting.
"""
from __future__ import annotations

from _support import theme_sheets as sheets

SHEET = "padiem-themes.css"
TOKENS = "padiem-tokens.css"


def declarations(selector: str, sheet: str = SHEET) -> dict[str, str]:
    rules = [
        rule for rule in sheets.rules(sheet)
        if rule.selector.strip() == selector
    ]
    assert len(rules) == 1, (sheet, selector, len(rules))
    return sheets.decl_map(rules[0])


def role_value(owner: str, token: str) -> str:
    found = [
        sheets.decl_map(rule)[token]
        for rule in sheets.rules(TOKENS)
        if rule.selector.strip() == owner and token in sheets.decl_map(rule)
    ]
    assert len(found) == 1, (owner, token, found)
    return found[0]


def test_color_scheme_groups_preserve_four_exact_theme_values() -> None:
    light = 'html:is([data-theme="light"],[data-theme="padiem-home"])'
    dark = 'html:is([data-theme="dark"],[data-theme="cinematic"])'
    assert declarations(light) == {"color-scheme": "light"}
    assert declarations(dark) == {"color-scheme": "dark"}
    for theme in ("light", "dark", "cinematic", "padiem-home"):
        assert not any(
            "color-scheme" in sheets.decl_map(rule)
            for rule in sheets.rules(SHEET)
            if rule.selector.strip() == f'html[data-theme="{theme}"]'
        )


def test_original_empty_copy_inks_resolve_only_from_four_theme_roles() -> None:
    role = "--themes-c3-empty-copy-ink"
    consumer = (
        'html:is([data-theme="light"],[data-theme="dark"],'
        '[data-theme="cinematic"],[data-theme="padiem-home"]) .empty-copy'
    )
    assert declarations(consumer) == {"color": f"var({role})"}
    expected = (
        (":root", "var(--muted)"),
        ('html[data-theme="dark"]', "rgba(255,255,255,.60)"),
        ('html[data-theme="cinematic"]', "rgba(255,255,255,.66)"),
        ('html[data-theme="padiem-home"]', "#5a6578"),
    )
    for owner, ink in expected:
        assert role_value(owner, role) == ink
    assert sheets.token_value("light", "--muted") == "#6f7079"
    assert sheets.token_value("padiem-home", "--muted") == "#5a6578"
    for theme in ("light", "dark", "cinematic", "padiem-home"):
        assert not sheets.rules_with_selector(
            SHEET, f'html[data-theme="{theme}"] .empty-copy'
        )


def test_eyebrow_glow_and_background_preserve_original_paint() -> None:
    role = "--themes-c3-eyebrow-glow"
    selector = (
        'html:is([data-theme="light"],[data-theme="dark"],'
        '[data-theme="cinematic"],[data-theme="padiem-home"]) .eyebrow::before'
    )
    # #9566: 머리표 점 색은 다섯 테마 공용 accent(남색 계열로 값 통일).
    assert declarations(selector) == {
        "background": "var(--accent)",
        "box-shadow": f"var({role})",
    }
    expected = (
        (":root", "none"),
        ('html[data-theme="cinematic"]', "0 0 14px rgba(136,201,255,.6)"),
        ('html[data-theme="padiem-home"]', "0 0 10px rgba(58,123,213,.32)"),
    )
    for owner, value in expected:
        assert role_value(owner, role) == value
    assert sheets.token_value("dark", role) is None
    for theme in ("light", "dark", "cinematic", "padiem-home"):
        assert not sheets.rules_with_selector(
            SHEET, f'html[data-theme="{theme}"] .eyebrow::before'
        )


def test_dark_and_cinematic_brand_ink_keeps_exact_original_palette() -> None:
    role = "--themes-c3-brand-ink"
    selector = 'html:is([data-theme="dark"],[data-theme="cinematic"]) .brand'
    assert declarations(selector) == {
        "color": f"var({role})",
        "letter-spacing": "-.02em",
        "white-space": "nowrap",
    }
    assert role_value('html[data-theme="dark"]', role) == "#f4f5f6"
    assert role_value('html[data-theme="cinematic"]', role) == "#fff"
    for theme in ("dark", "cinematic"):
        assert not any(
            rule.selector.strip() == f'html[data-theme="{theme}"] .brand'
            for rule in sheets.rules(SHEET)
        )


def test_bright_eyebrow_and_chat_targets_share_original_roles() -> None:
    # #9566: 네 테마 머리표 글자가 한 규칙으로 모였다(공용 accent 강조 글자).
    bright = ('html:is([data-theme="light"],[data-theme="dark"],'
              '[data-theme="cinematic"],[data-theme="padiem-home"])')
    assert declarations(bright + ' .eyebrow') == {
        "color": "var(--accent-strong)",
        "letter-spacing": ".14em",
    }
    assert not sheets.rules_with_selector(SHEET, ".assistant-meta")
    assert not sheets.rules_with_selector(SHEET, ".assistant-message::before")
    editorial = "padiem-editorial.css"
    shared = '.app-shell:is([data-state="chat"],[data-state="claw"])'
    stripe = declarations(f"{shared} .assistant-message::before", editorial)["background"]
    assert " ".join(stripe.split()) == (
        "var(--chat-message-stripe, linear-gradient(to bottom, var(--editorial-line-accent), "
        "var(--editorial-meta-edge), transparent))"
    )
    chat = declarations('.app-shell[data-state="chat"] .conversation', editorial)
    assert chat["--chat-message-stripe"] == "var(--editorial-chat-message-stripe)"
    assert chat["--chat-meta-ink"] == "var(--editorial-chat-meta-ink)"
    assert declarations(f"{shared} .assistant-meta", editorial)["color"] == "var(--chat-meta-ink, var(--text-veil-haze))"
    for theme in ("light", "padiem-home"):
        assert sheets.token_value(theme, "--editorial-chat-message-stripe") == "var(--themes-message-stripe)"
        assert sheets.token_value(theme, "--editorial-chat-meta-ink") == "var(--muted)"
    assert role_value(":root", "--themes-message-stripe") == (
        "linear-gradient(to bottom, rgba(101,87,232,.18), rgba(0,0,0,.04), transparent)"
    )
    # #9566: 로고 마크는 공통 브랜드 규칙으로 통일되어 이 ::after 끔 규칙은
    # 아바타만 남는다(마크의 ::after 광� wireType은 다섯 테마에서 같이 켜진다).
    assert declarations(
        'html:is([data-theme="light"],[data-theme="dark"]) .assistant-avatar::after'
    ) == {"display": "none"}
    for theme in ("light", "padiem-home"):
        assert not sheets.rules_with_selector(
            SHEET, f'html[data-theme="{theme}"] .app-shell[data-state="chat"] .assistant-meta'
        )
        assert not sheets.rules_with_selector(
            SHEET, f'html[data-theme="{theme}"] .app-shell[data-state="chat"] .assistant-message::before'
        )
    assert sheets.token_value("light", "--themes-message-stripe") is None
    assert sheets.token_value("padiem-home", "--themes-message-stripe") == (
        "linear-gradient(to bottom, rgba(26,34,48,.12), rgba(26,34,48,.04), transparent)"
    )


def test_light_refinement_layers_are_one_final_winning_rule_each() -> None:
    exact = {
        'html[data-theme="light"] .sidebar': {
            "background": "linear-gradient(180deg, #f1f1f5 0%, #ececf1 100%)",
            "border-right": "1px solid var(--line)",
            "border-right-color": "#e0e0e6",
            "box-shadow": "none",
            "backdrop-filter": "none",
        },
        'html[data-theme="light"] .empty-state h1': {
            "color": "var(--text)",
            "text-shadow": "none",
            "letter-spacing": "-.03em",
        },
        'html[data-theme="light"] .starter-icon': {
            "color": "#6b6b7a",
            "background": "linear-gradient(180deg, #f3f2f8, #eceaf6)",
            "border": "1px solid rgba(101,87,232,.10)",
        },
    }
    for selector, expected in exact.items():
        assert declarations(selector) == expected


def test_only_the_sidebar_override_still_needs_important():
    assert [
        (rule.selector, decl.prop, decl.value)
        for rule in sheets.rules(SHEET)
        for decl in rule.decls if decl.important
    ] == [('html[data-theme="light"] .sidebar .history-empty', "color", "var(--text) !important")]
    workspace = "padiem-cinematic-workspace.css"
    floor = sheets.rules_with_selector(workspace, 'html:not([data-glass-mode]) .answer-action,\n.reference-note,')
    assert len(floor) == 1
    assert sheets.decl_map(floor[0]) == {"color": "var(--ws-small-text-ink, var(--ws-control-muted-text)) !important"}
    assert role_value(":root", "--ws-control-muted-text") == "rgba(255, 255, 255, .52)"
    assert role_value(":root", "--themes-answer-ink") == "#1e1e22"
    assert role_value('html[data-theme="padiem-home"]', "--themes-answer-ink") == "#1e2a3a"


def test_c3_body_backgrounds_retain_all_original_theme_values() -> None:
    expected = {'light': 'var(--bg)',
 'dark': '#10151c',
 'cinematic': 'radial-gradient(circle at 76% 22%, rgba(108,190,255,.28), transparent 24%),\n'
              '    radial-gradient(circle at 14% 78%, rgba(239,201,132,.20), transparent '
              '27%),\n'
              '    radial-gradient(circle at 58% 44%, rgba(225,241,255,.075), transparent '
              '30%),\n'
              '    linear-gradient(135deg, #050810 0%, #0a101c 46%, #030509 100%)',
 'padiem-home': 'radial-gradient(circle at 64% 46%, rgba(90,160,230,.14), transparent 24%),\n'
                '    radial-gradient(circle at 40% 52%, rgba(201,168,92,.09), transparent '
                '26%),\n'
                '    radial-gradient(circle at 72% 38%, rgba(90,160,230,.08), transparent '
                '30%),\n'
                '    radial-gradient(circle at 28% 62%, rgba(201,168,92,.05), transparent '
                '34%),\n'
                '    linear-gradient(135deg, #d2d8e4 0%, #e0e5ec 26%, #eef1f4 52%, #d5dbe6 '
                '100%)'}
    shared='html:is([data-theme="light"],[data-theme="dark"],[data-theme="cinematic"],[data-theme="padiem-home"]) body'
    assert declarations(shared)=={"background":"var(--themes-c3-page-background)"}
    brightness='html:is([data-theme="light"],[data-theme="dark"],[data-theme="padiem-home"]) body'
    assert declarations(brightness)=={"color":"var(--text)"}
    for theme,background in expected.items():
        owner=":root" if theme=="light" else f'html[data-theme="{theme}"]'
        assert role_value(owner,"--themes-c3-page-background")==background,(theme,background)
        assert not any(
            r.selector.strip()==f'html[data-theme="{theme}"] body'
            for r in sheets.rules(SHEET)
        )


def test_c3_film_and_home_vignette_roles_preserve_all_original_values() -> None:
    expected = {'dark': {'box-shadow': 'none', 'background': 'none'},
 'cinematic': {'box-shadow': 'var(--film-vignette)',
               'background': 'linear-gradient(180deg, rgba(4,8,14,.10), rgba(0,0,0,.01) 42%, '
                             'rgba(0,0,0,.44)),\n'
                             '    radial-gradient(circle at 80% 30%, rgba(136,201,255,.08), '
                             'transparent 34%),\n'
                             '    radial-gradient(circle at 18% 70%, rgba(239,201,132,.06), '
                             'transparent 36%)'},
 'padiem-home': {'box-shadow': 'inset 0 0 180px 60px rgba(26,34,48,.06)',
                 'background': 'linear-gradient(180deg, rgba(255,255,255,.22), transparent '
                               '42%, rgba(26,34,48,.04)),\n'
                               '    radial-gradient(circle at 18% 50%, rgba(90,160,230,.06), '
                               'transparent 36%)'}}
    shared='html:is([data-theme="dark"],[data-theme="cinematic"],[data-theme="padiem-home"]) body::before'
    assert declarations(shared)=={
        "background":"var(--themes-c3-body-before-surface)",
        "box-shadow":"var(--themes-c3-body-before-shadow)",
    }
    for theme,old_values in expected.items():
        owner=f'html[data-theme="{theme}"]'
        assert role_value(owner,"--themes-c3-body-before-surface")==old_values["background"]
        assert role_value(owner,"--themes-c3-body-before-shadow")==old_values["box-shadow"]
        assert not any(
            r.selector.strip()==f'html[data-theme="{theme}"] body::before'
            for r in sheets.rules(SHEET)
        )


def test_c3_film_grain_retains_exact_opacity_and_home_texture() -> None:
    expected = {'dark': {'opacity': '.03'},
 'cinematic': {'opacity': 'var(--film-grain)'},
 'padiem-home': {'opacity': '.10',
                 'background-image': 'linear-gradient(var(--themes-home-ink-wash) 1px, transparent '
                                     '1px),\n'
                                     '    linear-gradient(90deg, rgba(26,34,48,.04) 1px, '
                                     'transparent 1px)',
                 'background-size': '72px 72px, 72px 72px'}}
    common='html:is([data-theme="dark"],[data-theme="cinematic"],[data-theme="padiem-home"]) body::after'
    assert declarations(common)=={"opacity":"var(--themes-c3-body-grain-opacity)"}
    home=declarations('html[data-theme="padiem-home"] body::after')
    assert home=={
        "background-image":expected["padiem-home"]["background-image"],
        "background-size":expected["padiem-home"]["background-size"],
    }
    for theme,old_values in expected.items():
        owner=f'html[data-theme="{theme}"]'
        assert role_value(owner,"--themes-c3-body-grain-opacity")==old_values["opacity"]
    for theme in ("dark","cinematic"):
        assert not any(
            r.selector.strip()==f'html[data-theme="{theme}"] body::after'
            for r in sheets.rules(SHEET)
        )


def test_c3_answer_body_keeps_original_two_bright_inks() -> None:
    assert declarations(".assistant-content", "padiem-surfaces.css")["color"] == (
        "var(--surfaces-answer-ink, var(--surfaces-assistant-text))"
    )
    selector = '.app-shell:is([data-state="chat"],[data-state="claw"]) .assistant-content'
    assert sheets.rule_declarations("padiem-editorial.css", selector, property_name="color")["color"] == (
        "var(--chat-content-ink, var(--editorial-assistant-text))"
    )
    assert not sheets.rules_with_selector(SHEET, ".assistant-content")
    for theme in ("light", "padiem-home"):
        assert sheets.token_value(theme, "--surfaces-answer-ink") == "var(--themes-answer-ink)"
    assert role_value(":root", "--themes-answer-ink") == "#1e1e22"
    assert role_value('html[data-theme="padiem-home"]', "--themes-answer-ink") == "#1e2a3a"


def test_message_roles_keep_their_exact_theme_values_and_owners() -> None:
    expected = {'light': {'--surfaces-message-bubble-fill': 'var(--user-bubble-bg)',
               '--surfaces-message-bubble-ink': 'var(--user-bubble-text)',
               '--surfaces-message-bubble-edge': 'var(--user-bubble-border)',
               '--editorial-chat-bubble-fill': 'var(--surfaces-message-bubble-fill)',
               '--editorial-chat-bubble-ink': 'var(--surfaces-message-bubble-ink)',
               '--editorial-chat-bubble-edge': 'var(--surfaces-message-bubble-edge)',
               '--editorial-chat-bubble-shadow': '0 2px 10px rgba(101,87,232,.06)',
               '--editorial-chat-bubble-filter': 'none',
               '--editorial-chat-avatar-ink': 'var(--accent-contrast)',
               '--editorial-chat-avatar-shadow': '0 6px 18px rgba(85,70,214,.12)',
               '--surfaces-answer-ink': 'var(--themes-answer-ink)',
               '--editorial-chat-meta-ink': 'var(--muted)',
               '--editorial-chat-message-stripe': 'var(--themes-message-stripe)',
               '--surfaces-result-card-fill': 'var(--themes-card-surface)',
               '--surfaces-result-card-edge': 'var(--line)',
               '--surfaces-result-card-ink': 'var(--text)'},
     'dark': {'--surfaces-message-bubble-fill': 'var(--user-bubble-bg)',
              '--surfaces-message-bubble-shadow': 'none',
              '--surfaces-message-bubble-filter': 'none'},
     'cinematic': {'--surfaces-message-bubble-fill': 'var(--user-bubble-bg)',
                   '--surfaces-message-bubble-ink': 'var(--user-bubble-text)',
                   '--surfaces-message-bubble-edge': 'var(--film-edge)',
                   '--surfaces-message-bubble-shadow': '0 0 18px var(--film-blue-glow), inset 0 1px 0 '
                                                       'rgba(255,255,255,.05)',
                   '--surfaces-message-bubble-filter': 'blur(14px)'},
     'padiem-home': {'--surfaces-message-bubble-fill': 'var(--user-bubble-bg)',
                     '--surfaces-message-bubble-ink': 'var(--user-bubble-text)',
                     '--surfaces-message-bubble-edge': 'transparent',
                     '--surfaces-message-bubble-shadow': '0 4px 16px var(--themes-home-ink-rule)',
                     '--editorial-chat-bubble-fill': 'var(--surfaces-message-bubble-fill)',
                     '--editorial-chat-bubble-ink': 'var(--surfaces-message-bubble-ink)',
                     '--editorial-chat-bubble-edge': 'var(--surfaces-message-bubble-edge)',
                     '--editorial-chat-bubble-shadow': 'var(--surfaces-message-bubble-shadow)',
                     '--editorial-chat-avatar-shadow': '0 6px 18px rgba(26,34,48,.08)',
                     '--surfaces-answer-ink': 'var(--themes-answer-ink)',
                     '--surfaces-assistant-meta-ink': 'var(--muted)',
                     '--editorial-chat-meta-ink': 'var(--muted)',
                     '--editorial-chat-message-stripe': 'var(--themes-message-stripe)',
                     '--surfaces-result-card-fill': 'var(--themes-card-surface)',
                     '--surfaces-result-card-edge': 'var(--card-border)',
                     '--surfaces-result-card-ink': 'var(--text-deep-ink)',
                     '--surfaces-result-card-filter': 'blur(10px)'}}
    wanted = {(f'html[data-theme="{theme}"]', token): value
              for theme, roles in expected.items() for token, value in roles.items()}
    names = {token for _, token in wanted}
    actual = [(rule.selector, decl.prop, decl.value)
              for rule in sheets.rules(TOKENS) for decl in rule.decls if decl.prop in names]
    assert sorted(actual) == sorted((selector, token, value) for (selector, token), value in wanted.items())

    surfaces = "padiem-surfaces.css"
    assert declarations(".source-card,\n.rich-block,\n.output-card", surfaces) == {
        "border-color": "var(--surfaces-result-card-edge, var(--surfaces-card-border))",
        "background": "var(--surfaces-result-card-fill, var(--surfaces-card-bg))",
        "color": "var(--surfaces-result-card-ink, var(--surfaces-card-text))",
        "box-shadow": "inset 0 1px 0 var(--inset-veil-panel)",
        "backdrop-filter": "var(--surfaces-result-card-filter, blur(14px))",
    }
    assert declarations(".rich-response,\n.document-card", surfaces) == {
        "border-color": "var(--surfaces-card-border)",
        "background": "var(--surfaces-card-bg)",
        "color": "var(--surfaces-card-text)",
        "box-shadow": "inset 0 1px 0 var(--inset-veil-panel)",
        "backdrop-filter": "blur(14px)",
    }
    bubble = declarations(".message-bubble", surfaces)
    assert bubble["background"] == "var(--surfaces-message-bubble-fill, var(--surfaces-bubble-bg))"
    assert bubble["color"] == "var(--surfaces-message-bubble-ink, var(--panel-text-strong))"
    assert bubble["border"] == "1px solid var(--surfaces-message-bubble-edge, var(--surfaces-bubble-border))"
    assert bubble["box-shadow"] == "var(--surfaces-message-bubble-shadow, inset 0 1px 0 var(--inset-veil-panel))"
    assert bubble["backdrop-filter"] == "var(--surfaces-message-bubble-filter, blur(14px))"
