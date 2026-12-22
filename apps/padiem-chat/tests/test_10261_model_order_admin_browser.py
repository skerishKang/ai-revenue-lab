"""#10261 관리자 모델 순서 화면 headless 브라우저 시험 (합성 이름만)."""
from __future__ import annotations

import copy
import re

import pytest

from _support.model_order_browser import (
    DEFAULTS, GRADES, HISTORY, MODEL_A, MODEL_B, MODEL_C, MODEL_D, MODEL_OFF,
    MODELS, PROVIDER, STORED, Fixture, _card, _click_and_confirm, _item,
    _model_row, _open, _order_codes, start_server, stop_server, sync_playwright,
)

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")


_SERVER = None


@pytest.fixture(scope="module", autouse=True)
def _server():
    global _SERVER
    _SERVER = start_server()
    yield _SERVER
    stop_server()
    _SERVER = None


def test_move_up_and_save_sends_the_new_order_and_keeps_focus():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            second = _item(page, "free", MODEL_B)
            second.get_by_role("button", name="모델 베타 위로 옮기기").click()
            codes = _order_codes(page, "free")
            assert codes == [MODEL_B, MODEL_A]
            active = page.evaluate("document.activeElement && document.activeElement.getAttribute('aria-label')")
            assert active and "모델 베타" in active
            _click_and_confirm(page, "#modelOrderSaveBtn")
            assert fixture.order_posts, "no POST"
            post = fixture.order_posts[-1]
            assert post["expected_version"] == 2
            assert post["grades"] == {"free": {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": [MODEL_C]}}
            assert "저장했습니다. 다음 질문부터 바로 적용됩니다" in page.locator("#modelOrderNotice").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_temporarily_disable_and_enable_and_zero_enabled_warning():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            assert "꺼짐" in _item(page, "free", MODEL_A).inner_text()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            assert "켜진 모델이 하나 이상 있어야 저장할 수 있습니다" in _card(page, "free").inner_text()
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 켜기").click()
            assert not page.locator("#modelOrderSaveBtn").is_disabled()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            post = fixture.order_posts[-1]
            assert post["grades"]["free"]["disabled"] == [MODEL_B]
            assert post["grades"]["free"]["order"] == [MODEL_A, MODEL_B]
            ctx.close()
        finally:
            browser.close()


def test_apply_same_order_to_all_grades_shows_each_grade_then_saves():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _card(page, "free").get_by_role("button", name=re.compile("모든 등급에 똑같이 적용")).click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert confirm.locator(".model-order-diff-grade").count() == 5
            assert "다음 질문부터 바로 적용됩니다" in confirm.inner_text()
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(200)
            post = fixture.order_posts[-1]
            assert set(post["grades"]) == set(GRADES)
            for grade in GRADES:
                assert post["grades"][grade]["order"] == [MODEL_B, MODEL_A]
            ctx.close()
        finally:
            browser.close()


def test_image_order_can_be_added_and_reordered():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            images = _card(page, "plus").locator(".model-order-images")
            images.locator("summary").click()
            select = images.locator('select[data-role="image-add-select"]')
            options = select.locator("option").all_inner_texts()
            assert any(MODEL_C in item for item in options) and any(MODEL_D in item for item in options)
            assert not any(MODEL_A in item for item in options)
            select.select_option(MODEL_C)
            images.locator('button[data-action="image-add"]').click()
            _card(page, "plus").locator(".model-order-images").locator("summary").click()
            select = _card(page, "plus").locator('select[data-role="image-add-select"]')
            select.select_option(MODEL_D)
            _card(page, "plus").locator('button[data-action="image-add"]').click()
            _card(page, "plus").locator(".model-order-images").locator("summary").click()
            _item_image = _card(page, "plus").locator(".model-order-image-list li.model-order-item")
            assert _item_image.locator("code").all_text_contents() == [MODEL_C, MODEL_D]
            _card(page, "plus").locator(".model-order-images").get_by_role(
                "button", name="모델 델타 사진용 순서 위로 옮기기").click()
            codes = _card(page, "plus").locator(".model-order-image-list li.model-order-item code").all_text_contents()
            assert codes == [MODEL_D, MODEL_C]
            _click_and_confirm(page, "#modelOrderSaveBtn")
            assert fixture.order_posts[-1]["grades"]["plus"]["image_order"] == [MODEL_D, MODEL_C]
            ctx.close()
        finally:
            browser.close()


def test_revert_shows_kst_time_and_before_after_then_reverts():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.locator("#modelOrderHistory summary").click()
            history = page.locator("#modelOrderHistoryBody")
            text = history.text_content()
            assert "2026-12-21 09:30 KST" in text
            history.locator('button[data-action="revert"]').first.click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert confirm.locator(".model-order-diff-grade").count() == 5
            assert "되돌리면 다음 질문부터 바로 적용됩니다" in confirm.inner_text()
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(200)
            assert fixture.revert_posts and fixture.revert_posts[-1] == {
                "expected_version": 2, "history_version": 1}
            assert "이전 순서로 되돌렸습니다" in page.locator("#modelOrderNotice").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_conflict_keeps_draft_and_reload_is_explicit():
    fixture = Fixture()
    fixture.force_conflict = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            notice = page.locator("#modelOrderNotice")
            assert "그사이 순서가 바뀌었습니다. 새로 불러온 뒤 다시 바꿔 주세요" in notice.inner_text()
            assert "바꾸던 내용은 그대로 남아 있습니다" in notice.inner_text()
            codes = _order_codes(page, "free")
            assert codes == [MODEL_B, MODEL_A]
            before = fixture.order_get_count
            notice.get_by_role("button", name="새로 불러오기").click()
            page.wait_for_timeout(250)
            assert fixture.order_get_count > before
            codes = _order_codes(page, "free")
            assert codes == [MODEL_A, MODEL_B]
            ctx.close()
        finally:
            browser.close()


def test_retired_skipped_models_are_announced():
    fixture = Fixture()
    fixture.skipped = [{"grade": "free", "model_id": "maker-x/retired-model", "reason": "model_not_registered"}]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            text = page.locator("#modelOrderNotice").inner_text()
            assert "건너뛴 모델이 있습니다" in text
            assert "maker-x/retired-model" in text
            ctx.close()
        finally:
            browser.close()


def test_corrupt_file_recovery_needs_extra_confirmation():
    fixture = Fixture()
    fixture.status = "unreadable"
    fixture.reason = "model_order_unreadable"
    fixture.stored = {}
    fixture.version = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="ko-KR")
            page = ctx.new_page()
            dialogs = []
            accept_dialog = [False]
            page.on("dialog", lambda d: (dialogs.append(d.message),
                                         d.accept() if accept_dialog[0] else d.dismiss()))
            page.route(re.compile(r".*/api/.*$"), fixture.handle)
            page.goto(_SERVER.base + "/admin-models.html", wait_until="domcontentloaded")
            page.locator(".model-order-grade").first.wait_for(state="visible", timeout=15000)
            notice = page.locator("#modelOrderNotice")
            assert "저장된 순서 파일이 깨져 있습니다" in notice.inner_text()
            notice.get_by_role("button", name="기본 순서로 복구 저장").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert "깨진 순서 파일은 옆에 이름을 바꿔 남기고" in confirm.inner_text()
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(150)
            assert dialogs and "깨진 순서 파일" in dialogs[0]
            assert fixture.order_posts == []
            accept_dialog[0] = True
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(200)
            assert fixture.order_posts[-1]["recover"] is True
            assert fixture.order_posts[-1]["expected_version"] == 0
            ctx.close()
        finally:
            browser.close()


def test_server_unreachable_is_not_shown_as_default_order():
    fixture = Fixture()
    fixture.fail_order_get = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="ko-KR")
            page = ctx.new_page()
            page.route(re.compile(r".*/api/.*$"), fixture.handle)
            page.goto(_SERVER.base + "/admin-models.html", wait_until="domcontentloaded")
            page.locator("#modelOrderNotice").wait_for(state="visible", timeout=15000)
            body = page.locator("#modelOrderPanel").inner_text()
            assert "기본 순서를 쓰고 있습니다" not in body
            assert "불러오지 못했습니다" in body
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_registry_status_shows_default_order_message():
    fixture = Fixture()
    fixture.status = "registry"
    fixture.stored = {}
    fixture.version = 0
    fixture.history = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            assert "기본 순서를 쓰고 있습니다" in page.locator("#modelOrderPanel").inner_text()
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_legacy_route_row_warns_and_can_be_cleared():
    fixture = Fixture()
    fixture.legacy_routes = [{"product": "chat", "tier": "PLUS", "primary_model_id": MODEL_A,
                              "fallback_model_id": None, "enabled": True}]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            card = _card(page, "plus")
            assert "옛 설정이 우선하고 있습니다" in card.inner_text()
            card.get_by_role("button", name="옛 설정 해제").click()
            page.wait_for_timeout(250)
            assert fixture.legacy_calls[0] == ("preview", {"product": "chat", "tier": "PLUS", "action": "reset"})
            assert fixture.legacy_calls[1][0] == "apply"
            assert "옛 실행 경로 설정을 해제했습니다" in page.locator("#modelOrderNotice").inner_text()
            assert "옛 설정이 우선하고 있습니다" not in _card(page, "plus").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_view_only_admin_can_see_but_not_change():
    fixture = Fixture()
    fixture.role = "VIEW_ONLY"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.wait_for_timeout(250)
            assert "보기 전용 계정" in page.locator("body").inner_text()
            assert _card(page, "free").locator(".model-order-list li.model-order-item").count() == 2
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            assert _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").is_disabled()
            assert _card(page, "free").get_by_role("button", name=re.compile("모든 등급에 똑같이 적용")).is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_ranks_show_on_cards_confirm_and_history_and_disabled_models_are_unnumbered():
    fixture = Fixture()
    fixture.stored["free"]["image_order"] = [MODEL_A, MODEL_C]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            card = _card(page, "free")
            ranks = card.locator(".model-order-rank").all_text_contents()
            assert ranks == ["1순위", "2순위", "1순위", "2순위"]
            first_item = card.locator(".model-order-list li.model-order-item").first
            assert "1순위" in first_item.inner_text()
            assert first_item.locator(".model-order-rank").get_attribute("aria-hidden") is None
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            ranks = _card(page, "free").locator(".model-order-list .model-order-rank").all_text_contents()
            assert ranks == ["꺼짐", "1순위"]
            image_ranks = _card(page, "free").locator(".model-order-image-list .model-order-rank").all_text_contents()
            assert image_ranks == ["꺼짐", "1순위"]
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            text = confirm.inner_text()
            assert "꺼짐 모델 알파" in text and "1순위 모델 베타" in text
            assert "1순위 모델 감마" in text  # image order rank
            page.locator("#modelOrderConfirmCancel").click()
            page.locator("#modelOrderHistory summary").click()
            history_text = page.locator("#modelOrderHistoryBody").inner_text()
            assert "1순위 모델 베타" in history_text and "2순위 모델 알파" in history_text
            ctx.close()
        finally:
            browser.close()


