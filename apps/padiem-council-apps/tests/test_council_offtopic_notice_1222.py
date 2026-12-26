# -*- coding: utf-8 -*-
"""#10262 5 + 마지막 댓글: 입력과 무관한 결과 알림, 넓은 화면 필수 안내 자리, PC 가져오기 뒤 안내, SNS 칸 간격, 안내 대비.

- 1(알림) 대부분, 3 일부(하네스 불가 부분 제외)는 Node 하네스.
- 2·3(PC 가져오기)·4·5 와 1의 화면 쪽(role·복사·미리보기/편집)은 Playwright 헤드리스.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from test_8778_design_fix2 import StaticHandler

APP_ROOT = Path(__file__).resolve().parents[1]
COUNCIL_JS = APP_ROOT / "static" / "council-app.js"
HARNESS_JS = APP_ROOT / "tests" / "_council_harness.js"
PORT = 9478
NOTICE = "입력한 내용과 다른 글일 수 있습니다. 확인한 뒤 써 주세요."


# ── Node 하네스 ──────────────────────────────────────────────────────────────


def _run(scenario: str) -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required"
    env = os.environ.copy()
    env["TZ"] = "Asia/Seoul"
    completed = subprocess.run(
        [node, str(HARNESS_JS), str(COUNCIL_JS), scenario],
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(APP_ROOT), env=env, timeout=90, check=False,
    )
    assert completed.stdout.strip(), completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["ok"] is True, result
    assert result["scenario"] == scenario, result
    return result["observation"]


def _zip_xml(b64: str, part: str) -> str:
    assert b64, "no document bytes"
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(b64))) as bundle:
        return bundle.read(part).decode("utf-8")


@pytest.fixture(scope="module")
def obs() -> dict:
    return _run("firstuse_offtopic_1222")


def _shown(note: dict) -> None:
    assert note is not None, "off-topic notice element is missing"
    assert note["hidden"] is False, note
    assert note["text"] == NOTICE, note
    assert note["role"] == "status", note


def _hidden(note: dict) -> None:
    assert note is not None, "off-topic notice element is missing"
    assert note["hidden"] is True, note


# ── 1: 축사 ──────────────────────────────────────────────────────────────────


def test_speech_offtopic_notice_lifecycle(obs):
    assert obs["noticeText"] == NOTICE
    # 생성 중에는 보이지 않는다(결과가 흐르는 중에도).
    assert obs["speechDuring"]["resultHidden"] is False
    assert obs["speechDuring"]["notice"] is None or obs["speechDuring"]["notice"]["hidden"] is True
    # 무관한 글: 결과 위에 알림.
    assert obs["speechOfftopic"]["resultHidden"] is False
    _shown(obs["speechOfftopic"]["notice"])
    # 저장 본문·내려받기(.txt)에는 알림 문구가 없다.
    saved = obs["speechSaved"]
    assert len(saved) == 1, saved
    assert saved[0]["hasNotice"] is False
    assert saved[0]["text"] == obs["speechOfftopic"]["output"]
    txt = obs["speechTxt"]
    assert txt["names"][0].endswith(".txt"), txt
    assert txt["text"] == obs["speechOfftopic"]["output"]
    assert NOTICE not in txt["text"]
    # 한글·워드 문서 XML 에도 알림 문구가 없다.
    for key, part in (("speechHwpx", "Contents/section0.xml"), ("speechDocx", "word/document.xml")):
        xml = _zip_xml(obs[key]["bytes"], part)
        assert NOTICE not in xml, key
        assert "날씨가 참 좋습니다" in xml, key
    # 결과 글을 고쳐 행사명 낱말이 들어가면 사라진다.
    _hidden(obs["speechAfterEdit"])
    # 다시 생성해 맞는 글이 오면 사라진다.
    _hidden(obs["speechMatched"]["notice"])
    # 띄어쓰기만 다른 행사명도 맞는 글로 본다.
    _hidden(obs["speechNoSpace"])
    # 비교 기준은 생성 당시 입력값(생성 뒤 폼을 고쳐도 그대로).
    _shown(obs["speechSnapshot"])
    # 두 글자 이상 낱말이 없으면 행사명 전체로 비교한다.
    _shown(obs["speechShortMiss"])
    _hidden(obs["speechShortHit"])
    # 목록에서 다시 연 원고에는 없다(남아 있던 알림도 지운다).
    _shown(obs["speechBeforeReopen"])
    _hidden(obs["speechReopen"])


# ── 1: SNS ───────────────────────────────────────────────────────────────────


def test_sns_offtopic_notice_in_preview_and_edit_and_clean_stored_body(obs):
    sns = obs["snsOfftopic"]
    _shown(sns["notice"])
    # 미리보기 화면에서 보인다.
    assert sns["outputHidden"] is True and sns["previewHidden"] is False, sns
    # 글 편집 화면에서도 보인다.
    assert obs["snsEditing"]["outputHidden"] is False, obs["snsEditing"]
    _shown(obs["snsEditing"]["notice"])
    _hidden(obs["snsAfterEdit"])
    _hidden(obs["snsMatched"])
    _shown(obs["snsBeforeSave"]["notice"])
    drafts = [f for f in obs["snsSaved"] if f["name"].endswith(".txt")]
    assert len(drafts) == 1, obs["snsSaved"]
    assert drafts[0]["hasNotice"] is False
    assert drafts[0]["text"] == obs["snsBeforeSave"]["output"]
    _hidden(obs["snsReopen"])


# ── 1: 회의정리 · 활동집 ─────────────────────────────────────────────────────


def test_meeting_offtopic_notice_rules_and_book_has_no_notice(obs):
    _shown(obs["meetingOfftopic"])
    _hidden(obs["meetingMatched"])
    # 세 글자 이상 낱말이 없으면 알리지 않는다.
    _hidden(obs["meetingNoTokens"])
    _shown(obs["meetingBeforeReopen"])
    _hidden(obs["meetingReopen"])
    # 활동집에는 알림 자리 자체가 없다.
    assert obs["bookHasNotice"] is False
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


# ── 2·3·4·5 + 1의 화면 쪽: Playwright 헤드리스 ────────────────────────────────

OFFTOPIC_ANSWER = "오늘은 날씨가 참 좋습니다. 산책하기 좋은 하루입니다. 커피 한 잔과 함께 책을 읽었습니다."


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{PORT}/apps/council/"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


def _open(browser, url, width, *, height=None, pc=False, reply=OFFTOPIC_ANSWER):
    height = height or (844 if width <= 620 else 900)
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        locale="ko-KR", timezone_id="Asia/Seoul", reduced_motion="reduce",
    )
    ctx.grant_permissions(["clipboard-read", "clipboard-write"])
    ctx.add_init_script("localStorage.removeItem('padiem-council-tool')")
    if pc:
        ctx.add_init_script(
            "window.PadiemPcFileExchange = { open(options) {"
            " if (options && options.onSelect) options.onSelect({ fileId: 'pc-ref-1', name: '회의메모.txt' });"
            " } };"
        )
    state = {"reply": reply, "chat": 0}

    def mock(route):
        request = route.request
        path = request.url.split("?", 1)[0].split("://", 1)[-1].partition("/")[2]
        if path == "api/chat/stream":
            state["chat"] += 1
            body = (
                "event: delta\ndata: " + json.dumps({"delta": state["reply"]}, ensure_ascii=False) + "\n\n"
                'event: done\ndata: {"done":true}\n\n'
            )
            route.fulfill(status=200, content_type="text/event-stream", body=body)
            return
        if path == "api/auth/status":
            data = {"authenticated": True, "member_grade": "max",
                    "user": {"name": "시험"}, "methods": {"password": True, "google": False}}
        elif path == "api/account/model-selection":
            data = {"allowed_tiers": ["max"], "restorable_tier": "max", "default_tier": "max"}
        elif path == "api/projects":
            data = {"projects": [{"id": "p", "name": "의원3종"}]}
        elif path == "api/projects/p/files":
            data = {"files": []}
        elif path == "api/pc/pairings":
            data = {"links": [{"state": "active"}] if pc else []}
        elif path == "api/pc/reference":
            data = {"ok": True, "name": "회의메모.txt", "text": "- 안건: 도로 보수"}
        else:
            data = {"ok": True, "items": []}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(data, ensure_ascii=False))

    ctx.route("**/api/**", mock)
    page = ctx.new_page()
    page.set_default_timeout(8000)
    page.goto(url, wait_until="load")
    page.wait_for_timeout(400)
    return ctx, page, state


def _open_tool(page, tool):
    form = page.locator("#council" + tool.capitalize() + "Form")
    if form.count() and form.is_visible():
        return
    if page.locator("html.council-in-workspace").count():
        mob = page.locator(f'#councilToolNav [data-nav="{tool}"]')
        if mob.count() and mob.is_visible():
            mob.click()
        else:
            page.locator(f'.council-nav [data-nav="{tool}"]').first.click()
    else:
        page.locator(f"#council-{tool} .council-card-select").click()
    form.wait_for(state="visible", timeout=8000)
    page.wait_for_timeout(300)


_MEASURE_JS = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return {top: r.top, height: r.height, left: r.left, right: r.right, width: r.width};
}
"""


