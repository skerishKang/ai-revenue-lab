"""#8884: browser-visible PC file picker states without calling a real PC."""
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
COUNCIL_STATIC = STATIC.parents[1] / "padiem-council-apps" / "static"


@pytest.mark.parametrize("static,width", [
    (STATIC, 390), (STATIC, 1440),
    (COUNCIL_STATIC, 390), (COUNCIL_STATIC, 1440),
])
def test_pc_file_picker_selection_and_folder_path(static, width):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 900})
        try:
            page.set_content("<html lang='ko'><head></head><body></body></html>")
            page.add_style_tag(content="""
                :root {
                  --line: #b9c2d1; --text: #233; --muted: #556;
                  --surface: #fff; --card-border: #abc;
                  --input-border-strong: #ccd; --radius-sm: 8px;
                  --radius-md: 16px; --radius-pill: 999px;
                  --pc-file-exchange-overlay-dim: rgba(0,0,0,.4);
                  --pc-file-exchange-dark-panel: #fff;
                  --pc-file-exchange-shadow: 0 8px 24px rgba(0,0,0,.2);
                  --tint: #ecf0f6;
                }
            """)
            page.add_style_tag(path=str(static / "pc-file-exchange.css"))
            page.evaluate("""() => {
                window.__pcPath = '.';
                window.__pcOp = '';
                window.__picked = null;
                window.__fetchedPath = null;
                window.__padiemLocale = {text: (key) => ({
                    'pc-exchange-contents': '이 폴더의 내용',
                    'pc-exchange-open-file': '이 파일 열기',
                    'pc-exchange-close': '닫기',
                }[key] || key)};
                window.fetch = async (url, init = {}) => {
                    const path = String(url).split('?')[0];
                    const reply = (data) => ({
                        status: 200, ok: true, json: async () => data
                    });
                    if (path === '/api/pc/browse') {
                        window.__pcOp = 'browse';
                        window.__pcPath = JSON.parse(init.body).path;
                        return reply({ok: true, dispatch_id: 'fixture', run_id: 'fixture'});
                    }
                    if (path === '/api/pc/fetch') {
                        window.__pcOp = 'fetch';
                        window.__fetchedPath = JSON.parse(init.body).path;
                        return reply({ok: true, dispatch_id: 'fixture', run_id: 'fixture'});
                    }
                    if (path === '/api/pc/result') {
                        if (window.__pcOp === 'fetch') return reply({
                            ok: true, state: 'ready', content_kind: 'text',
                            content: 'fixture', file_id: 'file_fixture', size_bytes: 8
                        });
                        const longName = '2026년도-상반기-사업부별-정산-자료-'.repeat(4) + '.xlsx';
                        const items = window.__pcPath === '.'
                            ? [{name:'분기', kind:'folder'}, {name:longName, kind:'file', size_bytes:4096}]
                            : window.__pcPath === '분기'
                            ? [{name:'2026',kind:'folder'}]
                            : [{name:'보고서.xlsx',kind:'file',size_bytes:200}];
                        return reply({ok: true, state:'ready', items, total: items.length, has_more:false});
                    }
                    return reply({ok:false});
                };
            }""")
            page.add_script_tag(path=str(static / "pc-file-exchange.js"))
            page.evaluate("() => window.PadiemPcFileExchange.open({onSelect: file => window.__picked = file})")
            initial_files = page.locator('.pc-exchange-entry[data-kind="file"]')
            initial_files.first.wait_for(state="visible")
            pick = page.locator(".pc-exchange-pick")
            assert pick.is_visible(), "The import action should not be hidden before selection"
            assert not pick.is_enabled()
            assert "📁" in page.locator('.pc-exchange-entry[data-kind="folder"]').first.inner_text()
            assert "📄" in initial_files.first.inner_text()
            name = initial_files.locator(".pc-exchange-name").first
            style = name.evaluate("(el) => ({ellipsis:getComputedStyle(el).textOverflow,whiteSpace:getComputedStyle(el).whiteSpace})")
            assert style == {"ellipsis": "ellipsis", "whiteSpace": "nowrap"}
            button_rect = initial_files.first.bounding_box()
            name_rect = name.bounding_box()
            assert name_rect["x"] >= button_rect["x"]
            assert name_rect["x"] + name_rect["width"] <= button_rect["x"] + button_rect["width"] + 1

            initial_files.first.click()
            current = page.locator('.pc-exchange-entry[data-kind="file"]').first
            assert current.get_attribute("aria-pressed") == "true"
            assert "✓" in current.locator(".pc-exchange-mark").inner_text()
            assert pick.is_enabled()

            page.locator('.pc-exchange-entry[data-kind="folder"]').first.click()
            page.locator('.pc-exchange-entry[data-kind="folder"]').first.wait_for(state="visible")
            page.locator('.pc-exchange-entry[data-kind="folder"]').first.click()
            nested = page.locator('.pc-exchange-entry[data-kind="file"]')
            nested.first.wait_for(state="visible")
            assert page.locator(".pc-exchange-folder-label").inner_text() == "분기/2026"
            nested.first.click()
            pick.click()
            page.wait_for_function("window.__picked !== null")
            assert page.evaluate("window.__fetchedPath") == "분기/2026/보고서.xlsx"
            assert page.evaluate("window.__picked.name") == "보고서.xlsx"
        finally:
            browser.close()
