"""#9658 minimal B: no manual-entry button on the Claw start screen.

The document form itself stays; it opens only through the utility quote
tool's "continue in Claw" path (padiem:claw-manual-open).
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


def test_manual_form_still_exists_and_opens_via_the_utility_event():
    assert HTML.count('id="clawManualForm"') == 1
    assert 'window.addEventListener("padiem:claw-manual-open", () => openClawManual())' in NAV
    assert 'clawWorkspace.dataset.view = "manual"' in NAV
    assert 'navModuleInstance.wireNavEntryListeners();' in JS
