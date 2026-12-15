"""#5573 PR-3: the pairing card is the existing computer card's own flow.

The browser harness runs the real module against a scripted fetch, so the flow
the owner sees is executed rather than described: issue a code, see the linked
PC with its approved folder, revoke a folder or the link, and read a server that
is not ready as "not ready" instead of as an empty success.
"""
from __future__ import annotations

# #8060: shipped reads live in _support; assertions stay here.
from _support.android_pairing_audio_source import (
    index_html, locale_source, meeting_capture_js, pc_pairing_card_js, read as _read,
)
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
STATIC = HERE.parents[0] / "static"
MODULE = STATIC / "pc-pairing-card.js"
HARNESS = HERE / "pc_pairing_card_harness.js"
INDEX = STATIC / "index.html"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="node is required for the browser harness")


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([NODE, *args], capture_output=True, text=True, timeout=120,
                          encoding="utf-8", errors="replace")


def test_the_module_is_loaded_by_the_page_that_hosts_the_computer_card():
    source = pc_pairing_card_js()
    html = index_html()
    assert "connectorComputerCard" in source
    assert './pc-pairing-card.js' in html
    # The card is one host: the section is created by the module, so the shipped
    # markup gains a script and nothing else.
    assert 'id="pcPairingSection"' not in html
    assert "innerHTML" not in source


def test_only_the_windows_install_sentence_is_offered():
    source = pc_pairing_card_js()
    # One install sentence per locale, and both name Windows and nothing else. The
    # unsigned-download warning names it once more per locale, because the screen it
    # describes is Windows'.
    assert len(re.findall(r'Windows|윈도우', source)) == 4
    assert len(re.findall(r'윈도우', source)) == 1
    # The code-typing affordance is gone from the card: nothing on it asks for
    # or shows a code, and the file arrives under one fixed name.
    assert "installHint" not in source
    assert 'INSTALL_FILENAME = "padiem-pc-connect.ps1"' in source
    assert 'INSTALL_EXE_FILENAME = "padiem-pc-connect.exe"' in source
    for other in ("macOS", "Mac 앱", "Linux", "android", "iOS"):
        assert other not in source, other


def test_the_offline_row_carries_its_own_reconnect_action():
    # #8898: the reconnect action is its own module — the card stays under its
    # #7216 size cap and the module only decorates the rows the card drew.
    source = _read("pc-pairing-reconnect.js")
    assert 'reconnect: "다시 연결"' in source
    assert 'reconnect: "Reconnect"' in source
    assert 'BUTTON_CLASS + " connector-retry"' in source
    # The action reuses the card's one public connect flow; the module makes
    # no API call of its own. The tooltip must not promise a remote wake-up.
    assert "window.padiemPcPairing" in source and ".connect" in source
    assert "/api/" not in source
    help_copy = re.search(r'help: "([^"]+)"', source)
    assert help_copy and "원격" not in help_copy.group(1), help_copy
    # The card itself draws no reconnect button, and the page loads the module
    # right after the card so the buttons land on the drawn rows.
    assert "pc-pairing-reconnect" not in pc_pairing_card_js()
    html = index_html()
    assert html.index("./pc-pairing-reconnect.js") > html.index("./pc-pairing-card.js")


def test_the_pairing_surface_is_the_only_thing_this_card_calls():
    source = pc_pairing_card_js()
    urls = set(re.findall(r'"(/[a-z0-9/_.-]+)"', source, re.IGNORECASE))
    assert urls == {"/api/pc/pairings", "/api/pc/pairings/install-file",
                    "/api/pc/pairings/install-exe", "/label"}
    # The code is a possession proof for the PC, never a URL token that lands in
    # history, referrer or a shared link.
    assert "code=" not in source
    # #5573's own surface: the paired-PC card answers for every account that has
    # a link, including the one where #5951 hides the old desktop handoff. It
    # reads nothing from that projection, so hiding the desktop card can never
    # hide "connect this PC" with it.
    assert "local-access" not in source
    html = index_html()
    handoff_open = html.index('id="clawLocalHandoff"')
    handoff_close = html.index("</section>", handoff_open)
    card_host = html.index('id="connectorComputerCard"')
    assert not handoff_open < card_host < handoff_close


def test_the_harness_flow_passes_every_check():
    result = _run(str(HARNESS), str(MODULE))
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "PC_PAIRING_CARD=PASS" in output
    # 53 checks: the 2026-10-29 redesign's contract — one offer (one big connect
    # button), one run guide naming the three presses, a self-updating wait that
    # turns into 연결됨 ✓ by itself, #7962's 10-minute countdown and expired-code
    # recovery through 다시 받기, a two-PC list whose row menu renames, pauses,
    # resumes and disconnects, and the mesh identity and folder-approval UI that
    # stay off the screen while the server features stay in the module — plus
    # #6695 PR-4's install controls, which appear only after a download and can
    # cancel the install or prepare a fresh file without ever holding the token,
    # plus the CTO's expired-card shape: no green downloaded line, only 다시 받기
    # of the install buttons, and both back after a fresh file is downloaded —
    # plus #8898's row-level 다시 연결 on exactly the offline row, reusing the
    # one connect flow — plus #9563's row-level approval button, its consent
    # note, and the opened-folder line with its own close action.
    # #9124: the install receipt is separate from all link and key state.
    assert output.count("PC_PAIRING_CARD_CHECK") == 88
    assert "FAIL" not in output


def test_the_harness_itself_fails_when_the_card_lies():
    """Differential proof: the same harness refuses a card that reports success
    while the server says it is not ready. Edited copy, not shipped code."""
    broken = pc_pairing_card_js().replace(
        'notReady: "PC 연결 기능은 아직 준비 중입니다. 잠시 후 다시 시도해 주세요.",',
        'notReady: "PC 연결됨",',
    )
    assert broken != pc_pairing_card_js()
    temporary = HERE / "_pc_pairing_card_broken.js"
    temporary.write_text(broken, encoding="utf-8")
    try:
        result = _run(str(HARNESS), str(temporary))
    finally:
        temporary.unlink(missing_ok=True)
    assert result.returncode != 0
    assert "PC_PAIRING_CARD=FAIL" in result.stdout + result.stderr
    assert "an unapplied migration reads as 준비 중 FAIL" in result.stdout

