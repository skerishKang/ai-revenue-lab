"""#9566 PR3 — 캘린더 화면 공통 틀 계산 값 고정 시험.

캘린더 머리글·탭·주요 단추를 공통 틀 클래스로 옮긴 뒤의 실측을 본다.
다섯 테마 × 1440·390에서 다음을 고정한다.

- 작업판·머리글·제목·머리표: 공통 틀 클래스가 붙고 제목은 넓은 화면
  26px, 좁은 화면 21px이다.
- 선택 탭(월): 글자는 var(--accent-strong), 밑줄(::after)은
  var(--accent), 크기는 44px 이상이다.
- 주요 단추(일정 저장): 채움은 var(--accent)이고, 실제 Tab 초점의
  테두리는 3px solid이며 상세 카드 바탕과 대비가 3:1 이상이다.
  상세 카드는 다섯 테마 모두 같은 밝은 고정 팔레트라 초점색은
  캘린더 전용 토큰 값을 고정한다.
- 날짜 상세 위치: 넓은 화면(1440)은 작업판 오른쪽 칸에 고정되고,
  좁은 화면(390)은 아래에서 올라오는 시트로 붙는다.
- 넓은 화면에서 월 그리드 일곱 칸이 카드 폭 안에 들어가 가로
  스크롤이 없다(기존 #9407 계약과 같은 측정).
"""
from __future__ import annotations

import json
import re

import pytest

from _support.glass_browser_9407 import AUTH, calendar_browser, calendar_site

THEMES = ["light", "dark", "cinematic", "padiem-home", "padiem-glass"]
WIDTHS = [(1440, 900), (390, 844)]

# 상세 카드(밝은 고정 팔레트) 위 주요 단추 초점 테두리 계산 색.
EXPECTED_FOCUS_COLOR = "rgb(47, 111, 153)"


def _handle_route(page):
    def _route(route):
        url = route.request.url
        if "127.0.0.1" not in url:
            route.abort()
            return
        if "/api/auth/status" in url:
            body = AUTH
        elif "/api/calendar/" in url:
            body = {"ok": True, "projection": {"items": []}}
        elif "/api/" in url:
            body = {"ok": True}
        else:
            route.continue_()
            return
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(body))

    page.route("**/*", _route)


READ_MAIN_JS = r"""() => {
  const view = document.getElementById('calendarView');
  const q = (s) => view.querySelector(s);
  const rect = (el) => {
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return {x: b.x, y: b.y, right: b.right, bottom: b.bottom,
            w: b.width, h: b.height};
  };
  const probeRgb = (value) => {
    const probe = document.createElement('span');
    probe.style.color = value;
    view.appendChild(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  };
  const title = document.getElementById('calendarViewTitle');
  const tab = document.getElementById('calendarMonthTab');
  const submit = document.getElementById('calendarAppointmentSubmit');
  const header = q('.calendar-view-header');
  const visual = q('.calendar-visual');
  return {
    viewClass: view.className,
    headerClass: header ? header.className : null,
    headerH: header ? Math.round(header.getBoundingClientRect().height * 10) / 10 : null,
    titleClass: title.className,
    titleFontSize: getComputedStyle(title).fontSize,
    titleFontWeight: getComputedStyle(title).fontWeight,
    kickerFontSize: (() => {
      const k = q('.tool-kicker');
      return k ? getComputedStyle(k).fontSize : null;
    })(),
    accentRgb: probeRgb('var(--accent)'),
    accentStrongRgb: probeRgb('var(--accent-strong)'),
    tabSelected: tab.getAttribute('aria-selected'),
    tabColor: getComputedStyle(tab).color,
    tabAfterBg: getComputedStyle(tab, '::after').backgroundColor,
    tabRect: rect(tab),
    submitBg: getComputedStyle(submit).backgroundColor,
    submitColor: getComputedStyle(submit).color,
    accentContrastRgb: probeRgb('var(--accent-contrast)'),
    gridOverflow: visual ? visual.scrollWidth - visual.clientWidth : null,
    viewRect: rect(view),
  };
}"""

READ_OVERLAY_JS = r"""() => {
  const view = document.getElementById('calendarView');
  const box = view.querySelector('.calendar-record--overlay');
  if (!box) return {found: false};
  const submit = document.getElementById('calendarAppointmentSubmit');
  const parse = (s) => s.match(/[\d.]+/g).map(Number);
  const blend = (base, m) => {
    const a = m.length > 3 ? m[3] : 1;
    return a <= 0 ? base : [0, 1, 2].map((k) => Math.round(m[k] * a + base[k] * (1 - a)));
  };
  const theme = document.documentElement.getAttribute('data-theme') || 'light';
  let base = theme === 'cinematic' ? [0, 0, 0] : [255, 255, 255];
  base = blend(base, parse(getComputedStyle(document.body).backgroundColor));
  const chain = [];
  let node = submit.parentElement;
  while (node && node !== view) {
    chain.push(getComputedStyle(node).backgroundColor);
    node = node.parentElement;
  }
  if (node === view) chain.push(getComputedStyle(view).backgroundColor);
  for (let i = chain.length - 1; i >= 0; i--) base = blend(base, parse(chain[i]));
  const b = box.getBoundingClientRect();
  const v = view.getBoundingClientRect();
  return {
    found: true,
    id: box.id,
    position: getComputedStyle(box).position,
    x: b.x, right: b.right, bottom: b.bottom, w: b.width,
    viewLeft: v.left, viewRight: v.right,
    innerW: window.innerWidth, innerH: window.innerHeight,
    panelEffectiveRgb: `rgb(${base.join(', ')})`,
  };
}"""

