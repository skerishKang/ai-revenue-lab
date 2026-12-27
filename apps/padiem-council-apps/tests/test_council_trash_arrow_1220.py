# -*- coding: utf-8 -*-
"""261220 의원3종 작은 수리 묶음.

(A) SNS 사진 지우기를 30일 휴지통에 맞춘다 — 줄 아래 확인 줄, 지운 뒤
    되돌리기 안내 줄, 같은 자리 복귀 + roster/미리보기 다시 그리기, 실패 띠.
(B) 활동집 기록 줄의 ↑↓ 화살표를 44px 칸 가운데(가로·세로)에 둔다 — 다섯 스타일.
"""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from _council_module import run
from test_8778_design_fix2 import STYLES, StaticHandler
from test_8778_design_fix3 import fake_files, open_case, open_tool, set_style

ROOT = Path(__file__).resolve().parents[1]
PORT = 9464
PHOTO = (ROOT / "static/assets/sns-card.jpg").read_bytes()


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{PORT}/apps/council/"
    server.shutdown()
    server.server_close()


# ── (A) harness: fake backend + real static/council-app.js ─────────────────


def test_photo_delete_confirm_line_shows_name_and_cancel_sends_no_delete():
    obs = run("photo_trash")
    assert obs["confirmText"] == "'둘째.png' 사진을 지울까요?", obs
    assert obs["confirmButtons"] == ["지우기", "취소"], obs
    assert obs["confirmBelowRow"] is True, obs
    assert obs["deletesAfterRemoveClick"] == 0, obs
    assert obs["namesWhileConfirm"] == ["첫째.png", "둘째.png", "셋째.png"], obs
    assert obs["afterCancel"] == {
        "deletes": 0,
        "confirmGone": True,
        "names": ["첫째.png", "둘째.png", "셋째.png"],
    }, obs


def test_photo_delete_goes_to_trash_with_notice_and_roster_rewrite():
    obs = run("photo_trash")
    after = obs["afterDelete"]
    assert obs["previewBefore"]["hidden"] is False, obs
    assert obs["previewBefore"]["names"] == ["첫째.png", "둘째.png", "셋째.png"], obs
    assert after["deletes"] == 3, after
    assert after["deleteUrl"] == "/api/projects/p1/files/" + obs["targetId"], after
    assert after["names"] == ["첫째.png", "셋째.png"], after
    assert after["count"] == "2장", after
    assert after["roster"] == ["첫째.png", "셋째.png"], after
    assert after["rosterWritesDelta"] == 1, after
    assert after["noticeText"] == "사진을 지웠습니다. 30일 동안 되돌릴 수 있습니다.", after
    assert after["noticeHidden"] is False, after
    assert after["undoPresent"] is True, after
    assert after["confirmGone"] is True, after
    assert after["trashedStored"] is True, after
    assert after["preview"]["names"] == ["첫째.png", "셋째.png"], after


def test_photo_restore_returns_same_position_and_rewrites_roster_and_preview():
    obs = run("photo_trash")
    restored = obs["afterRestore"]
    assert restored["restores"] == 1, restored
    assert restored["restoreUrl"] == (
        "/api/projects/p1/files/" + obs["targetId"] + "/restore"
    ), restored
    assert restored["restoreCredentials"] == "include", restored
    assert restored["names"] == ["첫째.png", "둘째.png", "셋째.png"], restored
    assert restored["roster"] == ["첫째.png", "둘째.png", "셋째.png"], restored
    assert restored["rosterWritesDelta"] == 1, restored
    assert restored["noticeHidden"] is True, restored
    assert restored["trashedStored"] is False, restored
    assert restored["storedAgain"] is True, restored
    assert restored["preview"]["names"] == ["첫째.png", "둘째.png", "셋째.png"], restored


