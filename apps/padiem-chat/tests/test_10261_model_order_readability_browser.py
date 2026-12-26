"""#10261 관리자 모델 순서 화면의 확인 화면·이전 순서·꺼짐 글자 브라우저 시험 (합성 이름만)."""
from __future__ import annotations

import copy
import re

import pytest

from _support.model_order_browser import (
    GRADES, MODEL_A, MODEL_B, MODEL_C, MODEL_D, PROVIDER, Fixture, _card, _item,
    _model_row, _open, start_server, stop_server, sync_playwright,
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


def test_confirm_lists_show_rank_labels_without_decimal_numbers():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert confirm.locator(".model-order-rank-list").count() > 0
            assert confirm.locator(".model-order-diff-col ol").count() == 0
            styles = confirm.locator(".model-order-rank-list").evaluate_all(
                "(els) => els.map((el) => getComputedStyle(el).listStyleType)")
            assert styles and all(style == "none" for style in styles)
            items = confirm.locator(".model-order-rank-list li").all_inner_texts()
            assert items
            for text in items:
                assert re.match(r"^(?:[1-4]순위|꺼짐) ", text), text
                assert not re.match(r"^\d+\.", text), text
            ctx.close()
        finally:
            browser.close()


def test_confirm_and_history_show_name_and_provider_with_id_small_only_for_duplicates():
    fixture = Fixture()
    dup = PROVIDER + "/model-alpha-second"
    fixture.models.append(_model_row({
        "id": dup, "display_name": "모델 알파", "provider_name": "메이커 엑스",
        "provider_id": PROVIDER, "capabilities": ["chat"], "enabled": True,
    }))
    fixture.stored["free"] = {
        "order": [MODEL_A, dup, MODEL_B], "disabled": [], "image_order": [MODEL_C],
    }
    fixture.history = [{
        "at": "2026-12-21T00:30:00+00:00", "version": 1,
        "grades": {
            "free": {"order": [MODEL_A, dup, MODEL_B], "disabled": [], "image_order": [MODEL_C]},
        },
    }]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            free_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Free"))')
            lis = free_block.locator(".model-order-diff-col").first.locator(".model-order-rank-list li")
            alpha_items = [lis.nth(i) for i in range(lis.count())
                           if "모델 알파" in lis.nth(i).inner_text()]
            assert len(alpha_items) == 2
            ids = [item.locator("small.model-order-model-id").inner_text() for item in alpha_items]
            assert ids == [MODEL_A, dup]
            for item in alpha_items:
                assert "메이커 엑스" in item.inner_text()
                assert " · " not in item.inner_text()
                size = item.evaluate("""(li) => {
                  const name = li.querySelector('.model-order-model-name');
                  const id = li.querySelector('small.model-order-model-id');
                  return [parseFloat(getComputedStyle(name).fontSize),
                          parseFloat(getComputedStyle(id).fontSize)];
                }""")
                assert size[1] < size[0], size
            beta_item = next(lis.nth(i) for i in range(lis.count())
                             if "모델 베타" in lis.nth(i).inner_text())
            assert beta_item.locator("small.model-order-model-id").count() == 0
            assert "메이커 엑스" in beta_item.inner_text()
            assert MODEL_B not in beta_item.inner_text()
            page.locator("#modelOrderConfirmCancel").click()
            page.locator("#modelOrderHistory summary").click()
            history_line = page.locator("#modelOrderHistoryBody .model-order-history-line").first
            assert history_line.locator("small.model-order-model-id").all_inner_texts() == [MODEL_A, dup]
            assert "모델 베타 (메이커 엑스)" in history_line.inner_text()
            assert MODEL_B not in history_line.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_history_groups_identical_grades_and_marks_changes_against_next_order():
    fixture = Fixture()
    same = {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}
    for grade in GRADES:
        fixture.stored[grade] = copy.deepcopy(same)
    fixture.history = [{
        "at": "2026-12-21T00:30:00+00:00", "version": 1,
        "grades": {grade: copy.deepcopy(same) for grade in GRADES},
    }]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.locator("#modelOrderHistory summary").click()
            item = page.locator("#modelOrderHistoryBody .model-order-history-item")
            lines = item.locator(".model-order-history-line")
            assert lines.count() == 1
            text = lines.first.inner_text()
            assert "Free·Plus·Pro·Max·관리자" in text
            assert text.count("모델 알파") == 1 and text.count("모델 베타") == 1
            assert "바뀜" not in text
            ctx.close()
        finally:
            browser.close()
    fixture2 = Fixture()
    grouped = {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}
    admin = {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}
    for grade in GRADES:
        fixture2.stored[grade] = copy.deepcopy(admin if grade == "admin" else grouped)
    fixture2.history = [{
        "at": "2026-12-21T00:30:00+00:00", "version": 1,
        "grades": {**{grade: copy.deepcopy(grouped) for grade in GRADES[:-1]},
                   "admin": copy.deepcopy(admin)},
    }]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture2)
            page.locator("#modelOrderHistory summary").click()
            item = page.locator("#modelOrderHistoryBody .model-order-history-item")
            lines = item.locator(".model-order-history-line")
            assert lines.count() == 2
            assert "Free·Plus·Pro·Max" in lines.nth(0).inner_text()
            assert "관리자" in lines.nth(1).inner_text()
            assert "Free·Plus·Pro·Max·관리자" not in lines.nth(0).inner_text()
            ctx.close()
        finally:
            browser.close()
    fixture3 = Fixture()
    older = {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}
    newer = {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}
    current = {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}
    for grade in GRADES:
        fixture3.stored[grade] = copy.deepcopy(current if grade == "free" else newer)
    fixture3.history = [
        {"at": "2026-12-20T00:30:00+00:00", "version": 1,
         "grades": {**{g: copy.deepcopy(newer) for g in GRADES[1:]},
                    "free": copy.deepcopy(older)}},
        {"at": "2026-12-21T00:30:00+00:00", "version": 2,
         "grades": {g: copy.deepcopy(newer) for g in GRADES}},
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture3)
            page.locator("#modelOrderHistory summary").click()
            items = page.locator("#modelOrderHistoryBody .model-order-history-item")
            newest = items.nth(0)
            newest_line = newest.locator(".model-order-history-line")
            assert newest_line.count() == 1
            assert "is-changed" in (newest_line.first.get_attribute("class") or "")
            assert "바뀜: Free" in newest_line.first.inner_text()
            older_item = items.nth(1)
            older_lines = older_item.locator(".model-order-history-line")
            assert older_lines.count() == 2
            free_line = older_lines.nth(0)
            assert "Free" in free_line.inner_text() and "모델 베타" in free_line.inner_text()
            assert "is-changed" in (free_line.get_attribute("class") or "")
            assert "바뀜" in free_line.inner_text()
            unchanged_line = older_lines.nth(1)
            assert "Plus·Pro·Max·관리자" in unchanged_line.inner_text()
            assert "is-changed" not in (unchanged_line.get_attribute("class") or "")
            assert "바뀜" not in unchanged_line.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_disabled_model_text_contrast_and_enabled_controls_in_light_and_dark():
    script = r"""(card) => {
      function parseColor(value) {
        const match = String(value || '').match(/rgba?\(([^)]+)\)/);
        if (!match) return null;
        const parts = match[1].split(/[,\s\/]+/).filter(Boolean).map(Number);
        if (parts.length < 3) return null;
        return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
      }
      function over(top, bottom) {
        const a = top.a + bottom.a * (1 - top.a);
        if (a <= 0) return { r: 0, g: 0, b: 0, a: 0 };
        return {
          r: (top.r * top.a + bottom.r * bottom.a * (1 - top.a)) / a,
          g: (top.g * top.a + bottom.g * bottom.a * (1 - top.a)) / a,
          b: (top.b * top.a + bottom.b * bottom.a * (1 - top.a)) / a,
          a,
        };
      }
      function background(el) {
        const layers = [];
        let node = el;
        while (node) {
          const parsed = parseColor(getComputedStyle(node).backgroundColor);
          if (parsed && parsed.a > 0) layers.push(parsed);
          node = node.parentElement;
        }
        let result = { r: 255, g: 255, b: 255, a: 1 };
        for (const layer of layers.reverse()) result = over(layer, result);
        return result;
      }
      function luminance(color) {
        const channel = (v) => {
          const part = v / 255;
          return part <= 0.04045 ? part / 12.92 : Math.pow((part + 0.055) / 1.055, 2.4);
        };
        return 0.2126 * channel(color.r) + 0.7152 * channel(color.g) + 0.0722 * channel(color.b);
      }
      function contrast(el) {
        const fg = parseColor(getComputedStyle(el).color);
        const bg = background(el);
        const composed = fg.a < 1 ? over(fg, bg) : fg;
        const l1 = luminance(composed);
        const l2 = luminance(bg);
        const lighter = Math.max(l1, l2);
        const darker = Math.min(l1, l2);
        return (lighter + 0.05) / (darker + 0.05);
      }
      const selectors = ['.model-order-rank.is-off', '.model-order-name strong',
        '.model-order-name small', '.model-order-id', 'button'];
      const checks = [];
      for (const selector of selectors) {
        for (const el of card.querySelectorAll(selector)) {
          if (!el.textContent.trim()) continue;
          checks.push({
            text: el.textContent.trim(), selector,
            ratio: contrast(el),
            opacity: getComputedStyle(el).opacity,
            cursor: getComputedStyle(el).cursor,
            disabled: Boolean(el.disabled),
          });
        }
      }
      const ancestors = [];
      let node = card;
      while (node) { ancestors.push(getComputedStyle(node).opacity); node = node.parentElement; }
      return { checks, opacity: getComputedStyle(card).opacity, ancestors };
    }"""
    for theme in ("light", "dark"):
        fixture = Fixture()
        fixture.stored["free"] = {
            "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [MODEL_B],
            "image_order": [MODEL_C],
        }
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                ctx, page = _open(browser, fixture, theme=theme)
                card = _card(page, "free").locator(".model-order-item.is-off")
                assert card.count() == 1
                result = card.evaluate(script)
                assert result["opacity"] == "1"
                assert all(value == "1" for value in result["ancestors"]), result["ancestors"]
                for check in result["checks"]:
                    assert check["ratio"] >= 4.5, (theme, check)
                buttons = [c for c in result["checks"] if c["selector"] == "button"]
                assert {b["text"] for b in buttons} >= {"켜기", "빼기"}
                for button in buttons:
                    assert not button["disabled"], button
                    assert button["opacity"] == "1", button
                    assert button["cursor"] == "pointer", button
                _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
                page.locator("#modelOrderSaveBtn").click()
                confirm = page.locator("#modelOrderConfirm")
                confirm.wait_for(state="visible")
                for el in confirm.locator(".model-order-diff-col li.off").all():
                    ratio = el.evaluate(r"""(node) => {
                      const toRgb = (s) => { const m = s.match(/rgba?\(([^)]+)\)/); const p = m[1].split(/[,\s\/]+/).filter(Boolean).map(Number); return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1}; };
                      const lum = (c) => { const f = (v) => { const x=v/255; return x<=0.04045?x/12.92:Math.pow((x+0.055)/1.055,2.4); }; return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b); };
                      const fg = toRgb(getComputedStyle(node).color);
                      const bg = toRgb(getComputedStyle(node.closest('.model-order-diff-col')).backgroundColor || 'rgb(255,255,255)');
                      const panel = getComputedStyle(node.closest('#modelOrderPanel')).backgroundColor;
                      const base = bg.a > 0 ? bg : toRgb(panel);
                      const l1 = lum(fg), l2 = lum(base);
                      return (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05);
                    }""")
                    assert ratio >= 4.5, (theme, ratio)
                ctx.close()
            finally:
                browser.close()


