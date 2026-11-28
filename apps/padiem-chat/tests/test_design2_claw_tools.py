"""Design bundle 2, Claw tool panel: source and layout guard.

Existing connection/approval actions keep their handlers; this repair only
places the status/retry in the conversation and preserves clearance.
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
    assert 'shell.dataset.clawComposerCollapsed = "true";' in js
    assert "activeView === \"general\" ? \"true\" : \"false\"" not in js
    css = sheet("claw-task-hub.css")
    assert ':not(#clawMobileComposerToggle):not(#clawManualEntryBar):not(#composerForm)' in css


def test_retry_and_guidance_belong_to_one_conversation_result_area():
    html = sheet("index.html")
    start = html.index('class="claw-result" id="clawResultArea"')
    end = html.index("</section>", start)
    for marker in ('id="clawStatus"', 'id="clawRetryBox"', 'id="clawRetryButton"',
                   'id="clawRetryHint"', 'id="clawWait"'):
        assert start < html.index(marker) < end, marker
    manual = html.index('id="clawManualForm"')
    assert html.index('id="clawRetryButton"') < manual
    js = sheet("chat-claw-status-module.js")
    assert "clawResultEmpty.textContent === clawStatus.textContent" in js
    assert "clawStatus.hidden = Boolean(shownInResult);" in js
    assert 'hint.hidden = state !== "idle";' in js


def test_one_disclosure_caret_and_1440_action_line():
    html = sheet("index.html")
    assert html.count('class="claw-disclosure-summary" style="list-style: none"') == 2
    assert html.count('class="claw-workspace-identity" style="display: none"') == 2
    action = _rule("claw-workspace.css", ".claw-mode-bar .claw-generate-button")
    assert declaration(action, "white-space") == "nowrap"
