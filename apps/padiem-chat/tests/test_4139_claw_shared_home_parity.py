"""Chat and Claw share the same first-use DOM, art, composer and starter CSS.

These contracts protect Chat from unwanted UI regression while Claw presents
only its identity, four workspace choices and real-status-only connector paths.
No deployment or live PC/GitHub write access asserted.
"""
from __future__ import annotations

from _r5_function_source import definition_source

from html.parser import HTMLParser

from _support import theme_sheets
from _support.claw_static import locale_source, sheet

# #8060: sheet reads live in the helper; this module only asserts on the
# parsed structure and on values, never on where the sheet came from.
HTML = sheet("index.html")
CSS = sheet("claw-focus-layout.css")
STYLES = sheet("padiem-shared-ui.css")
APP = sheet("app.js")
CLAW_STATUS = sheet("chat-claw-status-module.js")
MODULE = sheet("chat-history-module.js")
ACTIONS = sheet("claw-home-choices.js")
CONNECTION_CHIPS = sheet("claw-connection-chips.js")
LOCALE = locale_source()


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))


def nodes():
    p = Tags()
    p.feed(HTML)
    return p.nodes


def test_only_one_shared_chat_hero_and_composer_existing_product_structure():
    ids = [attrs.get("id") for _, attrs in nodes()]
    for one in (
        "emptyState", "messageInput", "composerForm", "attachmentButton",
        "sendButton", "connectorsDialog", "connectorsNavButton",
        "clawTaskHub", "clawWorkspace",
    ):
        assert ids.count(one) == 1, one
    assert '[hidden] { display: none !important; }' in STYLES
    assert 'href="./padiem-shared-ui.css"' in HTML
    assert 'class="starter-grid"' in HTML
    assert '.claw-workspace-starter' in CSS
    assert "claw-focus-layout.css" in HTML


def test_claw_four_cards_are_reused_chat_starters_in_exact_product_order():
    items = [
        ("clawComputerWorkspace", "내 컴퓨터"),
        ("clawDriveWorkspace", "Google Drive"),
        ("clawGithubWorkspace", "GitHub"),
        ("clawWebWorkspace", "웹에서 하기"),
    ]
    anchors = []
    for ident, label in items:
        needle = f'id="{ident}"'
        assert HTML.count(needle) == 1
        offset = HTML.index(needle)
        assert 'class="starter claw-workspace-starter"' in HTML[offset-90:offset]
        assert label in HTML[offset:offset+750]
        anchors.append(offset)
    assert anchors == sorted(anchors)
    assert "웹에서 바로 작업하기" in HTML
    assert "설치 없이 웹에서" not in HTML
    assert all(f'document.getElementById("{k}")' not in APP for k, _ in items)
    assert "claw-home-choices.js" in HTML


def test_claw_identity_is_two_lines_without_a_duplicate_greeting():
    start = HTML.index('id="emptyState"')
    first = HTML[start:HTML.index('class="starter-grid"',start)]
    assert "클로입니다." in first
    assert "직접 작업하는 파디엠 클로입니다." not in first
    assert '<span class="claw-hero-eyebrow">Padiem Claw</span>' in first
    assert "어디에서 작업할까요?" in first
    assert "claw-home-intro" in first and "claw-home-question" in first
    assert "chat-hero-line" in first
    assert "claw-hero-line" in first
    assert "querySelector(\".claw-hero-line\")" in LOCALE
    # #7166: Claw 일반 화면은 Chat('input')과 구분되는 자기 placeholder 키를 쓰고,
    # Chat은 기존 키를 그대로 쓴다. 두 분기가 모두 남아 있는지 본다.
    assert 'localeOr("claw-input-placeholder"' in (APP + CLAW_STATUS)
    assert 'localeOr("input", "Ask anything")' in (APP + CLAW_STATUS)
    assert "클로에게 작업을 맡겨보세요" in LOCALE
    assert "claw-home-intro" in LOCALE and "Where should we work?" in LOCALE
    assert LOCALE.count('"claw-home-previous-conversations"') == 2


