"""#9407-5: sidebar owns exactly one scrollport, including expanded utility menu."""
from __future__ import annotations
import json
import pytest
from test_8954_03_sidebar_layout_browser import (
    OPEN_HISTORY_INIT, MEMBER, browser, local_url,
)

@pytest.mark.parametrize("width,height",((390,844),(1190,900),(1440,900),(1920,1080)))
def test_sidebar_alone_scrolls_and_last_excel_tool_remains_reachable(
        browser, local_url, width, height):
    page=browser.new_page(viewport={"width":width,"height":height})
    page.add_init_script(OPEN_HISTORY_INIT)
    page.route("**/api/auth/status",lambda route:route.fulfill(
        status=200,content_type="application/json",body=json.dumps(MEMBER)))
    try:
        page.goto(local_url+"?theme=padiem-glass",wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=10000)
        page.evaluate("document.getElementById('utilNavButton').click()")
        page.evaluate("""() => {
          const projects=document.getElementById('projectsSection');
          const history=document.getElementById('historySection');
          projects.hidden=false;projects.classList.remove('is-collapsed');
          history.hidden=false;history.classList.remove('is-collapsed');
          document.getElementById('projectsList').innerHTML=Array.from({length:10},(_,i)=>
            '<div class="project-row"><button type="button" class="project-item">Project '+i+'</button></div>').join('');
          document.getElementById('historyList').innerHTML=Array.from({length:20},(_,i)=>
            '<div class="history-row"><button type="button" class="history-item">History '+i+'</button></div>').join('');
          document.getElementById('projectsEmpty').hidden=true;
          document.getElementById('historyEmpty').hidden=true;
          document.getElementById('utilSubmenu').hidden=false;
        }""")
        if width<=920:
            page.evaluate("document.getElementById('mobileMenu').click()")
        result=page.evaluate("""() => {
          const selectors={sidebar:'#sidebar',workspace:'#workspaceNav',
            projects:'#projectsSection',historySection:'#historySection',
            historyList:'#historyList',submenu:'#utilSubmenu'};
          const out={};
          for(const [name,selector] of Object.entries(selectors)){
            const e=document.querySelector(selector),s=getComputedStyle(e);
            out[name]={overflow:s.overflowY,scroll:e.scrollHeight>e.clientHeight+1};
          }
          return out;
        }""")
        assert result["sidebar"]["overflow"]=="auto",result
        assert result["sidebar"]["scroll"],result
        for name in ("workspace","projects","historySection","historyList","submenu"):
            assert result[name]["overflow"]=="visible", (name,result)
            assert not result[name]["scroll"], (name,result)
        excel=page.locator("#utilSubmenu button").filter(has_text="엑셀").first
        assert excel.count()==1
        excel.evaluate("node => node.scrollIntoView({block:'center',inline:'nearest'})")
        geometry=excel.evaluate("""node => {
          const excel=node.getBoundingClientRect();
          const sidebar=document.getElementById('sidebar').getBoundingClientRect();
          return {excelTop:excel.top,excelBottom:excel.bottom,
                  sidebarTop:sidebar.top,sidebarBottom:sidebar.bottom};
        }""")
        assert geometry["excelTop"]>=geometry["sidebarTop"]-1,geometry
        assert geometry["excelBottom"]<=geometry["sidebarBottom"]+1,geometry
    finally:
        page.close()