def test_apply_all_confirm_uses_server_initial_and_marks_unchanged():
    fixture = Fixture()
    fixture.stored["pro"]["image_order"] = [MODEL_C]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _card(page, "free").get_by_role("button", name=re.compile("모든 등급에 똑같이 적용")).click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            free_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Free"))')
            before_col = free_block.locator(".model-order-diff-col").first
            assert "1순위 모델 알파" in before_col.inner_text()
            assert "2순위 모델 베타" in before_col.inner_text()
            pro_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Pro"))')
            assert "바뀌지 않음" in pro_block.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_revert_confirm_uses_server_initial_as_before_even_with_draft():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.locator("#modelOrderHistory summary").click()
            page.locator("#modelOrderHistoryBody button[data-action='revert']").first.click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert "저장하지 않은 바꾼 내용은 되돌리기로 사라집니다" in confirm.inner_text()
            free_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Free"))')
            before_col = free_block.locator(".model-order-diff-col").first
            assert "1순위 모델 알파" in before_col.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_disabled_model_is_not_selectable_and_key_missing_is_shown():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            select = _card(page, "free").locator('select[data-role="add-select"]')
            option = select.locator(f'option[value="{MODEL_OFF}"]')
            assert option.count() == 1
            assert option.evaluate("el => el.disabled") is True
            assert "등록부에서 사용 안 함" in option.inner_text()
            assert "키 없음" not in _card(page, "free").inner_text()
            ctx.close()
            fixture2 = Fixture()
            fixture2.slot_configured = False
            ctx, page = _open(browser, fixture2)
            assert "키 없음" in _card(page, "free").inner_text()
            select = _card(page, "free").locator('select[data-role="add-select"]')
            option = select.locator(f'option[value="{MODEL_C}"]')
            assert "키 없음" in option.inner_text()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            assert not page.locator("#modelOrderSaveBtn").is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_history_is_newest_first_and_marks_the_immediately_previous():
    fixture = Fixture()
    fixture.history = [
        {"at": "2026-12-20T00:00:00+00:00", "version": 0,
         "grades": {"free": {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}}},
        {"at": "2026-12-21T00:30:00+00:00", "version": 1,
         "grades": {"free": {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}}},
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.locator("#modelOrderHistory summary").click()
            items = page.locator("#modelOrderHistoryBody .model-order-history-item")
            assert items.count() == 2
            first = items.nth(0).inner_text()
            second = items.nth(1).inner_text()
            assert "2026-12-21 09:30 KST" in first and "바로 전" in first
            assert "2026-12-20 09:00 KST" in second and "바로 전" not in second
            ctx.close()
        finally:
            browser.close()


def test_registry_load_failure_is_announced_and_retryable():
    fixture = Fixture()
    fixture.fail_registry = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            notice = page.locator("#modelOrderNotice")
            assert "모델 목록을 불러오지 못했습니다" in notice.inner_text()
            assert _card(page, "free").locator('button[data-action="add"]').is_disabled()
            fixture.fail_registry = False
            notice.get_by_role("button", name="모델 목록 다시 불러오기").click()
            page.wait_for_timeout(250)
            assert "모델 목록을 불러오지 못했습니다" not in page.locator("#modelOrderNotice").inner_text()
            assert "모델 알파" in _card(page, "free").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_reasons_are_plain_korean_and_unknown_codes_are_not_shown():
    fixture = Fixture()
    fixture.skipped = [
        {"grade": "free", "model_id": "maker-x/old-model", "reason": "model_not_registered"},
        {"grade": "plus", "model_id": "maker-x/odd-model", "reason": "weird_future_reason"},
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            text = page.locator("#modelOrderNotice").inner_text()
            assert "등록부에서 찾을 수 없음" in text and "확인이 필요한 이유" in text
            assert "model_not_registered" not in text and "weird_future_reason" not in text
            ctx.close()
            fixture2 = Fixture()
            fixture2.status = "unreadable"
            fixture2.reason = "model_order_unreadable"
            fixture2.stored = {}
            fixture2.version = 0
            ctx, page = _open(browser, fixture2)
            text = page.locator("#modelOrderNotice").inner_text()
            assert "저장 파일을 읽지 못했습니다" in text
            assert "model_order_unreadable" not in text
            ctx.close()
            fixture3 = Fixture()
            fixture3.fail_save_code = "brand_new_code"
            ctx, page = _open(browser, fixture3)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            text = page.locator("#modelOrderNotice").inner_text()
            assert "확인이 필요한 이유" in text and "brand_new_code" not in text
            ctx.close()
        finally:
            browser.close()


def test_draft_survives_catalog_change_and_warns_if_server_order_changed():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            fixture.version = 5
            fixture.models.append(_model_row({
                "id": PROVIDER + "/model-new", "display_name": "모델 새것",
                "provider_name": "메이커 엑스", "provider_id": PROVIDER,
                "capabilities": ["chat"], "enabled": True,
            }))
            page.evaluate("window.dispatchEvent(new CustomEvent('padiem:b14-catalog-change'))")
            page.wait_for_timeout(300)
            assert _order_codes(page, "free") == [MODEL_B, MODEL_A]
            notice = page.locator("#modelOrderNotice").inner_text()
            assert "모델 목록을 새로 고쳤습니다" in notice
            assert "그사이 서버의 순서가 바뀌었습니다" in notice
            options = _card(page, "free").locator('select[data-role="add-select"] option').all_inner_texts()
            assert any("모델 새것" in item for item in options)
            ctx.close()
        finally:
            browser.close()


def test_refresh_reload_and_leave_warn_before_discarding_draft():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.evaluate("""() => {
              window.__confirms = [];
              window.confirm = (msg) => { window.__confirms.push(msg); return false; };
            }""")
            before = fixture.order_get_count
            page.locator("#modelOrderReloadBtn").click()
            page.wait_for_timeout(100)
            assert fixture.order_get_count == before
            assert "저장하지 않은" in page.evaluate("window.__confirms[0] || ''")
            assert _order_codes(page, "free") == [MODEL_B, MODEL_A]
            prevented = page.evaluate("""() => {
              const event = new Event('beforeunload', { cancelable: true });
              window.dispatchEvent(event);
              return event.defaultPrevented;
            }""")
            assert prevented is True
            page.evaluate("window.confirm = () => true")
            page.locator("#modelOrderReloadBtn").click()
            page.wait_for_timeout(250)
            assert _order_codes(page, "free") == [MODEL_A, MODEL_B]
            prevented = page.evaluate("""() => {
              const event = new Event('beforeunload', { cancelable: true });
              window.dispatchEvent(event);
              return event.defaultPrevented;
            }""")
            assert prevented is False
            ctx.close()
        finally:
            browser.close()


def test_legacy_clear_with_draft_asks_before_discarding():
    fixture = Fixture()
    fixture.legacy_routes = [{"product": "chat", "tier": "PLUS", "primary_model_id": MODEL_A,
                              "fallback_model_id": None, "enabled": True}]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.evaluate("""() => {
              window.__confirms = [];
              window.confirm = (msg) => { window.__confirms.push(msg); return false; };
            }""")
            _card(page, "plus").get_by_role("button", name="옛 설정 해제").click()
            page.wait_for_timeout(100)
            assert fixture.legacy_calls == []
            assert _order_codes(page, "free") == [MODEL_B, MODEL_A]
            assert "저장하지 않은" in page.evaluate("window.__confirms[0] || ''")
            page.evaluate("window.confirm = () => true")
            _card(page, "plus").get_by_role("button", name="옛 설정 해제").click()
            page.wait_for_timeout(300)
            assert fixture.legacy_calls
            assert _order_codes(page, "free") == [MODEL_A, MODEL_B]
            ctx.close()
        finally:
            browser.close()


def test_save_reason_text_and_mobile_layout_sticky_controls():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture, width=390)
            assert "바꾼 내용이 없습니다" in page.locator("#modelOrderSaveReason").inner_text()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            item = _item(page, "free", MODEL_B)
            metrics = item.locator("button").evaluate_all("""(els) => els.map((el) => {
              const r = el.getBoundingClientRect();
              return {height: r.height, top: Math.round(r.top)};
            })""")
            assert len(metrics) == 4
            assert all(m["height"] >= 44 for m in metrics), metrics
            rows = {}
            for m in metrics:
                rows[m["top"]] = rows.get(m["top"], 0) + 1
            assert sorted(rows.values()) in ([4], [2, 2]), rows
            page.evaluate("window.scrollTo(0, 0)")
            box = page.locator("#modelOrderSaveBtn").bounding_box()
            assert box and box["y"] >= 0 and box["y"] + box["height"] <= 1000
            assert page.evaluate(
                "getComputedStyle(document.getElementById('modelOrderActions')).position") == "fixed"
            page.locator("#modelOrderSaveBtn").click()
            page.locator("#modelOrderConfirm").wait_for(state="visible")
            assert page.evaluate(
                "getComputedStyle(document.getElementById('modelOrderActions')).position") != "fixed"
            boxes = page.evaluate("""() => {
              const a = document.getElementById('modelOrderActions').getBoundingClientRect();
              const c = document.getElementById('modelOrderConfirm').getBoundingClientRect();
              return {actionsBottom: a.bottom, confirmTop: c.top, confirmLeft: c.left,
                      confirmRight: c.right, innerWidth: window.innerWidth};
            }""")
            assert 0 <= boxes["confirmTop"] < 1000
            assert boxes["actionsBottom"] <= boxes["confirmTop"]
            assert boxes["confirmLeft"] >= 0 and boxes["confirmRight"] <= boxes["innerWidth"]
            page.locator("#modelOrderConfirmCancel").click()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            assert "켜진 모델이 없는 등급이 있습니다" in page.locator("#modelOrderSaveReason").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_unknown_request_failure_shows_retry_sentence_and_keeps_parenthetical_reason():
    fixture = Fixture()
    fixture.fail_save_code = "brand_new_code"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            text = page.locator("#modelOrderNotice").inner_text()
            assert "요청을 마치지 못했습니다. 잠시 후 다시 시도해 주세요." in text
            assert "(확인이 필요한 이유)" in text
            assert "brand_new_code" not in text
            ctx.close()
            fixture2 = Fixture()
            fixture2.skipped = [{"grade": "free", "model_id": "maker-x/odd", "reason": "future_code"}]
            ctx, page = _open(browser, fixture2)
            notice = page.locator("#modelOrderNotice").inner_text()
            assert "(확인이 필요한 이유)" in notice
            assert "future_code" not in notice
            ctx.close()
        finally:
            browser.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_mobile_390_fits_without_horizontal_overflow(theme):
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture, theme=theme, width=390)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            assert _card(page, "free").is_visible()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            active = page.evaluate("document.activeElement && document.activeElement.getAttribute('aria-label')")
            assert active and "모델 베타" in active
            ctx.close()
        finally:
            browser.close()