@pytest.mark.parametrize("width", [1024, 1280, 1440])
def test_neighbor_field_does_not_move_when_required_hint_shows(browser, url, width):
    ctx, page, state = _open(browser, url, width)
    try:
        cases = (
            ("speech", "councilSpeechForm", "[name=event]", "#councilSpeechGenerate", "[name=audience]"),
            ("sns", "councilSnsForm", "[name=event]", "#councilSnsGenerate", "[name=whenwhere]"),
            ("meeting", "councilMeetingForm", "[name=title]", "#councilMeetingGenerate", "[name=when]"),
        )
        for tool, form_id, field, button, neighbor in cases:
            _open_tool(page, tool)
            page.fill(f"#{form_id} {field}", "")
            page.wait_for_timeout(150)
            before = page.evaluate(_MEASURE_JS, f"#{form_id} {neighbor}")
            page.locator(button).click()
            page.wait_for_timeout(250)
            hint_visible = page.evaluate(
                """(formId) => {
                  const hint = document.querySelector('#' + formId + ' .council-required-hint');
                  if (!hint) return false;
                  const r = hint.getBoundingClientRect();
                  return r.height > 0 && r.width > 0;
                }""",
                form_id,
            )
            assert hint_visible is True, (width, tool)
            after = page.evaluate(_MEASURE_JS, f"#{form_id} {neighbor}")
            assert abs(after["top"] - before["top"]) <= 1, (width, tool, before, after)
            assert abs(after["height"] - before["height"]) <= 1, (width, tool, before, after)
            assert state["chat"] == 0, state
    finally:
        ctx.close()


