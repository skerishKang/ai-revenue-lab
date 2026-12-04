"""#9407-6: empty states cannot leak to the accessibility tree; collapse is self-named."""
from __future__ import annotations
import json
from pathlib import Path
import pytest
from test_9026_calendar_visual_browser import AUTH,calendar_browser,calendar_site

STATIC=Path(__file__).resolve().parents[1]/"static"


@pytest.mark.parametrize("width", (390,1190,1440,1920))
def test_signed_in_sidebar_empty_states_and_collapse_name(
        calendar_browser, calendar_site, width):
    page=calendar_browser.new_page(viewport={"width":width,"height":900})
    page.route("**/api/auth/status",lambda route:route.fulfill(
        status=200,content_type="application/json",body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site+"?theme=padiem-glass",wait_until="domcontentloaded")
        page.locator("#sidebarCollapseButton").wait_for(state="attached")
        if width<=920:
            page.evaluate("document.getElementById('mobileMenu').click()")
        signed_in=page.evaluate("""() => {
          const section=document.querySelector('.sidebar-account');
          return section?.dataset.accountState === 'signed_in';
        }""")
        if not signed_in:
            page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=15000)
        # An authenticated session loading its lists does not advertise a false
        # "nothing saved" announcement in the interim.
        status=page.evaluate("""() => {
          const p=document.getElementById('projectsEmpty'), h=document.getElementById('historyEmpty');
          return {projectHidden:p.hidden,historyHidden:h.hidden};
        }""")
        assert status["projectHidden"],status
        assert status["historyHidden"],status
        # Once data is visible the obsolete empty paragraphs stay hidden and
        # must not remain as accessible text.
        page.evaluate("""() => {
          const projects=document.getElementById('projectsSection');
          const history=document.getElementById('historySection');
          projects.hidden=false; history.hidden=false;
          projects.classList.remove('is-collapsed');
          history.classList.remove('is-collapsed');
          document.getElementById('projectsList').innerHTML=
            '<button class="project-item" type="button">Existing project</button>';
          document.getElementById('historyList').innerHTML=
            '<button class="history-item" type="button">Existing conversation</button>';
          document.getElementById('projectsEmpty').hidden=true;
          document.getElementById('historyEmpty').hidden=true;
        }""")
        snapshot=page.locator("#sidebar").aria_snapshot()
        assert "Existing project" in snapshot,snapshot
        assert "Existing conversation" in snapshot,snapshot
        assert "아직 프로젝트가 없습니다" not in snapshot,snapshot
        assert "저장된 대화가 없습니다" not in snapshot,snapshot
        for identifier in ("projectsEmpty","historyEmpty"):
            data=page.locator("#"+identifier).evaluate("""el => ({
              hidden:el.hidden,display:getComputedStyle(el).display,
              visible:el.getClientRects().length>0
            })""")
            assert data=={"hidden":True,"display":"none","visible":False},data
        collapse=page.locator("#sidebarCollapseButton")
        assert collapse.get_attribute("aria-label") == "사이드바 접기"
        assert collapse.get_attribute("aria-controls") is None
        if width>=921:
            assert collapse.aria_snapshot().strip()=='- button "사이드바 접기" [expanded]'
    finally:
        page.close()


def test_signed_in_pending_empty_states_are_explicitly_hidden_at_source():
    projects=(STATIC/"chat-project-module.js").read_text(encoding="utf-8")
    auth=(STATIC/"chat-auth-module.js").read_text(encoding="utf-8")
    html=(STATIC/"index.html").read_text(encoding="utf-8")
    assert "projectsEmpty.hidden = Boolean(deps.authState.authenticated);" in projects
    assert "projectsEmpty.hidden = !deps.projectsReady || projects.length !== 0;" in projects
    assert "deps.historyEmpty.hidden = true;" in auth
    assert 'id="sidebarCollapseButton" type="button" aria-expanded="true"' in html
    assert 'aria-label="사이드바 접기"' in html
    assert '<span aria-hidden="true">⇤</span>' in html