READ_FOCUS_JS = r"""() => {
  const el = document.getElementById('calendarAppointmentSubmit');
  const cs = getComputedStyle(el);
  return {
    matchesFocusVisible: el.matches(':focus-visible'),
    outlineWidth: cs.outlineWidth,
    outlineStyle: cs.outlineStyle,
    outlineColor: cs.outlineColor,
  };
}"""


def _parse_rgb(value):
    parts = [float(x) for x in re.findall(r"[\d.]+", value or "")[:3]]
    return tuple(parts) if len(parts) == 3 else None


def _luminance(rgb):
    def lin(channel):
        c = channel / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a, b):
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _open_calendar(page, site, theme):
    page.goto(f"{site}?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    page.evaluate("document.getElementById('calendarNavButton').click()")
    page.locator(".calendar-month-grid .calendar-visual-day").first.wait_for(
        timeout=15000)
    page.wait_for_timeout(500)


def _tab_to_submit(page):
    # 실제 키보드 이동으로만 :focus-visible가 걸린다.
    for _step in range(80):
        page.keyboard.press("Tab")
        active = page.evaluate(
            "() => (document.activeElement || {}).id || ''")
        if active == "calendarAppointmentSubmit":
            return True
    return False


@pytest.mark.parametrize("width,height", WIDTHS)
def test_calendar_frame_computed_values(calendar_browser, calendar_site, width, height):
    page = calendar_browser.new_page(viewport={"width": width, "height": height})
    _handle_route(page)
    problems = []
    try:
        for theme in THEMES:
            _open_calendar(page, calendar_site, theme)
            tag = f"{theme}@{width}"

            def check(label, actual, expected):
                if actual != expected:
                    problems.append(f"{tag} {label}: {actual!r} != {expected!r}")

            values = page.evaluate(READ_MAIN_JS)
            check("view has tool-view", "tool-view" in values["viewClass"], True)
            check("header has tool-head",
                  "tool-head" in (values["headerClass"] or ""), True)
            check("title has tool-title", "tool-title" in values["titleClass"], True)
            check("title font size", values["titleFontSize"],
                  "26px" if width > 920 else "21px")
            check("title font weight", values["titleFontWeight"], "750")
            check("kicker font size", values["kickerFontSize"], "12px")
            check("selected tab", values["tabSelected"], "true")
            check("tab color is accent-strong", values["tabColor"],
                  values["accentStrongRgb"])
            check("tab underline is accent", values["tabAfterBg"],
                  values["accentRgb"])
            if values["tabRect"]["w"] < 44 or values["tabRect"]["h"] < 44:
                problems.append(f"{tag} tab size {values['tabRect']!r} < 44px")
            check("submit bg is accent", values["submitBg"], values["accentRgb"])
            check("submit text is accent-contrast", values["submitColor"],
                  values["accentContrastRgb"])
            if width > 920 and values["gridOverflow"] is not None \
                    and values["gridOverflow"] > 1:
                problems.append(
                    f"{tag} grid overflow {values['gridOverflow']!r} > 1")

            page.locator(
                ".calendar-month-grid .calendar-visual-day:not(.is-outside)"
            ).first.click(timeout=10000)
            page.wait_for_selector(".calendar-record--overlay",
                                   state="visible", timeout=10000)
            page.wait_for_timeout(300)
            overlay = page.evaluate(READ_OVERLAY_JS)
            check("overlay found", overlay["found"], True)
            check("overlay is appointment editor", overlay.get("id"),
                  "calendarAppointment")
            if width > 920:
                check("overlay position wide", overlay["position"], "absolute")
                gap = overlay["viewRight"] - overlay["right"]
                if not (-1 <= gap <= 80):
                    problems.append(f"{tag} overlay right gap {gap:.1f} out of range")
                midpoint = (overlay["viewLeft"] + overlay["viewRight"]) / 2
                center = (overlay["x"] + overlay["right"]) / 2
                if center <= midpoint + 1:
                    problems.append(
                        f"{tag} overlay center {center:.1f} not right of midpoint {midpoint:.1f}")
            else:
                check("overlay position narrow", overlay["position"], "fixed")
                bottom_gap = overlay["innerH"] - overlay["bottom"]
                if bottom_gap > 32:
                    problems.append(f"{tag} overlay bottom gap {bottom_gap:.1f} > 32")
                if overlay["x"] > 20:
                    problems.append(f"{tag} overlay x {overlay['x']:.1f} > 20")
                if overlay["w"] < overlay["innerW"] * 0.9:
                    problems.append(
                        f"{tag} overlay w {overlay['w']:.1f} < 90% of {overlay['innerW']}")

            if not _tab_to_submit(page):
                problems.append(f"{tag} Tab으로 주요 단추에 닿지 못함")
                continue
            focus = page.evaluate(READ_FOCUS_JS)
            check("submit matches :focus-visible", focus["matchesFocusVisible"], True)
            check("focus outline style", focus["outlineStyle"], "solid")
            check("focus outline color", focus["outlineColor"], EXPECTED_FOCUS_COLOR)
            width_match = re.match(r"([\d.]+)px", focus["outlineWidth"] or "")
            outline_px = float(width_match.group(1)) if width_match else 0.0
            if outline_px < 3.0:
                problems.append(f"{tag} outline width {focus['outlineWidth']!r} < 3px")
            outline_rgb = _parse_rgb(focus["outlineColor"])
            panel_rgb = _parse_rgb(overlay["panelEffectiveRgb"])
            if outline_rgb and panel_rgb and _contrast(outline_rgb, panel_rgb) < 3.0:
                problems.append(
                    f"{tag} focus contrast {_contrast(outline_rgb, panel_rgb):.2f} < 3.0 "
                    f"({focus['outlineColor']} on {overlay['panelEffectiveRgb']})")
    finally:
        page.close()

    assert not problems, "; ".join(problems)