def test_photo_restore_failure_shows_failure_band_and_retry_recovers():
    obs = run("photo_trash")
    failure = obs["failure"]
    assert failure["restoreCalls"] == 1, failure
    assert failure["text"] == "사진을 되돌리지 못했습니다. 잠시 후 다시 시도해 주세요.", failure
    assert failure["hidden"] is False, failure
    assert failure["tone"] == "error", failure
    assert failure["errorClass"] is True, failure
    assert failure["bandClass"] is True, failure
    assert failure["retryLabel"] == "다시 시도", failure
    assert failure["namesStillMissing"] == ["첫째.png", "셋째.png"], failure
    assert failure["roster"] == ["첫째.png", "셋째.png"], failure
    retried = obs["afterRetry"]
    assert retried["restores"] == 2, retried
    assert retried["names"] == ["첫째.png", "둘째.png", "셋째.png"], retried
    assert retried["roster"] == ["첫째.png", "둘째.png", "셋째.png"], retried
    assert retried["preview"]["names"] == ["첫째.png", "둘째.png", "셋째.png"], retried
    assert retried["noticeHidden"] is True, retried


# ── (A) browser: confirm line, notice line, preview, failure band ──────────


def open_sns_case(browser, url, *, width=1280, restore_fail=False):
    ctx = browser.new_context(
        viewport={"width": width, "height": 900 if width > 500 else 844},
        locale="ko-KR", reduced_motion="reduce",
    )
    ctx.add_init_script("localStorage.removeItem('padiem-council-tool')")
    roster = {
        "version": 2,
        "photos": [
            {"fileId": "im1", "name": "현장1.jpg", "position": "auto"},
            {"fileId": "im2", "name": "현장2.jpg", "position": "auto"},
            {"fileId": "im3", "name": "현장3.jpg", "position": "auto"},
        ],
    }
    files = [
        {"id": "im1", "name": "현장1.jpg", "media_type": "image/jpeg", "doc_kind": "", "content_chars": 0, "text": ""},
        {"id": "im2", "name": "현장2.jpg", "media_type": "image/jpeg", "doc_kind": "", "content_chars": 0, "text": ""},
        {"id": "im3", "name": "현장3.jpg", "media_type": "image/jpeg", "doc_kind": "", "content_chars": 0, "text": ""},
        {"id": "roster", "name": "SNS 사진 구성.json", "media_type": "application/json", "doc_kind": "",
         "content_chars": 100, "text": json.dumps(roster, ensure_ascii=False)},
    ]
    by_id = {f["id"]: f for f in files}
    calls = {"delete": [], "restore": [], "roster_puts": []}

    def meta(f): return {k: v for k, v in f.items() if k != "text"}

    def mock(route):
        request = route.request
        path = request.url.split("?", 1)[0].split("://", 1)[-1].partition("/")[2]
        method = request.method
        if path == "api/chat/stream":
            body = ("data: " + json.dumps({"delta": "첫 문단입니다.\n\n둘째 문단입니다."}, ensure_ascii=False)
                    + '\n\nevent: done\ndata: {"done":true}\n\n')
            route.fulfill(status=200, content_type="text/event-stream", body=body)
            return
        if path == "api/auth/status":
            data = {"authenticated": True, "member_grade": "pro", "user": {"name": "시험"},
                    "methods": {"password": True, "google": False}}
        elif path == "api/account/model-selection":
            data = {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"}
        elif path == "api/projects": data = {"projects": [{"id": "test-council", "name": "의원3종"}]}
        elif path == "api/projects/test-council/files":
            if method == "POST":
                body = json.loads(request.post_data or "{}"); fid = "r" + str(len(files) + 1)
                f = {"id": fid, "name": body.get("name", ""), "media_type": body.get("media_type", "text/plain"), "doc_kind": "", "content_chars": len(body.get("text", "")), "text": body.get("text", "")}
                files.append(f); by_id[fid] = f
                if f["name"] == "SNS 사진 구성.json": calls["roster_puts"].append(json.loads(f["text"]))
                data = {"file": meta(f)}
            else:
                data = {"files": [meta(f) for f in files]}
        elif path.startswith("api/projects/test-council/files/") and path.endswith("/restore") and method == "POST":
            fid = path.split("/")[-2]
            calls["restore"].append(fid)
            if restore_fail:
                route.fulfill(status=409, content_type="application/json",
                              body=json.dumps({"error": {"code": "project_file_trash_expired"}},
                                              ensure_ascii=False))
                return
            f = by_id.get(fid)
            if f is None:
                route.fulfill(status=404, content_type="application/json", body="{}")
                return
            if not any(x["id"] == fid for x in files):
                files.append(f)
            data = {"file": meta(f)}
        elif path.startswith("api/projects/test-council/files/") and path.endswith("/original"):
            route.fulfill(status=200, content_type="image/jpeg", body=PHOTO)
            return
        elif path.startswith("api/projects/test-council/files/"):
            fid = path.split("/")[-2] if path.endswith("/permanent") else path.split("/")[-1]
            f = by_id.get(fid)
            if method == "DELETE":
                if f and f["name"] != "SNS 사진 구성.json": calls["delete"].append(fid)
                for i, x in enumerate(files):
                    if x["id"] == fid:
                        files.pop(i)
                        break
                route.fulfill(status=204, body="")
                return
            if f and f["name"] == "SNS 사진 구성.json":
                data = {"file": {"id": fid, "name": f["name"], "content": f["text"]}}
            else:
                data = {"file": {"id": fid, "content": f["text"] if f else "",
                                 "text": f["text"] if f else ""}}
        else:
            data = {"ok": True, "items": [], "links": []}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(data, ensure_ascii=False))

    ctx.route("**/api/**", mock)
    page = ctx.new_page()
    page.set_default_timeout(5000)
    page.goto(url, wait_until="load")
    page.wait_for_timeout(350)
    return ctx, page, calls, files


