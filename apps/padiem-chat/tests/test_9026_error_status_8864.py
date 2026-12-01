"""#8864: terminal responses must not leave an empty work-status card."""
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"


@pytest.mark.parametrize("terminal", ("completed", "failed", "cancelled", "timed_out"))
def test_empty_terminal_status_is_removed_and_existing_outcome_kept(terminal):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        try:
            page.set_content("""<html lang="ko"><head></head><body>
              <article id="turn" data-lifecycle="streaming">
                <div class="assistant-body">
                  <span data-runtime-label>연결 오류</span>
                  <div class="assistant-content">결과</div>
                </div>
              </article>
            </body></html>""")
            page.add_script_tag(path=str(STATIC / "message-lifecycle.js"))
            page.evaluate("""() => {
              const article=document.getElementById('turn');
              window.PadiemChatLifecycle.renderTaskStatus(article);
            }""")
            assert page.locator("#turn .capability-kit").count() == 1
            page.evaluate("""(terminal) => {
              const article=document.getElementById('turn');
              article.dataset.lifecycle=terminal;
              window.PadiemChatLifecycle.renderTaskStatus(article);
            }""", terminal)
            assert page.locator("#turn .capability-kit").count() == 0
            assert page.locator("#turn [data-runtime-label]").inner_text() == "연결 오류"
            assert page.locator("#turn .assistant-content").inner_text() == "결과"
        finally:
            browser.close()


@pytest.mark.parametrize("theme,width", (
    ("light", 390), ("dark", 1440), ("padiem-glass", 390),
))
def test_retry_and_reference_code_have_at_least_eight_pixel_gap(theme, width):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 800})
        try:
            page.set_content(f"""<html data-theme="{theme}"><head></head><body>
              <section class="app-shell" data-state="chat">
                <div class="error-box">
                  <strong>답변을 불러오지 못했습니다</strong>
                  <p>다시 시도할 수 있습니다.</p>
                  <button class="retry-button">다시 시도</button><small class="error-code">참고 코드: timeout</small>
                </div>
              </section>
            </body></html>""")
            page.add_style_tag(path=str(STATIC / "padiem-chat-ui-polish.css"))
            margin = page.locator(".retry-button").evaluate(
                "(node) => parseFloat(getComputedStyle(node).marginInlineEnd)"
            )
            assert margin >= 8, (theme, width, margin)
        finally:
            browser.close()
