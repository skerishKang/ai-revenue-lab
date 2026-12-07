from _r5_function_source import definition_source
"""Chat message UI + sidebar single-cell regression guard (2026-10-20).

Owner decision (2026-10-20) covered three surfaces in one change:

1. The user turn shows `name -> initial avatar` with the same 32x32 geometry as
   the Padiem "P" avatar, and the copy/edit affordances are always visible.
2. The answer turn carries its completion time, and a restored turn never
   invents one.
3. Every hover hint uses the shared PADIEM chip tooltip instead of the
   browser's own popup.

The sidebar single-cell design (#4890/#4894/#4897) is guarded here because its
stylesheet link was dropped from index.html by #5219 while that commit added the
composer clearance sheet. Without the title-only-blur reset, the approved single
cell split into two boxes. Its exact contract now lives in sidebar.css.

These are focused static checks. They do not start a server, call a model or
touch auth, and they do not replace the browser verification.
"""
from pathlib import Path
import re

# #8060: shipped reads live in _support; the markup and CSS checks stay.
from _support import chat_ui_message_sidebar_source as sheets
from css_rules import rules_for_sheet

HTML = sheets.sheet("index.html")
APP = sheets.sheet("app.js")
OUTPUTS = sheets.sheet("outputs.js")
GLASS = sheets.sheet("padiem-glass-portrait.css")
ANSWER_ACTIONS = sheets.sheet("answer-actions.css")
SURFACES = sheets.sheet("padiem-surfaces.css")
TOOLTIP_CSS = sheets.sheet("shared-tooltip.css")
TOOLTIP_JS = sheets.sheet("shared-tooltip.js")
TOKENS_CSS = sheets.sheet("padiem-tokens.css")  # #7187 반경 스케일(261115)


def test_sidebar_single_cell_sheet_is_linked_and_cascades_last():
    """Sidebar owns the approved single-cell design; the unified sheet is retired."""
    assert 'href="./sidebar-unified.css"' not in HTML
    assert HTML.count('href="./sidebar.css"') == 1
    assert 'href="./sidebar-section-polish.css"' not in HTML
    assert HTML.index('href="./sidebar-section-controls.css"') > HTML.index(
        'href="./sidebar.css"'
    )
    # The component still carries the exact title-only-blur reset that keeps one cell.
    glass_selector = (
        'html[data-theme="padiem-glass"] body .app-shell .sidebar '
        ':is(.project-row > .project-item, .history-row > .history-item)'
    )
    glass_filter, = (rule.declarations for rule in rules_for_sheet("padiem-glass.css")
                     if glass_selector in rule.selectors)
    assert glass_filter["-webkit-backdrop-filter"] == "none"
    assert glass_filter["backdrop-filter"] == "none"


def test_user_avatar_uses_the_account_initial_and_keeps_name_first():
    # #7216 R5 step 4: the helper moved into chat-auth-module.js; the render
    # call site in app.js keeps calling it through the one-line forwarder.
    module = sheets.sheet("chat-auth-module.js")
    assert "function accountInitial(name)" in module
    # #7216 R5 step 5a: addUserMessage moved into chat-conversation-module.js.
    conv = sheets.sheet("chat-conversation-module.js")
    assert "avatar.textContent = deps.accountInitial(name)" in conv
    # The DOM order stays name -> avatar.
    template = HTML[HTML.index('id="userMessageTemplate"'):]
    template = template[: template.index("</template>")]
    assert template.index("user-profile-chip") < template.index("user-avatar")


def test_user_and_answer_avatars_share_one_size():
    for sheet, selector in (
        # #7187 반경 스케일(261115): the avatar radius lives in the token sheet
        # now; the token reference plus the pinned token value keep 10px.
        (ANSWER_ACTIONS, r"\.user-avatar \{[^}]*width: 32px;[^}]*height: 32px;[^}]*border-radius: var\(--radius-sm\);"),
        (SURFACES, r"\.assistant-avatar \{[^}]*width: 32px;[^}]*height: 32px;[^}]*border-radius: var\(--radius-sm\);"),
        (GLASS, r"\.assistant-avatar \{[^}]*width: 32px;[^}]*height: 32px;"),
        # #8008 2차: Plan 4 블록의 !important를 뺐다 — 치수·토큰 참조는 그대로다.
        (GLASS, r"\.user-avatar \{[^}]*width: 32px;[^}]*height: 32px;[^}]*border-radius: var\(--radius-sm\);"),
    ):
        assert re.search(selector, sheet, re.S), f"avatar geometry missing in {selector}"
    # The token file owns the value the app sheets reference.
    assert "--radius-sm: 10px;" in TOKENS_CSS


def test_user_actions_are_always_visible_without_hover():
    block = GLASS[GLASS.index("#messageList .user-message .user-actions {"):]
    block = block[: block.index("}")]
    # #8008 2차: !important를 뺐다 — hover 없는 상시 표시는 id 체인 특이성으로 유지된다.
    assert "display: flex;" in block and "display: flex !important" not in block
    # No hover-only reveal is left behind.
    assert "#messageList .user-message:hover .user-actions" not in GLASS
    assert "@media (hover: none)" not in GLASS


def test_answer_carries_a_completion_time_and_restored_turns_invent_none():
    conv = sheets.sheet("chat-conversation-module.js")
    assert "article.dataset.completedAt" in conv
    assert 'clock.className = "answer-action-time"' in OUTPUTS
    assert "const completedAt = article.dataset.completedAt" in OUTPUTS
    # A restored conversation is rendered without a live stamp.
    assert "deps.addUserMessage(item.content, null, { restored: true })" in definition_source("openSavedConversation")
    conv = sheets.sheet("chat-conversation-module.js")  # #7216 R5 step 5a
    assert "if (restored) {" in conv


def test_hover_hints_use_the_shared_chip_tooltip_not_the_native_title():
    assert 'href="./shared-tooltip.css"' in HTML
    assert 'src="./shared-tooltip.js"' in HTML
    assert "window.PadiemSharedTooltip" in TOOLTIP_JS
    # The chip is a small rounded pill with the 12px / 500 label type.
    # #7187 반경 스케일(261115): pill radius = token reference + pinned value.
    assert "border-radius: var(--radius-pill)" in TOOLTIP_CSS
    assert "--radius-pill: 999px;" in TOKENS_CSS
    assert "font-size: 12px" in TOOLTIP_CSS
    assert "font-weight: 500" in TOOLTIP_CSS
    # The answer action buttons carry the chip label, not a native title.
    assert 'button.setAttribute("data-padiem-tooltip", label);' in OUTPUTS
    assert "button.title = label;" not in OUTPUTS
    # The composer action icons moved to the same chip.
    assert 'data-padiem-tooltip="파일 붙이기"' in HTML
    # #6783 removed the composer's manual search controls, so the search
    # button — and with it its chip tooltip — no longer exists anywhere in
    # the composer HTML; the remaining actions keep theirs.
    assert 'data-padiem-tooltip="웹 검색"' not in HTML
    assert "웹 검색" not in HTML
    assert 'data-padiem-tooltip="모델 선택"' in HTML
    assert 'data-padiem-tooltip="메시지 보내기"' in HTML


def test_static_reference_mirror_stays_byte_pinned():
    """static/styles.css is pinned to the product reference mirror."""
    from style_contract import assert_phase1_styles_match
    assert_phase1_styles_match(
        Path(sheets.static_path("styles.css")),
        Path(sheets.repo_root()) / "reference/business-62-padiem-chat-v1/styles.css",
    )
