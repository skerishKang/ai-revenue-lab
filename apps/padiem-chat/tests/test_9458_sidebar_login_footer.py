"""#9458 로그아웃 사이드바 아래 — 로그인 단추는 한 겹, 약관 줄은 단추 줄 들여쓰기.

이슈 #9458의 두 증상:
1. 로그아웃 상태에서 `로그인` 단추와 `▾` 단추를 감싼 겉 상자(.sidebar-account)가
   따로 그려져 테두리·바탕이 두 겹으로 겹쳐 보였다. 네 테마는 겉 상자를 칠하지
   않는데 유리 테마만 겉 상자와 안쪽 로그인 단추를 함께 칠했다.
2. `개인정보처리방침 · 이용약관` 줄이 단추 묶음과 다른 들여쓰기로 왼쪽 끝에 붙었다.

계약: 겉 상자는 어느 계정 상태에서도 칠하지 않고(안쪽 토글·로그인·▾ 단추만 칠한다),
로그아웃 상태의 약관 줄은 단추 칸의 안쪽 들여쓰기와 같은 가로 기준을 쓴다. 로그인
상태 칸은 칸 전체가 한 단추라(#7953) 약관 줄 자리를 지금대로 둔다 — 이슈의 확인
항목인 "로그인 상태 사이드바 아래는 바뀌지 않는다"를 지킨다. 시험은 시트의 선언
값과 토큰 값만 읽는다(계산값 대조는 browser_7961 의 계산값 시험이 맡는다).
"""

from __future__ import annotations

from _support import claw_static
from css_rules import declaration, parse_rules

GLASS_CSS = claw_static.sheet("padiem-glass.css")
UTILITY_CSS = claw_static.sheet("sidebar-utility.css")
TOKENS_CSS = claw_static.sheet("padiem-tokens.css")

ACCOUNT = ".sidebar-account"
GLASS_ACCOUNT = 'html[data-theme="padiem-glass"] .sidebar-account'
GUEST_LEGAL = (
    '.sidebar-account[data-account-state="guest"] + .sidebar-legal',
    '.sidebar-account[data-account-state="expired"] + .sidebar-legal',
)


def _value(rule, prop: str) -> str:
    raw = declaration(rule, prop)
    assert raw is not None, f"{prop} 선언이 없다: {rule.selectors}"
    return raw.replace("!important", "").strip()


def _find(rules: list, predicate, label: str):
    matched = [rule for rule in rules if predicate(rule)]
    assert len(matched) == 1, f"{label}: 기대한 규칙 1개, 실제 {len(matched)}개"
    return matched[0]


def test_glass_never_paints_the_account_wrapper() -> None:
    """유리 테마도 계정 겉 상자는 칠하지 않는다 — 겹 테두리가 다시 들어오지 못한다."""
    painted = [
        rule.selectors
        for rule in parse_rules(GLASS_CSS)
        if GLASS_ACCOUNT in rule.selectors
    ]
    assert not painted, painted


def test_glass_still_paints_the_one_inner_cell_per_account_state() -> None:
    """한 겹은 남는다: 가입 상태는 안쪽 토글이, 로그아웃은 로그인 단추가 칠해진다."""
    selectors = {selector for rule in parse_rules(GLASS_CSS) for selector in rule.selectors}
    assert (
        'html[data-theme="padiem-glass"] .sidebar-account[data-account-state="signed_in"] '
        ".account-profile-toggle" in selectors
    )
    assert 'html[data-theme="padiem-glass"] .login-button' in selectors


def test_the_account_wrapper_keeps_an_invisible_edge() -> None:
    """겉 상자는 테두리 자리만 예약하고(투명) 바탕을 칠하지 않는다."""
    box = _find(
        parse_rules(UTILITY_CSS),
        lambda rule: ACCOUNT in rule.selectors and declaration(rule, "padding") is not None,
        "계정 겉 상자",
    )
    assert _value(box, "border") == "1px solid transparent"
    assert declaration(box, "background") is None


def test_the_logged_out_legal_line_shares_the_account_controls_inset() -> None:
    """로그아웃 상태 약관 줄의 좌우 기준은 단추 칸의 안쪽 들여쓰기와 같다."""
    legal = _find(
        parse_rules(UTILITY_CSS),
        lambda rule: ".sidebar-legal" in rule.selectors,
        "약관 줄",
    )
    assert _value(legal, "margin") == "8px 4px 0"
    guest_legal = _find(
        parse_rules(UTILITY_CSS),
        lambda rule: rule.selectors == list(GUEST_LEGAL),
        "로그아웃 상태 약관 줄",
    )
    assert _value(guest_legal, "margin-inline") == "var(--sidebar-control-inset)"
    box = _find(
        parse_rules(UTILITY_CSS),
        lambda rule: ACCOUNT in rule.selectors and declaration(rule, "padding") is not None,
        "계정 겉 상자",
    )
    assert _value(box, "padding") == "0 var(--sidebar-control-inset)"
    root = _find(
        parse_rules(TOKENS_CSS),
        lambda rule: declaration(rule, "--sidebar-control-inset") is not None,
        "단추 들여쓰기 토큰",
    )
    assert _value(root, "--sidebar-control-inset") == "12px"


def test_the_signed_in_legal_line_keeps_its_shipped_place() -> None:
    """로그인 상태 약관 줄은 지금 자리(4px)에 그대로 둔다 — 픽셀 비교 0의 근거."""
    legal_rules = [
        rule for rule in parse_rules(UTILITY_CSS) if ".sidebar-legal" in rule.selectors
    ]
    assert legal_rules, "약관 줄 규칙이 없다"
    for rule in legal_rules:
        for selector in rule.selectors:
            assert 'data-account-state="signed_in"' not in selector, selector


def test_touch_targets_and_focus_ring_are_not_shrunk() -> None:
    """들여쓰기 수리는 누름 영역·초점 표시를 줄이지 않는다."""
    rules = parse_rules(UTILITY_CSS)
    login = _find(
        rules,
        lambda rule: rule.selectors == [".sidebar-account .login-button"],
        "로그인 단추",
    )
    assert _value(login, "min-height") == "44px"
    guest = _find(
        rules,
        lambda rule: rule.selectors == [".sidebar-account .profile-guest-menu-button"],
        "계정 메뉴 단추",
    )
    assert _value(guest, "min-height") == "44px"
    assert _value(guest, "min-width") == "44px"
    link = _find(
        rules,
        lambda rule: rule.selectors == [".sidebar-legal a"],
        "약관 링크",
    )
    assert _value(link, "min-height") == "24px"
    focus = _find(
        rules,
        lambda rule: ".sidebar-account .profile-guest-menu-button:focus-visible"
        in rule.selectors,
        "계정 메뉴 단추 초점",
    )
    assert _value(focus, "outline") == "3px solid var(--accent)"