def test_phone_390_has_no_horizontal_overflow_with_hints(browser, url):
    ctx, page, state = _open(browser, url, 390)
    try:
        cases = (
            ("speech", "councilSpeechForm", ["event"], "#councilSpeechGenerate"),
            ("sns", "councilSnsForm", ["event", "content"], "#councilSnsGenerate"),
            ("meeting", "councilMeetingForm", ["title", "content"], "#councilMeetingGenerate"),
        )
        for tool, form_id, fields, button in cases:
            _open_tool(page, tool)
            for name in fields:
                page.fill(f"#{form_id} [name={name}]", "")
            page.locator(button).click()
            page.wait_for_timeout(250)
            box = page.evaluate(
                """(formId) => {
                  const hints = [...document.querySelectorAll('#' + formId + ' .council-required-hint')];
                  return {
                    count: hints.length,
                    right: Math.max(...hints.map((h) => h.getBoundingClientRect().right)),
                    left: Math.min(...hints.map((h) => h.getBoundingClientRect().left)),
                    vw: window.innerWidth,
                    sw: document.documentElement.scrollWidth,
                  };
                }""",
                form_id,
            )
            assert box["count"] == len(fields), (tool, box)
            assert box["sw"] == 390 and box["right"] <= 390 and box["left"] >= 0, (tool, box)
        assert state["chat"] == 0, state
    finally:
        ctx.close()


# ── 4: SNS 칸 간격·첫 화면 단추 ──────────────────────────────────────────────