def test_sns_photo_delete_confirm_and_restore_ui_at_1280_and_390(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (1280, 390):
                ctx, page, calls, files = open_sns_case(browser, url, width=width)
                try:
                    open_tool(page, "sns")
                    rows = page.locator(".council-photo-item")
                    rows.first.wait_for(state="visible")
                    assert rows.count() == 3, (width, rows.count())
                    rows.nth(1).locator(".council-photo-remove").click()
                    confirm = page.locator(".council-photo-confirm")
                    confirm.wait_for(state="visible")
                    row_box = rows.nth(1).bounding_box()
                    confirm_box = confirm.bounding_box()
                    assert confirm_box["y"] >= row_box["y"] + row_box["height"] - 1, (width, row_box, confirm_box)
                    assert confirm_box["y"] <= row_box["y"] + row_box["height"] + 24, (width, row_box, confirm_box)
                    assert confirm.locator(".council-photo-confirm-text").inner_text() == (
                        "'현장2.jpg' 사진을 지울까요?"
                    )
                    assert [b.inner_text() for b in confirm.locator("button").all()] == ["지우기", "취소"]
                    confirm.get_by_role("button", name="취소").click()
                    assert page.locator(".council-photo-confirm").count() == 0, width
                    assert calls["delete"] == [], (width, calls)

                    # Generation makes the preview visible through the real path.
                    page.locator("#councilSnsForm [name=event]").fill("주민 행사")
                    page.locator("#councilSnsForm [name=content]").fill("행사 내용")
                    page.locator("#councilSnsGenerate").click()
                    preview = page.locator("#councilSnsPreview")
                    preview.wait_for(state="visible")
                    assert preview.locator(".council-preview-photo").count() == 3, width

                    rows.nth(1).locator(".council-photo-remove").click()
                    page.locator(".council-photo-confirm .council-photo-confirm-yes").click()
                    notice = page.locator("#councilSnsPhotoTrashNotice")
                    notice.wait_for(state="visible")
                    assert rows.count() == 2, width
                    assert page.locator(".council-photo-name").all_inner_texts() == ["현장1.jpg", "현장3.jpg"], width
                    assert calls["delete"] == ["im2"], (width, calls)
                    assert notice.locator(".council-photo-trash-undo").inner_text() == "되돌리기"
                    assert "사진을 지웠습니다. 30일 동안 되돌릴 수 있습니다." in notice.inner_text()
                    bundle_box = page.locator("#councilSnsPhotoBox").bounding_box()
                    notice_box = notice.bounding_box()
                    assert notice_box["y"] >= bundle_box["y"] + bundle_box["height"] - 1, (
                        width, bundle_box, notice_box)
                    assert preview.locator(".council-preview-photo").count() == 2, width
                    assert [p["name"] for p in calls["roster_puts"][-1]["photos"]] == [
                        "현장1.jpg", "현장3.jpg"], width

                    puts_before = len(calls["roster_puts"])
                    notice.locator(".council-photo-trash-undo").click()
                    page.wait_for_function(
                        "() => document.querySelectorAll('.council-photo-item').length === 3")
                    assert calls["restore"] == ["im2"], (width, calls)
                    assert page.locator(".council-photo-name").all_inner_texts() == [
                        "현장1.jpg", "현장2.jpg", "현장3.jpg"], width
                    assert preview.locator(".council-preview-photo").count() == 3, width
                    assert len(calls["roster_puts"]) == puts_before + 1, (width, calls)
                    assert [p["name"] for p in calls["roster_puts"][-1]["photos"]] == [
                        "현장1.jpg", "현장2.jpg", "현장3.jpg"], width
                    assert notice.is_hidden(), width
                finally:
                    ctx.close()
        finally:
            browser.close()


def test_sns_photo_restore_failure_band_at_390(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx, page, calls, files = open_sns_case(browser, url, width=390, restore_fail=True)
        try:
            open_tool(page, "sns")
            rows = page.locator(".council-photo-item")
            rows.first.wait_for(state="visible")
            rows.nth(1).locator(".council-photo-remove").click()
            page.locator(".council-photo-confirm .council-photo-confirm-yes").click()
            notice = page.locator("#councilSnsPhotoTrashNotice")
            notice.wait_for(state="visible")
            notice.locator(".council-photo-trash-undo").click()
            page.wait_for_function(
                "() => document.querySelector('#councilSnsPhotoTrashNotice').classList.contains('council-notice-error')")
            assert calls["restore"] == ["im2"], calls
            assert "사진을 되돌리지 못했습니다" in notice.inner_text()
            assert notice.evaluate("e => e.dataset.tone") == "error"
            assert notice.evaluate("e => e.classList.contains('council-tool-notice')") is True
            assert notice.locator(".council-notice-retry").inner_text() == "다시 시도"
            assert "!" in notice.evaluate("e => getComputedStyle(e, '::before').content")
            assert rows.count() == 2
        finally:
            ctx.close()
            browser.close()


# ── (B) Playwright: arrow glyph center == 44px button center (±2px) ────────


def test_archive_move_arrows_centered_390_and_1280_five_styles(url):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for width in (390, 1280):
                for style in STYLES:
                    ctx, page = open_case(browser, url, width=width, files=fake_files("meeting", 4))
                    try:
                        open_tool(page, "meeting")
                        page.locator("#councilMeetingTabBook").click()  # #10580: 활동집 tab
                        set_style(page, style)
                        page.locator(".council-archive-item .council-record-move").first.wait_for(state="visible")
                        page.wait_for_timeout(80)
                        metrics = page.evaluate("""() => {
                          const out = [];
                          for (const btn of document.querySelectorAll('.council-archive-item .council-record-move')) {
                            const b = btn.getBoundingClientRect();
                            const range = document.createRange();
                            range.selectNodeContents(btn);
                            const g = range.getBoundingClientRect();
                            const s = getComputedStyle(btn);
                            out.push({
                              text: btn.textContent.trim(),
                              dx: Math.abs((g.left + g.right) / 2 - (b.left + b.right) / 2),
                              dy: Math.abs((g.top + g.bottom) / 2 - (b.top + b.bottom) / 2),
                              gw: g.width, gh: g.height, bw: b.width, bh: b.height,
                              display: s.display, align: s.alignItems, justify: s.justifyContent,
                              textAlign: s.textAlign, padding: s.padding,
                            });
                          }
                          return out;
                        }""")
                        assert len(metrics) >= 4, (width, style, metrics)
                        for m in metrics:
                            assert m["bw"] >= 44 and m["bh"] >= 44, (width, style, m)
                            assert m["gw"] > 0 and m["gh"] > 0, (width, style, m)
                            assert m["dx"] <= 2.0, (width, style, m, metrics)
                            assert m["dy"] <= 2.0, (width, style, m, metrics)
                    finally:
                        ctx.close()
        finally:
            browser.close()
