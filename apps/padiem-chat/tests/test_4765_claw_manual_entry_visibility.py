"""#9658 minimal B + #9663 stage 4: no manual entry anywhere on Claw.

The document form itself is removed with its utility handoff path
(padiem:claw-manual-open); quotation work starts in the Util quote tool.
"""
# #8060: shipped reads live in _support; the CSS and markup checks stay.
from _support import manual_entry_visibility_source as sheets

CSS = sheets.sheet("claw-focus-layout.css")
JS = sheets.sheet("app.js")
NAV = sheets.sheet("chat-nav-module.js")
HTML = sheets.sheet("index.html")


def test_manual_entry_button_is_gone_from_the_start_screen():
    assert 'id="clawManualEntryButton"' not in HTML
    assert 'id="clawManualEntryBar"' not in HTML
    assert 'id="clawDocumentStartButton"' not in HTML


def test_manual_form_and_utility_handoff_are_removed():
    assert HTML.count('id="clawManualForm"') == 0
    assert 'padiem:claw-manual-open' not in NAV
    assert 'clawWorkspace.dataset.view = "manual"' not in NAV
    assert 'navModuleInstance.wireNavEntryListeners();' in JS