def test_product_mode_is_scoped_and_starter_actions_never_create_fake_auth():
    assert '.app-shell[data-state="claw"] .chat-hero-line' in CSS
    assert '.claw-workspace[data-view="general"] ~ .conversation .claw-home-card' in CSS
    assert '.empty-state:not([hidden]) ~ #clawTaskHub' in CSS
    # #8882: the first-use hero still hides approved memory, but must not
    # hide the owner's real run history. Only compare the existing display:none
    # selectors; leave unrelated product-state/auth contracts below unchanged.
    hero_hidden = [
        rule.selector for rule in theme_sheets.rules("claw-focus-layout.css")
        if ".empty-state:not([hidden])" in rule.selector
        and any(decl.prop == "display" and decl.value == "none" for decl in rule.decls)
    ]
    assert any("#clawApprovedMemory" in selector for selector in hero_hidden)
    assert all("#clawRunHistory" not in selector for selector in hero_hidden)
    assert 'document.getElementById("connectorsNavButton")' in ACTIONS
    assert 'document.getElementById("messageInput")?.focus()' in ACTIONS
    assert "credentials: \"same-origin\"" in ACTIONS
    # #5556/#5562: the card opens no device read of its own; the shared state
    # module stays the only owner-scoped reader of the canonical endpoint.
    assert "PadiemComputerConnectionState" in ACTIONS
    assert '"/api/claw/local-access/devices"' not in ACTIONS
    assert '"/api/claw/local-access/devices"' in CONNECTION_CHIPS
    assert "ownerScoped===true" in CONNECTION_CHIPS
    for forbidden in ('fetch("/api/claw/connector/enrollments/redeem",',
                      "dispatch_authorized: true", "window.location.href ="):
        assert forbidden not in ACTIONS


def test_connectors_keep_windows_unchanged_and_github_account_actions_canonical():
    computer = HTML[HTML.index('id="connectorComputerCard"'):]
    github = HTML[HTML.index('id="connectorGithubCard"'):]
    assert 'data-connector-status="preparing"' in computer[:130]
    assert 'id="clawComputerLiveStatus"' in computer[:600]
    assert 'data-connector-status="loading"' in github[:130]
    assert 'id="connectorGithubPrimary"' in github[:550]
    assert 'id="connectorGithubRemove"' in github[:750]
    assert 'href="/download/' not in computer[:600]


def test_shared_portrait_and_existing_legacy_claw_workflows_stay_available():
    assert '#clawTaskHub' in CSS
    assert "main-panel::before" in CSS
    assert 'content: none;' in CSS
    assert ':not(:has(.claw-workspace[data-view="general"] ~ .conversation)) .main-panel::before' in CSS
    assert '.claw-hero-eyebrow' in CSS
    assert 'claw-connection-chips.js' in HTML
    assert 'display: block !important;\n  opacity: var(--glass-art-opacity)' not in CSS
    assert "clawApprovedMemory" in HTML
    assert "clawRunHistory" in HTML
    assert "clawExcelStartButton" in HTML
    assert "clawCompareStartButton" in HTML
    # #9658 minimal B: the document start card is gone from the start screen.
    assert "clawDocumentStartButton" not in HTML
    assert 'src="./claw-local-adapter.js"' in HTML


def test_claw_previous_conversations_reuses_owner_scoped_history():
    assert HTML.count('id="clawPreviousConversations"') == 1
    assert 'aria-controls="historySection"' in HTML
    assert 'id="historyList"' in HTML
    assert 'id="clawPreviousConversationsFeedback"' in HTML
    assert 'historySection' in ACTIONS and 'historyList' in ACTIONS
    assert 'loginButton' in ACTIONS
    assert '.sidebar-account' in ACTIONS
    assert 'if (!signedIn && login' in ACTIONS
    assert 'sidebarRestoreButton' in ACTIONS
    assert 'mobileMenu' in ACTIONS
    assert 'history.focus?' in ACTIONS
    assert 'openSavedConversation' in APP
    assert "clawConversationIds.has(conversation.id)" in MODULE
    assert "isVerifiedClawThread" in definition_source("openSavedConversation")
    assert ".claw-history-shortcut" in CSS
    assert 'claw-runs-title' in LOCALE
    assert 'fetch("/api/claw/runs"' not in ACTIONS