def test_confirm_summary_lists_switches_rank_moves_add_remove_and_image_changes():
    fixture = Fixture()
    fixture.stored["free"] = {
        "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [MODEL_C],
        "image_order": [],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            _item(page, "free", MODEL_C).get_by_role("button", name="모델 감마 켜기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            summary = confirm.locator(".model-order-change-summary")
            assert summary.count() == 1
            line = summary.locator(".model-order-change-line").first
            assert "Free:" in line.inner_text()
            assert "모델 베타 끔" in line.inner_text()
            assert "모델 감마 켬" in line.inner_text()
            assert summary.evaluate("el => el.compareDocumentPosition(document.querySelector('.model-order-diff')) & Node.DOCUMENT_POSITION_FOLLOWING") > 0
            ctx.close()
        finally:
            browser.close()
    fixture2 = Fixture()
    fixture2.stored["free"] = {
        "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [], "image_order": [],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture2)
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 아래로 옮기기").click()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 아래로 옮기기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            line = confirm.locator(".model-order-change-line").first.inner_text()
            assert "모델 알파 1순위 → 3순위" in line
            ctx.close()
        finally:
            browser.close()
    fixture3 = Fixture()
    fixture3.stored["plus"] = {
        "order": [MODEL_A, MODEL_B], "disabled": [], "image_order": [MODEL_C, MODEL_D],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture3)
            images = _card(page, "plus").locator(".model-order-images")
            images.locator("summary").click()
            images.get_by_role("button", name="모델 델타 사진용 순서 위로 옮기기").click()
            select = _card(page, "plus").locator('select[data-role="add-select"]')
            select.select_option(MODEL_C)
            _card(page, "plus").locator('button[data-action="add"]').click()
            _item(page, "plus", MODEL_A).get_by_role("button", name="모델 알파 빼기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            line = confirm.locator(".model-order-change-line").first.inner_text()
            assert "모델 감마 넣기" in line
            assert "모델 알파 빼기" in line
            assert "사진: 모델 델타 2순위 → 1순위" in line
            ctx.close()
        finally:
            browser.close()


def test_mobile_confirm_shows_change_summary_at_top():
    fixture = Fixture()
    fixture.stored["free"] = {
        "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [], "image_order": [],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture, width=390)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            summary = confirm.locator(".model-order-change-summary")
            assert summary.is_visible()
            assert "모델 베타 2순위 → 1순위" in summary.inner_text()
            boxes = page.evaluate("""() => {
              const s = document.querySelector('.model-order-change-summary').getBoundingClientRect();
              const d = document.querySelector('.model-order-diff').getBoundingClientRect();
              const c = document.getElementById('modelOrderConfirm').getBoundingClientRect();
              return {sTop: s.top, sBottom: s.bottom, dTop: d.top, innerWidth: window.innerWidth,
                      cTop: c.top, sLeft: s.left, sRight: s.right};
            }""")
            assert boxes["sTop"] < boxes["dTop"]
            assert boxes["sBottom"] <= boxes["dTop"]
            assert boxes["sLeft"] >= 0 and boxes["sRight"] <= boxes["innerWidth"]
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            ctx.close()
        finally:
            browser.close()


