"""#8867: search result highlighting is literal, accessible and owner-scoped."""
import pytest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"


@pytest.mark.parametrize("width,theme", [(390,"light"),(390,"dark"),(1440,"padiem-glass")])
def test_search_terms_are_emphasized_without_html_or_extra_requests(width, theme):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width":width,"height":800})
        try:
            page.set_content("<html lang='ko'><body><button id='sidebarSearchButton'></button><section id='historySection'><div id='historyList'></div></section></body></html>")
            page.evaluate("""(theme) => {
              document.documentElement.dataset.theme=theme;
              window.__opened=null;
              window.__requests=[];
              window.PadiemSharedTooltip={label() {}};
              window.PadiemChatConversationOpener={open(id) { window.__opened=id; }};
              window.PadiemProductCapabilities={get() {return {auth:{loaded:true,authenticated:true,historyReady:true}};}};
              window.fetch=async (url) => {
                window.__requests.push(String(url));
                return {ok:true,json:async () => ({conversations:[
                  {id:'chat_'+'a'.repeat(32),title:'2026 예산 검토 예산',snippet:'예산 재검토 진행'},
                  {id:'chat_'+'b'.repeat(32),title:'<img src=x onerror=alert(1)> 예산',snippet:'파일 내 예산 자료'},
                  ...Array.from({length:12},(_,i)=>({id:'chat_'+(i+16).toString(16).padStart(32,'0'),title:'예산 '+i,snippet:'내용 예산 확인'}))
                ]})};
              };
            }""",theme)
            page.add_script_tag(path=str(STATIC/"conversation-search.js"))
            page.locator("#sidebarSearchButton").click()
            page.locator("#conversationSearchInput").fill("예산")
            hit=page.locator(".conversation-search-hit")
            assert hit.count() == 14 or hit.first.wait_for(state="visible") is None
            assert hit.count()==14
            first=hit.first
            assert first.locator(".conversation-search-title strong").all_inner_texts()==["예산","예산"]
            assert first.locator(".conversation-search-snippet strong").all_inner_texts()==["예산"]
            assert hit.nth(1).locator("img").count()==0
            assert "<img src=x" in hit.nth(1).locator(".conversation-search-title").inner_text()
            assert page.evaluate("window.__requests.length")==1
            first.click()
            assert page.evaluate("window.__opened")=='chat_'+'a'*32
            page.locator("#conversationSearchInput").fill("")
            assert page.locator(".conversation-search-hit").count()==0
        finally:
            browser.close()
