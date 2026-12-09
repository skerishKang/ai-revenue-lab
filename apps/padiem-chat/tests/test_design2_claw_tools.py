"""Design bundle 2, Claw tool panel: source and layout guard.

Existing connection/approval actions keep their handlers. Recovery status
and retry stay in the original form; duplicate guidance stays hidden.
"""
from __future__ import annotations

from _support.claw_static import sheet
from css_rules import declaration, find_rules_with_selector, parse_rules


def _rule(file: str, selector: str):
    rules = find_rules_with_selector(parse_rules(sheet(file)), selector)
    assert rules, (file, selector)
    return rules[0]


def test_manual_panel_is_bounded_and_conversation_reserves_composer_height():
    panel = _rule("claw-workspace.css", ".claw-mode-bar")
    assert declaration(panel, "max-height") == "min(42dvh, 360px)"
    assert declaration(panel, "overflow-y") == "auto"
    css = sheet("claw-task-hub.css")
    assert "scroll-padding-bottom: calc(var(--padiem-composer-clearance" in css
    assert "padding-bottom: 24px" not in css


def test_phone_opens_workflow_collapsed_without_disabling_the_input():
    js = sheet("claw-quote-compare.js")
    assert 'shell.dataset.clawComposerCollapsed = activeView === "general" ? "true" : "false";' in js
    assert 'if (activeView && activeView !== lastMobileView)' in js
    css = sheet("claw-task-hub.css")
    assert ':not(#clawMobileComposerToggle):not(#clawManualEntryBar):not(#composerForm)' in css


def test_retry_and_elapsed_status_keep_original_contract_and_one_hint():
    html = sheet("index.html")
    result = html.index('class="claw-result" id="clawResultArea"')
    manual = html.index('id="clawManualForm"')
    composer = html.index('id="composerForm"')
    assert result < html.index('id="clawExecuteHint"') < manual
    assert manual < html.index('id="clawStatus"') < html.index('id="clawWait"')
    assert html.index('id="clawWait"') < html.index('id="clawRetryHint"')
    assert html.index('id="clawRetryHint"') < html.index('id="clawRetryBox"') < composer
    assert html.count('id="clawStatus"') == html.count('id="clawRetryBox"') == 1
    assert 'class="claw-actions-hint" data-locale-key="claw-actions-hint" hidden' in html
    js = sheet("chat-claw-status-module.js")
    assert "if (clawResultArea) clawResultArea.dataset.clawState = state;" in js
    assert "clawStatus.hidden = Boolean(shownInResult)" not in js


def test_one_disclosure_caret_and_1440_action_line():
    html = sheet("index.html")
    # #9658: both start-screen disclosures moved out (settings / library).
    assert html.count('class="claw-disclosure-summary"') == 0
    assert 'style="list-style: none"' not in html
    summaries = find_rules_with_selector(
        parse_rules(sheet("claw-workspace.css")),
        ".claw-disclosure-summary",
    )
    assert len(summaries) == 1
    assert declaration(summaries[0], "list-style") == "none"
    assert declaration(summaries[0], "display") == "var(--claw-disclosure-display, block)"
    assert 'class="claw-workspace-identity" style="display: none"' not in html
    hidden = _rule("claw-focus-layout.css", ".claw-disclosure > .claw-approved-memory > .claw-approved-memory-header > .claw-workspace-identity")
    assert declaration(hidden, "display") == "none"
    action = _rule("claw-workspace.css", ".claw-mode-bar .claw-generate-button")
    assert declaration(action, "white-space") == "nowrap"