def test_sns_form_columns_are_12px_apart_and_generate_stays_on_first_screen(browser, url):
    ctx, page, state = _open(browser, url, 1280, height=900)
    try:
        _open_tool(page, "sns")
        g = page.evaluate(
            """() => {
              const f = document.querySelector('#councilSnsForm');
              const cs = getComputedStyle(f);
              const a = document.querySelector('#councilSnsForm [name=event]').closest('label').getBoundingClientRect();
              const b = document.querySelector('#councilSnsForm [name=whenwhere]').closest('label').getBoundingClientRect();
              const btn = document.querySelector('#councilSnsGenerate').getBoundingClientRect();
              return {colGap: cs.columnGap, rowGap: cs.rowGap, between: b.left - a.right,
                      btnBottom: btn.bottom, vh: window.innerHeight};
            }"""
        )
        assert g["colGap"] == "12px", g
        assert g["rowGap"] == "6px", g
        assert abs(g["between"] - 12) <= 1, g
        assert g["btnBottom"] <= 900 and g["vh"] == 900, g
    finally:
        ctx.close()


def test_meeting_and_speech_columns_keep_12px_at_wide_screens(browser, url):
    ctx, page, state = _open(browser, url, 1280, height=900)
    try:
        _open_tool(page, "speech")
        sp = page.evaluate(
            """() => {
              const a = document.querySelector('#councilSpeechForm [name=event]').closest('label').getBoundingClientRect();
              const b = document.querySelector('#councilSpeechForm [name=audience]').closest('label').getBoundingClientRect();
              return b.left - a.right;
            }"""
        )
        assert abs(sp - 12) <= 1, sp
        _open_tool(page, "meeting")
        mt = page.evaluate(
            """() => {
              const a = document.querySelector('#councilMeetingForm [name=title]').closest('label').getBoundingClientRect();
              const b = document.querySelector('#councilMeetingForm [name=when]').closest('label').getBoundingClientRect();
              return b.left - a.right;
            }"""
        )
        assert abs(mt - 12) <= 1, mt
    finally:
        ctx.close()


# ── 3: PC 에서 회의 원문을 가져오면 그 칸 안내가 사라진다 ─────────────────────────


def test_pc_import_clears_the_meeting_content_hint(browser, url):
    ctx, page, state = _open(browser, url, 390, pc=True)
    try:
        _open_tool(page, "meeting")
        page.fill("#councilMeetingForm [name=title]", "")
        page.fill("#councilMeetingForm [name=content]", "")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_timeout(250)
        hints = page.evaluate(
            "() => [...document.querySelectorAll('#councilMeetingForm .council-required-hint')].map((h) => h.textContent)"
        )
        assert hints == ["회의명을 적어 주세요.", "회의 내용을 적어 주세요."], hints
        toggle = page.locator("#councilMeetingForm .council-pc-ref-toggle")
        if toggle.count() and toggle.first.is_visible():
            toggle.first.click()
            page.wait_for_timeout(200)
        page.locator("#councilMeetingForm .council-pc-ref-pick").first.click()
        page.wait_for_timeout(700)
        after = page.evaluate(
            """() => {
              const form = document.getElementById('councilMeetingForm');
              const c = form.querySelector('[name=content]');
              return {value: c.value, invalid: c.getAttribute('aria-invalid'),
                      desc: c.getAttribute('aria-describedby') || '',
                      hints: [...form.querySelectorAll('.council-required-hint')].map((h) => h.textContent)};
            }"""
        )
        assert "- 안건: 도로 보수" in after["value"], after
        assert after["hints"] == ["회의명을 적어 주세요."], after
        assert after["invalid"] != "true", after
        assert "content-required-hint" not in after["desc"], after
    finally:
        ctx.close()


# ── 5: 필수 안내 글자색 대비 ──────────────────────────────────────────────────


_HINT_COLORS_JS = r"""
() => {
  const parse = (c) => {
    const mix = c.match(/color\(srgb ([^)]+)\)/);
    if (mix) {
      const p = mix[1].trim().split(/\s+/).map((x) => parseFloat(x) * 255);
      return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
    }
    const m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const hint = document.querySelector('.council-required-hint');
  if (!hint) return null;
  const fg = parse(getComputedStyle(hint).color);
  let node = hint, bg = null;
  while (node) {
    const c = parse(getComputedStyle(node).backgroundColor);
    if (c && c.a > 0.001) { bg = c; break; }
    node = node.parentElement;
  }
  if (!bg) bg = parse(getComputedStyle(document.body).backgroundColor);
  return {fg, bg, style: document.documentElement.dataset.style};
}
"""


