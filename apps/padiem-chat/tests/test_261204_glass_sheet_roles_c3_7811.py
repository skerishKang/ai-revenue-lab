"""#7811 C3: Glass sheet scalar roles preserve the exact original CSS declarations.

Only whole colour/px declarations are moved. Mixed var()/calc()/gradient values
are deliberately left on their original element, so element-local variable
resolution cannot change. The baseline digest covers all 69 rule blocks and
213 declarations in source order, including duplicated blocks that must not
be folded across selectors or reordered. The digest was re-pinned once, in
#9458, after the glass wrapper reset was widened from the signed-in state to
`.sidebar-bottom .sidebar-account` so the account wrapper stops painting a
second cell inside the login button cell (rule count and declarations unchanged).
The C4 digest also includes the title-filter selector absorbed into that same reset.
#9612 후속: 선택자 직렬화에 로고 마크 복귀분이 포함되도록 기준을 다시 고정한다.
선언 목록(69규칙·213선언)은 #9572 직전 원본 선언과 같다.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json

from _support import theme_sheets as sheets

SHEET = "padiem-glass.css"
TOKENS = "padiem-tokens.css"
GLASS = 'html[data-theme="padiem-glass"]'
# #9566: 유리 머리표 잉크가 공용 accent-strong을 읽게 되어 복원 직렬화가 바뀌었다.
# #9612: 로고 마크가 유리 아바타 규칙에 다시 합쳐져(마크+아바타 한 규칙) 직렬화가 바뀌었다.
# 선언 값은 그대로다 — 선택자 묶음만 바뀐다.
BASELINE = "f01f3a73b33bea5870cd734a381a257b7db2200e2a59136fb316e8b8a27724bd"

NEW_ROLES = {
    "--glass-content-ink": ("#17212a", 8),
    "--glass-home-link-size": ("36px", 3),
    "--glass-control-mist": ("rgba(255, 255, 255, .26)", 3),
    "--glass-heading-ink": ("#16212a", 2),
    "--glass-secondary-copy-ink": ("#44515d", 2),
    "--glass-card-ink": ("#18232c", 2),
    "--glass-input-placeholder-ink": ("#53606c", 2),
    "--glass-control-ink": ("#25333e", 2),
}

REUSED_ROLES = {
    "--glass-brand-white": ("#ffffff", 3),
    "--muted": ("#53606c", 3),
    "--glass-brand-ink": ("#17202a", 2),
}
ROLES = {**NEW_ROLES, **REUSED_ROLES}


def test_new_roles_live_only_in_glass_and_keep_exact_pure_scalar_values():
    declarations = [
        (rule.selector.strip(), decl.prop, decl.value)
        for rule in sheets.rules(TOKENS)
        for decl in rule.decls
        if decl.prop in NEW_ROLES
    ]
    assert len(declarations) == len(NEW_ROLES)
    for selector, name, value in declarations:
        assert selector == GLASS
        assert value == NEW_ROLES[name][0], name
        assert "var(" not in value, name
        assert "calc(" not in value, name
    for name, (value, _reads) in NEW_ROLES.items():
        assert sheets.token_value("padiem-glass", name) == value, name
        for other in ("light", "dark", "cinematic", "padiem-home"):
            assert sheets.token_value(other, name) is None, (other, name)


def test_reused_roles_exist_with_the_original_values_in_the_glass_block():
    for name, (value, _reads) in REUSED_ROLES.items():
        assert sheets.token_value("padiem-glass", name) == value, name


def test_each_pure_role_read_expands_back_to_the_original_declaration():
    reads: Counter[str] = Counter()
    restored = []
    for rule in sheets.rules(SHEET):
        original_decls = []
        for decl in rule.decls:
            value = decl.value
            for name, (literal, _expected) in ROLES.items():
                ref = f"var({name})"
                if ref not in value:
                    continue
                # The original whole pure value is replaced in place. No role
                # is placed inside a gradient, calc, or another var() expression.
                assert value == ref, (rule.selector, decl.prop, value, name)
                reads[name] += 1
                value = literal
            original_decls.append((decl.prop, value, bool(decl.important)))
        restored.append((rule.selector, original_decls))
    assert reads == Counter({name: n for name, (_literal, n) in ROLES.items()})
    encoded = json.dumps(restored, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(encoded.encode("utf-8")).hexdigest() == BASELINE


def test_c4_title_filter_reuses_the_account_reset_with_exact_values():
    account = 'html[data-theme="padiem-glass"] .sidebar-bottom .sidebar-account'
    titles = ':is(.project-row > .project-item, .history-row > .history-item)'
    reset, = (rule for rule in sheets.rules(SHEET)
              if account in rule.selector and titles in rule.selector
              and 'html[data-theme="padiem-glass"] body .app-shell .sidebar' in rule.selector)
    assert [(decl.prop, decl.value) for decl in reset.decls] == [
        ("background", "transparent"),
        ("border-color", "transparent"),
        ("box-shadow", "none"),
        ("backdrop-filter", "none"),
        ("-webkit-backdrop-filter", "none"),
    ]


def test_sheet_retains_original_rule_declaration_count_and_no_important():
    rules = sheets.rules(SHEET)
    assert len(rules) == 69
    assert sum(len(rule.decls) for rule in rules) == 213
    assert not any(decl.important for rule in rules for decl in rule.decls)
    pure_literals = {literal for literal, _reads in ROLES.values()}
    for rule in rules:
        for decl in rule.decls:
            assert decl.value not in pure_literals, (rule.selector, decl.prop, decl.value)