def test_claw_connection_chips_keep_canonical_authority_and_do_not_forge_disconnect():
    script = CONNECTION_CHIPS
    for k in ("pc", "drive", "github"):
        assert f'data-claw-connection="{k}"' in HTML
    assert 'data-claw-connection="web"' not in HTML
    assert 'clawConnectionFeedback' in HTML
    assert '"/api/connectors/status"' in script
    assert '"/api/claw/local-access/devices"' in script
    assert 'workspace_state_authority===true' in script
    assert 'data-connection-state' in HTML
    assert "window.confirm(" not in script
    assert "A reviewed disconnect action is not available yet" in script
    assert '"/api/connectors/github/status"' in script
    assert '"/api/connectors/github/start"' in script
    assert '"/api/connectors/github/pause"' in script
    assert '"/api/connectors/github/resume"' in script
    assert 'credentials:"same-origin"' in script
    assert 'fetch(' in script
    # The extra POST is the owner-scoped, reversible PC pause/resume RPC.
    # It is not a credential revocation or a second sign-in/approval.
    # The link pause/resume POST rides the module's one bounded POST reader
    # (read(url, "POST")) instead of a fourth inline method:"POST" fetch.
    assert script.count('method:"POST"') == 3
    assert '+(paused?"/pause":"/resume"),"POST")' in script
    assert '"/api/claw/local-access/devices/pause"' in script
    assert '"/api/claw/local-access/devices/resume"' in script
    assert '"/api/pc/pairings/"' in script
    assert '"/pause":"/resume"' in script
    assert '"/api/connectors/google/drive/disconnect"' in script
    assert 'method:"DELETE"' not in script
    assert 'localStorage' not in script
    assert 'claw-connection-toggle' in CSS
    assert 'claw-card-icon' in CSS
    assert '.sidebar-account' in script
    assert 'data-claw-card="computer"' in HTML
    assert 'data-claw-card="github"' in HTML


def test_shared_chat_visuals_are_not_duplicated_for_claw_landing():
    assert "padiem-glass-female.jpg" not in CSS
    assert 'claw-home-chat-parity.css' not in HTML
    assert 'id="composerForm"' in HTML
    assert 'id="messageInput"' in HTML
    assert '--glass-chat-surface' in CSS or '--glass-chat-border' in CSS
    assert '.app-shell[data-state="claw"] #clawPreviousConversations' in CSS
    assert '#clawMemoryReview' in CSS
    assert 'content: none;' in CSS  # retained for active workbench only


def test_first_use_claw_retains_chat_alignment_and_input_tools():
    # #8340: the contract is the declared value, not the priority syntax; the
    # sheet carries no priority flag any more (test_261128_claw_focus_important_8340).
    def displays(selector_part: str) -> list[str]:
        return [
            theme_sheets.decl_map(rule).get("display", "")
            for rule in theme_sheets.rules_with_selector("claw-focus-layout.css", selector_part)
        ]

    # The shared hero is never right-shifted by flex.
    assert "grid" in displays(".empty-state:not([hidden]) .starter-grid")
    assert "flex" in displays("~ .conversation) .composer-tools")
    assert "none" in displays("#clawManualEntryBar")
    assert HTML.count('class="claw-connection-track"') == 3
    assert HTML.count('class="claw-state-on">ON') == 3
    assert HTML.count('class="claw-state-off">OFF') == 3
    script = CONNECTION_CHIPS
    assert 'label.textContent=display' in script
    assert 'element.dataset.connectionState=value' in script
