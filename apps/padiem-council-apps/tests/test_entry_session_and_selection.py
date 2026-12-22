"""#5942 / #10280: the entry page sends the visitor to the shared login and keeps the gate.

The behavioural harness runs the SHIPPED `static/council-app.js` against a
recording fake of the EXISTING endpoints. Since #10280 the page holds no password
field: a signed-out visitor who picks a tool is sent (same tab) to the shared
login with `return_to`, the chosen tool is remembered and opens on return, and a
session that lapses mid-use opens a dialog with a new-tab login instead of
navigating away. The gate stays fail-closed in every case.
"""

from __future__ import annotations

from _council_module import run

LOGIN_URL = "/auth/shared/start?return_to=%2Fapps%2Fcouncil%2F"
STATUS_EXPIRED_MESSAGE = "세션이 만료되었습니다. 다시 로그인하면 이 화면에서 이어나갑니다."
NEW_TAB_HINT = "로그인은 새 탭에서 열립니다. 마친 뒤 이 탭으로 돌아오면 쓰던 글이 그대로 있습니다."
OTHER_ACCOUNT_MESSAGE = "다른 계정으로 로그인했습니다. 쓰던 글을 복사해 둔 뒤 새로고침해 주세요."


def phase(observation: dict, name: str) -> dict:
    found = [row for row in observation["phases"] if row["name"] == name]
    assert len(found) == 1, name
    return found[0]


def test_signed_out_visit_builds_no_tool_and_offers_no_password_field() -> None:
    signed_out = phase(run("auth"), "signed_out")
    # The gate itself is unchanged: no builder is attached until the server says
    # this cookie is authenticated.
    assert signed_out["initSignedIn"] is False
    assert signed_out["anyToolBuilt"] is False
    assert signed_out["badge"] == "로그인 필요"
    # #10280: no in-page login panel for a visitor — the page holds no password form.
    assert signed_out["panelHidden"] is True
    assert signed_out["actionHidden"] is False
    assert signed_out["loginFormGone"] is True
    assert signed_out["moves"] == []


def test_choosing_a_card_while_signed_out_remembers_the_tool_and_goes_to_the_shared_login() -> None:
    observation = run("auth")
    signed_out = phase(observation, "signed_out")
    picked = phase(observation, "pick_while_signed_out")
    assert picked["state"]["pending"] == "sns"
    assert picked["state"]["signedIn"] is False
    assert picked["anyToolBuilt"] is False
    assert picked["remembered"] == "sns"
    assert picked["moves"] == [LOGIN_URL]
    assert picked["panelHidden"] is True, "no dialog for a visitor: straight to the shared login"
    # Choosing a card asked for a login; it did not reach tool data and did not
    # post a password. The status probe appears twice because the module also runs
    # once at load, which is a harness artifact of calling init() explicitly.
    assert set(signed_out["requests"]) == {"GET /api/auth/status"}
    assert set(picked["requests"]) == {"GET /api/auth/status"}
    assert phase(observation, "second_pick_once")["moves"] == [LOGIN_URL], "one move only"
    assert observation["loginAttempts"] == 0, "no POST /api/auth/password/login any more"


def test_the_remembered_tool_opens_when_the_shared_login_returns() -> None:
    signed_in = phase(run("auth"), "returned_signed_in")
    assert signed_in["state"]["signedIn"] is True
    assert signed_in["state"]["selected"] == "sns"
    assert signed_in["badge"] == "로그인됨"
    assert signed_in["panelHidden"] is True
    # All three tools are hosted, exactly one panel is open.
    assert signed_in["toolsBuilt"] == "111"
    assert signed_in["selectedHidden"] is False
    assert signed_in["otherHidden"] is True
    assert signed_in["ariaExpanded"] == "true"
    assert signed_in["otherActiveClass"] is False


def test_a_lapsed_session_opens_the_dialog_with_a_new_tab_login_and_keeps_the_draft() -> None:
    lapsed = phase(run("auth"), "session_lapsed")
    assert lapsed["state"]["signedIn"] is False
    assert lapsed["state"]["lost"] is True
    assert lapsed["movedOnLoss"] == 0, "a lapsed session never navigates away mid-draft"
    assert lapsed["panelHidden"] is False
    assert lapsed["status"] == STATUS_EXPIRED_MESSAGE
    assert lapsed["hintHidden"] is False and lapsed["hintText"] == NEW_TAB_HINT
    assert lapsed["linkHidden"] is False
    assert lapsed["linkHref"] == LOGIN_URL
    assert lapsed["linkTarget"] == "_blank"
    assert lapsed["linkRel"] == "noopener"
    assert lapsed["draftKept"] == "쓰던 글 그대로"


def test_returning_after_a_new_tab_login_resumes_only_for_the_same_account() -> None:
    observation = run("auth")
    still = phase(observation, "return_still_signed_out")
    assert still["panelHidden"] is False and still["status"] == STATUS_EXPIRED_MESSAGE
    assert still["state"]["signedIn"] is False
    resumed = phase(observation, "same_account_resume")
    assert resumed["panelHidden"] is True
    assert resumed["state"]["signedIn"] is True and resumed["state"]["lost"] is False
    assert resumed["state"]["selected"] == "sns"
    assert resumed["draftKept"] == "쓰던 글 그대로"
    assert resumed["sameFormNode"] is True, "the tool is not rebuilt"
    assert resumed["resultHidden"] is False
    assert resumed["moved"] == 0, "the screen is not moved"
    other = phase(observation, "other_account")
    assert other["panelHidden"] is False
    assert other["status"] == OTHER_ACCOUNT_MESSAGE
    assert other["linkHidden"] is True
    assert other["state"]["otherAccount"] is True
    assert other["state"]["signedIn"] is False
    assert other["saveEnabled"] is True, "the click below was a real save attempt"
    assert other["saveRequests"] == [], "no save request may leave once another account is signed in"


