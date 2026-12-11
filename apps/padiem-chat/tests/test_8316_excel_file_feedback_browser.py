"""Excel file feedback must reflect the current selection, not a prior missing file."""
from __future__ import annotations

import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"


@pytest.fixture
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _page(playwright, url, *, width=1440, theme="padiem-glass"):
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": width, "height": 950},
                            reduced_motion="reduce")

    def route_request(route):
        request_url = route.request.url
        if not request_url.startswith(url.rsplit("/", 1)[0] + "/"):
            return route.abort()
        if "/api/auth/status" in request_url:
            return route.fulfill(json={
                "ready": True, "authenticated": True,
                "user": {"email": "qa@padiem.local", "name": "QA"},
                "session_state": "active", "shared_login_enabled": False,
                "shared_session_present": False, "status_reachable": True,
                "history_ready": True, "project_files_ready": True,
                "model_requires_session": False,
            })
        if "/api/" in request_url:
            return route.fulfill(status=404, json={"ok": False})
        return route.continue_()

    page.route("**/*", route_request)
    page.goto(f"{url}?theme={theme}", wait_until="load")
    page.wait_for_timeout(2200)
    return browser, page


def test_valid_excel_selection_clears_missing_file_feedback(site, tmp_path):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.active.append(["Item", "Amount"])
    workbook.active.append(["Sample", 42])
    stream = BytesIO()
    workbook.save(stream)
    with sync_playwright() as playwright:
        browser, page = _page(playwright, site)
        try:
            page.evaluate("location.hash = '#util/excel'")
            form = page.locator("#utilToolForm-excel")
            form.wait_for(state="visible")
            file_input = form.locator('input[type="file"]')
            form.evaluate("form => form.requestSubmit()")
            assert file_input.get_attribute("aria-invalid") == "true"
            assert page.locator(".util-excel-status").is_visible()
            file_input.set_input_files({
                "name": "sample.xlsx",
                "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "buffer": stream.getvalue(),
            })
            page.screenshot(path=tmp_path / "excel-selected.png", full_page=True)
            assert file_input.get_attribute("aria-invalid") != "true"
            assert not page.locator(".util-excel-status").is_visible()
            assert not form.locator(".util-excel-note").first.is_visible()
            file_input.set_input_files([])
            assert form.locator(".util-excel-note").first.is_visible()
        finally:
            browser.close()

@pytest.mark.parametrize("width,theme", ((390, "light"), (390, "dark"), (1440, "padiem-glass")))
def test_file_picker_is_localized_and_review_waits_for_attachment(site, width, theme):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser, page = _page(playwright, site, width=width, theme=theme)
        try:
            page.evaluate("location.hash = '#util/excel'")
            form = page.locator("#utilToolForm-excel")
            form.wait_for(state="visible")
            file_input = form.locator('input[type="file"]')
            picker = form.locator(".util-excel-file-picker")
            submit = form.locator('button[type="submit"]')
            assert file_input.is_hidden()
            assert picker.is_visible()
            assert picker.get_attribute("role") == "button"
            assert not submit.is_enabled()
            # #9287(873bdc02d): 안내 문구는 대표 확인 문구로 바뀌어 결과 칸은
            # "엑셀 파일"로 형식을 알리고, 실제 확장자는 파일 칸에서 배운다.
            assert "엑셀 파일을 선택하고 검토를 시작하면" in page.locator(".util-result-output").inner_text()
            assert ".xlsx" in form.inner_text()
            with page.expect_file_chooser() as chooser:
                picker.click()
            chooser.value.set_files({
                "name": "review-fixture.xlsx",
                "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "buffer": b"not-a-workbook",
            })
            assert submit.is_enabled()
            assert "review-fixture.xlsx" in form.locator(".util-excel-file-chosen").inner_text()
            file_input.set_input_files([])
            assert not submit.is_enabled()
            with page.expect_file_chooser() as keyboard_chooser:
                picker.focus()
                picker.press("Enter")
            keyboard_chooser.value.set_files({
                "name": "keyboard-fixture.xlsx",
                "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "buffer": b"not-a-workbook",
            })
            assert "keyboard-fixture.xlsx" in form.locator(".util-excel-file-chosen").inner_text()
            page.evaluate("""() => {
                const input = document.querySelector('#utilToolForm-excel .util-excel-file-picker');
                const transfer = new DataTransfer();
                transfer.items.add(new File(['fixture'], 'dropped.xlsx', {
                    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                }));
                input.dispatchEvent(new DragEvent('drop', {
                    bubbles: true, cancelable: true, dataTransfer: transfer
                }));
            }""")
            assert submit.is_enabled()
            assert "dropped.xlsx" in form.locator(".util-excel-file-chosen").inner_text()
        finally:
            browser.close()