def _luminance(rgb):
    def channel(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(rgb["r"]) + 0.7152 * channel(rgb["g"]) + 0.0722 * channel(rgb["b"])


def _contrast(a, b):
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("style", ["classic", "modern", "dark", "light", "minimal"])
def test_required_hint_text_contrast_is_at_least_4_5(browser, url, style):
    ctx, page, state = _open(browser, url, 390)
    try:
        page.evaluate("(s) => window.PadiemCouncilApps.setTheme('kr', s)", style)
        page.wait_for_timeout(150)
        assert page.evaluate("() => document.documentElement.dataset.style") == style
        _open_tool(page, "speech")
        page.fill("#councilSpeechForm [name=event]", "")
        page.locator("#councilSpeechGenerate").click()
        page.wait_for_timeout(250)
        m = page.evaluate(_HINT_COLORS_JS)
        assert m is not None, style
        ratio = _contrast(m["fg"], m["bg"])
        assert ratio >= 4.5, (style, round(ratio, 2), m)
        # 다크 스타일은 어두운 바탕, 나머지는 밝은 바탕에서 잰 값이다.
        if style == "dark":
            assert _luminance(m["bg"]) < 0.1, (style, m)
        else:
            assert _luminance(m["bg"]) > 0.7, (style, m)
    finally:
        ctx.close()


# ── 1의 화면 쪽: role·결과 글 위 자리·복사·SNS 미리보기/편집 ────────────────────────


def test_offtopic_notice_is_role_status_above_the_text_and_never_copied(browser, url):
    ctx, page, state = _open(browser, url, 1280)
    try:
        _open_tool(page, "speech")
        page.fill("#councilSpeechForm [name=event]", "오곡리 경로잔치")
        page.locator("#councilSpeechGenerate").click()
        page.wait_for_function(
            "() => { const n = document.querySelector('#councilSpeechResultOfftopic'); return n && !n.hidden; }"
        )
        info = page.evaluate(
            """() => {
              const n = document.querySelector('#councilSpeechResultOfftopic');
              const t = document.querySelector('#councilSpeechOutput');
              const nr = n.getBoundingClientRect(), tr = t.getBoundingClientRect();
              return {text: n.textContent, role: n.getAttribute('role'),
                      above: nr.bottom <= tr.top + 1, marker: getComputedStyle(n, '::before').content,
                      out: t.value};
            }"""
        )
        assert info["text"] == NOTICE, info
        assert info["role"] == "status", info
        assert info["above"] is True, info
        assert "!" in info["marker"], info
        assert info["out"] == OFFTOPIC_ANSWER, info
        page.locator("#councilSpeechCopy").click()
        page.wait_for_timeout(200)
        clip = page.evaluate("async () => await navigator.clipboard.readText()")
        assert clip.replace("\r\n", "\n") == OFFTOPIC_ANSWER
        assert NOTICE not in clip
        # 결과 글을 고쳐 행사명 낱말이 들어가면 알림이 사라진다.
        page.fill("#councilSpeechOutput", OFFTOPIC_ANSWER + " 오곡리 이야기")
        page.wait_for_timeout(200)
        assert page.evaluate("() => document.querySelector('#councilSpeechResultOfftopic').hidden") is True
        # SNS: 미리보기 화면과 글 편집 화면 둘 다에서 보인다.
        _open_tool(page, "sns")
        page.fill("#councilSnsForm [name=event]", "오곡리 경로잔치")
        page.fill("#councilSnsForm [name=content]", "어르신 초청 점심")
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function(
            "() => { const n = document.querySelector('#councilSnsResultOfftopic'); return n && !n.hidden; }"
        )
        vis = page.evaluate(
            """() => ({n: !document.querySelector('#councilSnsResultOfftopic').hidden,
                       out: !document.querySelector('#councilSnsOutput').hidden,
                       pv: !document.querySelector('#councilSnsPreview').hidden})"""
        )
        assert vis == {"n": True, "out": False, "pv": True}, vis
        page.locator("#councilSnsEdit").click()
        page.wait_for_timeout(200)
        vis2 = page.evaluate(
            """() => ({n: !document.querySelector('#councilSnsResultOfftopic').hidden,
                       out: !document.querySelector('#councilSnsOutput').hidden,
                       pv: !document.querySelector('#councilSnsPreview').hidden})"""
        )
        assert vis2 == {"n": True, "out": True, "pv": False}, vis2
    finally:
        ctx.close()