def test_one_card_click_opens_exactly_one_tool_and_the_next_closes_it() -> None:
    steps = {row["label"]: row for row in run("selection")["steps"]}
    init = steps["init"]
    assert init["signedIn"] is True and init["built"] is True
    assert init["selected"] is None
    assert (init["speechHidden"], init["snsHidden"], init["meetingHidden"]) == (True, True, True)
    # One handler per card: a second binding would toggle twice inside one click
    # and the panel would never open for the user.
    assert init["speechClickHandlers"] == 1

    opened = steps["open_speech"]
    assert opened["selected"] == "speech"
    assert opened["speechHidden"] is False
    assert (opened["snsHidden"], opened["meetingHidden"]) == (True, True)
    assert opened["speechExpanded"] == "true"
    assert opened["activeCards"] == 1

    closed = steps["close_speech"]
    assert closed["selected"] is None
    assert (closed["speechHidden"], closed["snsHidden"], closed["meetingHidden"]) == (True, True, True)
    assert closed["speechExpanded"] == "false"

    assert steps["open_meeting"]["selected"] == "meeting"
    switched = steps["switch_to_sns"]
    assert switched["selected"] == "sns"
    assert switched["snsHidden"] is False
    assert switched["meetingHidden"] is True
    assert switched["speechHidden"] is True
    assert switched["activeCards"] == 1
    # Selecting a tool is a UI state: no API call beyond what init already made.
    # Opening a tool also reads the PC pairing once (the calm "connect your
    # computer" guidance); selecting never writes anything.
    assert set(run("selection")["endpoints"]) <= {
        "GET /api/auth/status", "GET /api/account/model-selection",
        "GET /api/projects", "GET /api/projects/p1/files",
        "GET /api/pc/pairings",
    }


def test_the_entry_css_holds_every_control_at_the_chat_touch_floor() -> None:
    """Chat's own rule is 44px for anything a finger hits (util-menu.css
    .util-tab/.util-generate). The card chooser, the login form and the tool
    actions are stated here so a later edit cannot shrink them back."""
    from pathlib import Path

    css = Path(__file__).resolve().parents[1].joinpath("static/council-app.css").read_text(encoding="utf-8")
    for selector in (
        ".council-card-select",
        ".council-form input,",
        ".council-generate,",
        ".council-badge-action",
        ".council-login",
        ".council-auth-close",
    ):
        assert selector in css, selector
    # The floor is declared for the form fields, both primary buttons (the login
    # link shares .council-login), the header action, the dialog close control and
    # the small controls in one place.
    assert css.count("min-height: 44px") >= 6, css.count("min-height: 44px")
    assert ":focus-visible" in css, "a keyboard user must see where the focus is"
    for breakpoint in ("max-width: 900px", "max-width: 390px", "min-width: 1200px"):
        assert breakpoint in css, breakpoint
    # One open tool takes the row, so a long textarea is not squeezed into a column.
    active = css[css.index(".council-card.active"):]
    assert "grid-column: 1 / -1" in active[:400]


def test_the_entry_borrows_chat_tokens_instead_of_restating_them() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "static" / "index.html").read_text(encoding="utf-8")
    css = (root / "static" / "council-app.css").read_text(encoding="utf-8")
    assert '/padiem-themes.css' in html, "the theme authority stays Chat's"
    assert "--council-bg: var(--page-bg, var(--bg))" in css
    assert "--council-accent: var(--accent)" in css
    # No colour literal may survive: a hard hex here would not follow the theme.
    assert not any(token in css for token in ("#fff", "#ffffff", "#1c1e26", "#3556c7")), "colour literal"


def test_the_login_uses_the_shared_login_entry_and_nothing_more() -> None:
    observation = run("auth")
    assert set(observation["endpoints"]) == {
        "GET /api/auth/status",
        # 2026-11-05: the signed-in account's stored AI tier is read once (#5222).
        "GET /api/account/model-selection",
        "GET /api/projects",
        "GET /api/projects/p1/files",
        "POST /api/chat/stream",
        "GET /api/pc/pairings",
    }
    # #10280: the page no longer posts credentials itself — the shared login entry
    # (with return_to) is the one login door.
    assert observation["loginAttempts"] == 0
    assert observation["alerts"] == []
    assert observation["pageErrors"] == []


def test_selection_returns_from_the_url_or_host_storage_and_refuses_anything_else() -> None:
    results = {row["label"]: row for row in run("auth_routing")["results"]}
    assert results["hash"]["selected"] == "meeting"
    assert results["hash"]["openBody"] == "councilMeetingBody"
    assert results["bare_hash"]["selected"] == "sns"
    assert results["remembered"]["selected"] == "speech"
    # A fragment or a stored value that names nothing in the tool set opens nothing:
    # the selection can never be steered to another surface.
    assert results["unknown_hash"]["selected"] is None
    assert results["unknown_hash"]["openBody"] == ""
    assert results["hostile_stored"]["selected"] is None
    assert run("auth_routing")["pageErrors"] == []
