# -*- coding: utf-8 -*-
"""#10262 의원3종 처음 써 보기 회차 고칠 것 (1~4).

1 내려받은 .hwpx·.docx 문서 제목 — Node 하네스(다시 연 원고는 저장된 파일 이름에서).
2 활동집 요청 글과 제목·파일 이름 뽑기 — Node 하네스.
3 필수 칸 안내 — Playwright 헤드리스 390(안내·초점·aria·요청 없음·쓰면 사라짐).
4 문서 전체 중복 id 0개 — Playwright 헤드리스, 네 도구를 연 상태.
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
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from _council_module import load_council_module
from test_8778_design_fix2 import StaticHandler

APP_ROOT = Path(__file__).resolve().parents[1]
COUNCIL_JS = APP_ROOT / "static" / "council-app.js"
HARNESS_JS = APP_ROOT / "tests" / "_council_harness.js"
PORT = 9474
KST = timezone(timedelta(hours=9))
TODAY = datetime.now(KST).date().isoformat()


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


def _hwpx_title(b64: str) -> str:
    hpf = _zip_xml(b64, "Contents/content.hpf")
    return re.findall(r"<opf:title>(.*?)</opf:title>", hpf)[0]


def _hwpx_first_text(b64: str) -> str:
    xml = _zip_xml(b64, "Contents/section0.xml")
    return re.findall(r"<hp:t>(.*?)</hp:t>", xml)[0]


def _docx_first_text(b64: str) -> str:
    xml = _zip_xml(b64, "word/document.xml")
    return re.findall(r"<w:t[^>]*>(.*?)</w:t>", xml)[0]


def _detail(entry: dict) -> dict:
    assert entry["detail"], entry
    return entry["detail"][0]


# ── 1: 다시 연 원고의 문서 제목 ──────────────────────────────────────────────


def test_reopened_speech_document_title_comes_from_the_saved_file_name():
    obs = _run("firstuse_doc_titles_1222")
    assert obs["mainOpened"].startswith("존경하는 주민 여러분,"), obs["mainOpened"]

    downloads = obs["mainDownloads"]
    hwpx = downloads["councilSpeechDownloadHwpx"]
    docx = downloads["councilSpeechDownloadDocx"]
    txt = downloads["councilSpeechDownload"]
    assert hwpx["names"] == ["축사_원래행사_2026-12-01.hwpx"], hwpx["names"]
    assert docx["names"] == ["축사_원래행사_2026-12-01.docx"], docx["names"]
    assert txt["names"] == ["축사_원래행사_2026-12-01.txt"], txt["names"]
    hwpx_bytes = _detail(hwpx)["bytes"]
    docx_bytes = _detail(docx)["bytes"]
    assert _hwpx_title(hwpx_bytes) == "원래행사"
    assert _hwpx_first_text(hwpx_bytes) == "원래행사"
    assert _docx_first_text(docx_bytes) == "원래행사"
    # 본문은 그대로 실린다.
    assert "감사의 말씀을 드립니다." in _zip_xml(hwpx_bytes, "Contents/section0.xml")
    assert "감사의 말씀을 드립니다." in _zip_xml(docx_bytes, "word/document.xml")

    # 내 PC에 저장(한글·워드)도 같은 제목·이름.
    assert obs["mainPcHwpx"]["name"] == f"축사_원래행사_{TODAY}.hwpx", obs["mainPcHwpx"]
    assert obs["mainPcHwpx"]["docKind"] == "speech"
    assert _hwpx_title(obs["mainPcHwpx"]["bytes"]) == "원래행사"
    assert obs["mainPcDocx"]["name"] == f"축사_원래행사_{TODAY}.docx", obs["mainPcDocx"]
    assert _docx_first_text(obs["mainPcDocx"]["bytes"]) == "원래행사"
    assert obs["mainPcNames"] == [
        f"축사_원래행사_{TODAY}.hwpx", f"축사_원래행사_{TODAY}.docx",
    ], obs["mainPcNames"]

    # " (2)" 저장본도 행사명만, 날짜가 없는 이름은 확장자를 뺀 이름 그대로.
    numbered = obs["numberedDownloads"]["councilSpeechDownloadHwpx"]
    assert numbered["names"] == ["축사_가을큰잔치_2026-12-05 (2).hwpx"], numbered["names"]
    assert _hwpx_title(_detail(numbered)["bytes"]) == "가을큰잔치"
    plain = obs["plainDownloads"]["councilSpeechDownloadDocx"]
    assert plain["names"] == ["내가쓴글.docx"], plain["names"]
    assert _docx_first_text(_detail(plain)["bytes"]) == "내가쓴글"

    # 새로 생성하면 지금처럼 폼의 행사명이 제목.
    assert obs["freshOutput"].startswith("생성된 초안 본문입니다."), obs["freshOutput"]
    fresh = obs["freshDownloads"]["councilSpeechDownloadHwpx"]
    assert fresh["names"] == ["축사_새 행사_2026-12-22.hwpx"], fresh["names"]
    assert _hwpx_title(_detail(fresh)["bytes"]) == "새 행사"
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


def test_reopened_sns_meeting_and_book_titles_stay_correct():
    obs = _run("firstuse_doc_titles_1222")
    sns = obs["snsReopened"]["councilSnsDownloadHwpx"]
    assert sns["names"] == ["SNS_인스타그램_원래행사_2026-12-21.hwpx"], sns["names"]
    assert _hwpx_title(_detail(sns)["bytes"]) == "인스타그램 게시글"
    assert obs["snsTitleText"] == "인스타그램 게시글"

    assert obs["meetingTitleField"] == "원래 회의", obs["meetingTitleField"]
    meeting = obs["meetingReopened"]["councilMeetingDownloadHwpx"]
    assert meeting["names"] == ["원래 회의.hwpx"], meeting["names"]
    assert _hwpx_title(_detail(meeting)["bytes"]) == "원래 회의"

    book = obs["bookReopened"]["councilBookDownloadHwpx"]
    assert book["names"] == ["활동집 - 옛 활동집 제목.hwpx"], book["names"]
    assert _hwpx_title(_detail(book)["bytes"]) == "옛 활동집 제목"
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


# ── 2: 활동집 요청 글·제목 뽑기 ──────────────────────────────────────────────


def test_book_prompt_asks_for_one_title_and_bans_process_prose():
    prompt = load_council_module().meeting.buildBookPrompt(["[기록: 기록.txt]\n본문"])
    assert "1. 책/활동집 제목 하나 (첫 줄에 제목만 한 줄로)" in prompt
    assert "제목 후보" not in prompt
    assert "작성 과정·근거 구분을 설명하는 문장은 본문에 쓰지 마세요." in prompt
    # 유지해야 하는 줄: 목차·장별 원고·마무리·사실 확인 규칙. 근거 기록 이름은 본문 뒤 [확인할 곳] 줄로 옮겼다(#10344 1·2).
    assert "2. 목차 (기록에 있는 만큼의 장. 기록이 적으면 2-4장)" in prompt
    assert "3. 각 장별 원고 (기록에 있는 내용만큼 짧게. 분량을 채우려고 문장을 만들지 마세요)" in prompt
    assert "4. 마무리 인사" in prompt
    assert "원본 기록에 없는 사건, 날짜, 발언을 사실처럼 추가하지 마세요" in prompt
    assert "근거가 있는 내용과 제안/해석을 구분하세요" in prompt
    assert "한 줄에 [확인할 곳] 이라고 쓰고" in prompt
    assert "선택한 기록에 있는 사실만 쓸 것" in prompt
    assert "기간·횟수·성과를 부풀리지 말 것" in prompt


def test_book_title_and_file_name_work_for_new_and_old_first_lines():
    obs = _run("firstuse_doc_titles_1222")
    new = obs["bookNewFormat"]["councilBookDownloadHwpx"]
    assert new["names"] == ["활동집 - 《두 번의 회의, 하나의 잔치 오곡리 경로잔치 기록》.hwpx"], new["names"]
    assert _hwpx_title(_detail(new)["bytes"]) == "《두 번의 회의, 하나의 잔치: 오곡리 경로잔치 기록》"
    new_txt = obs["bookNewFormat"]["councilBookDownload"]
    assert new_txt["names"] == ["활동집 - 《두 번의 회의, 하나의 잔치 오곡리 경로잔치 기록》.txt"], new_txt["names"]
    old = obs["bookOldFormat"]["councilBookDownloadHwpx"]
    assert old["names"] == ["활동집 - 책·활동집 제목 후보 3개.hwpx"], old["names"]
    assert _hwpx_title(_detail(old)["bytes"]) == "책·활동집 제목 후보 3개"
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


# ── 3·4: 브라우저 공통 서버·모의 API ──────────────────────────────────────────


RECORDS = [
    {"id": "s1", "name": "축사_지난행사_2026-12-01.txt", "media_type": "text/plain",
     "doc_kind": "speech", "content_chars": 12,
     "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z"},
    {"id": "n1", "name": "SNS_인스타그램_지난행사_2026-12-01.txt", "media_type": "text/plain",
     "doc_kind": "sns", "content_chars": 12,
     "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z"},
    {"id": "m1", "name": "지난 회의.txt", "media_type": "text/plain",
     "doc_kind": "meeting", "content_chars": 24,
     "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z"},
    {"id": "b1", "name": "활동집 - 지난 원고.txt", "media_type": "text/plain",
     "doc_kind": "book", "content_chars": 12,
     "created_at": "2026-12-01T10:00:00Z", "updated_at": "2026-12-01T10:00:00Z"},
]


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


def _open(browser, url, width):
    height = 844 if width <= 620 else 900
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        locale="ko-KR", timezone_id="Asia/Seoul", reduced_motion="reduce",
    )
    ctx.add_init_script("localStorage.removeItem('padiem-council-tool')")
    calls = {"chat": 0}

    def mock(route):
        request = route.request
        method = request.method
        path = request.url.split("?", 1)[0].split("://", 1)[-1].partition("/")[2]
        if path == "api/chat/stream":
            calls["chat"] += 1
            body = (
                "data: " + json.dumps({"delta": "초안 본문입니다."}, ensure_ascii=False)
                + '\n\nevent: done\ndata: {"done":true}\n\n'
            )
            route.fulfill(status=200, content_type="text/event-stream", body=body)
            return
        if path == "api/auth/status":
            data = {"authenticated": True, "member_grade": "max",
                    "user": {"name": "시험"}, "methods": {"password": True, "google": False}}
        elif path == "api/account/model-selection":
            data = {"allowed_tiers": ["free", "plus", "pro", "max"],
                    "restorable_tier": "max", "default_tier": "max"}
        elif path == "api/projects":
            data = {"projects": [{"id": "test-council", "name": "의원3종"}]}
        elif path == "api/projects/test-council/files":
            data = {"files": RECORDS}
        elif path.startswith("api/projects/test-council/files/"):
            fid = path.split("/")[-1]
            found = next((f for f in RECORDS if f["id"] == fid), None)
            text = {"m1": "회의 일시: 2026-12-01T10:00\n\n원문 내용"}.get(fid, "저장된 본문입니다.")
            data = {"file": {"id": fid, "name": found["name"] if found else "기록.txt",
                             "content": text, "text": text}}
        else:
            data = {"ok": True, "items": [], "links": []}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(data, ensure_ascii=False))

    ctx.route("**/api/**", mock)
    page = ctx.new_page()
    page.set_default_timeout(8000)
    page.goto(url, wait_until="load")
    page.wait_for_timeout(400)
    return ctx, page, calls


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


def _hint_state(page, form_id, name):
    return page.evaluate(
        """([formId, name]) => {
          const form = document.getElementById(formId);
          const field = form.querySelector('[name="' + name + '"]');
          const described = String(field.getAttribute('aria-describedby') || '');
          const hint = described.split(/\\s+/).filter(Boolean).map((id) => document.getElementById(id))
            .find((el) => el && el.classList.contains('council-required-hint')) || null;
          const fr = field.getBoundingClientRect();
          const hr = hint ? hint.getBoundingClientRect() : null;
          return {
            hintText: hint ? hint.textContent : '',
            hintTop: hr ? hr.top : null,
            fieldBottom: fr.bottom,
            ariaInvalid: field.getAttribute('aria-invalid'),
            ariaDescribedby: described,
            activeName: document.activeElement && document.activeElement.name,
            novalidate: form.noValidate,
          };
        }""",
        [form_id, name],
    )


# ── 3: 필수 칸 안내 ──────────────────────────────────────────────────────────


def test_speech_required_hint_under_the_field_focus_aria_and_no_request(browser, url):
    ctx, page, calls = _open(browser, url, 390)
    try:
        _open_tool(page, "speech")
        page.fill("#councilSpeechForm [name=event]", "")
        page.locator("#councilSpeechGenerate").click()
        page.wait_for_timeout(250)
        state = _hint_state(page, "councilSpeechForm", "event")
        assert state["hintText"] == "행사명을 적어 주세요.", state
        assert state["ariaInvalid"] == "true", state
        assert state["novalidate"] is True, state
        assert state["activeName"] == "event", state
        # 안내는 그 칸 바로 아래: 칸 아래 끝보다 아래, 24px 안.
        assert state["fieldBottom"] - 1 <= state["hintTop"] <= state["fieldBottom"] + 24, state
        assert calls["chat"] == 0, calls
        # 글을 쓰면 안내·aria-invalid 가 사라진다.
        page.fill("#councilSpeechForm [name=event]", "오곡리 경로잔치")
        page.wait_for_timeout(200)
        after = _hint_state(page, "councilSpeechForm", "event")
        assert after["hintText"] == "", after
        assert after["ariaInvalid"] in (None, "false"), after
        assert after["ariaDescribedby"] == "", after
        assert calls["chat"] == 0, calls
    finally:
        ctx.close()


def test_sns_and_meeting_required_hints_mark_every_empty_field_and_focus_first(browser, url):
    ctx, page, calls = _open(browser, url, 390)
    try:
        _open_tool(page, "sns")
        page.fill("#councilSnsForm [name=event]", "")
        page.fill("#councilSnsForm [name=content]", "")
        page.locator("#councilSnsGenerate").click()
        page.wait_for_timeout(250)
        event = _hint_state(page, "councilSnsForm", "event")
        content = _hint_state(page, "councilSnsForm", "content")
        assert event["hintText"] == "행사명을 적어 주세요.", event
        assert content["hintText"] == "주요 내용을 적어 주세요.", content
        assert event["activeName"] == "event", event
        assert content["ariaInvalid"] == "true" and event["ariaInvalid"] == "true", (event, content)
        assert event["fieldBottom"] - 1 <= event["hintTop"] <= event["fieldBottom"] + 24, event
        assert content["fieldBottom"] - 1 <= content["hintTop"] <= content["fieldBottom"] + 24, content
        assert calls["chat"] == 0, calls
        # 하나를 채우면 그 칸 안내만 사라진다.
        page.fill("#councilSnsForm [name=event]", "오곡리 경로잔치")
        page.wait_for_timeout(200)
        assert _hint_state(page, "councilSnsForm", "event")["hintText"] == ""
        assert _hint_state(page, "councilSnsForm", "content")["hintText"] == "주요 내용을 적어 주세요."
        page.fill("#councilSnsForm [name=content]", "어르신 초청 점심 대접")
        page.wait_for_timeout(200)
        assert _hint_state(page, "councilSnsForm", "content")["hintText"] == ""
        assert calls["chat"] == 0, calls

        _open_tool(page, "meeting")
        page.fill("#councilMeetingForm [name=title]", "")
        page.fill("#councilMeetingForm [name=content]", "")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_timeout(250)
        title = _hint_state(page, "councilMeetingForm", "title")
        body = _hint_state(page, "councilMeetingForm", "content")
        assert title["hintText"] == "회의명을 적어 주세요.", title
        assert body["hintText"] == "회의 내용을 적어 주세요.", body
        assert title["activeName"] == "title", title
        assert title["novalidate"] is True and body["novalidate"] is True, (title, body)
        assert title["fieldBottom"] - 1 <= title["hintTop"] <= title["fieldBottom"] + 24, title
        assert calls["chat"] == 0, calls
        page.fill("#councilMeetingForm [name=title]", "지난 회의")
        page.fill("#councilMeetingForm [name=content]", "안건을 논의했습니다.")
        page.wait_for_timeout(200)
        assert _hint_state(page, "councilMeetingForm", "title")["hintText"] == ""
        assert _hint_state(page, "councilMeetingForm", "content")["hintText"] == ""
    finally:
        ctx.close()


def test_hints_fit_the_390_layout_without_horizontal_overflow(browser, url):
    ctx, page, calls = _open(browser, url, 390)
    try:
        for tool, form_id, field, button in (
            ("speech", "councilSpeechForm", "[name=event]", "#councilSpeechGenerate"),
            ("sns", "councilSnsForm", "[name=event]", "#councilSnsGenerate"),
            ("meeting", "councilMeetingForm", "[name=title]", "#councilMeetingGenerate"),
        ):
            _open_tool(page, tool)
            name = field.split("=")[1].rstrip("]")
            page.fill(f"#{form_id} {field}", "")
            page.locator(button).click()
            page.wait_for_timeout(200)
            box = page.evaluate(
                """([formId, name]) => {
                  const field = document.getElementById(formId).querySelector('[name="' + name + '"]');
                  const id = String(field.getAttribute('aria-describedby') || '').split(/\\s+/)[0];
                  const hint = document.getElementById(id);
                  const hr = hint.getBoundingClientRect();
                  return {left: hr.left, right: hr.right, width: hr.width,
                          vw: window.innerWidth, sw: document.documentElement.scrollWidth,
                          color: getComputedStyle(hint).color, size: getComputedStyle(hint).fontSize};
                }""",
                [form_id, name],
            )
            assert box["vw"] == 390 and box["sw"] == 390, (tool, box)
            assert box["left"] >= 0 and box["right"] <= 390, (tool, box)
            assert float(box["size"].replace("px", "")) >= 14, (tool, box)
        assert calls["chat"] == 0, calls
    finally:
        ctx.close()


# ── 4: 중복 id ───────────────────────────────────────────────────────────────


def test_no_duplicate_ids_with_all_tools_open(browser, url):
    ctx, page, calls = _open(browser, url, 1280)
    try:
        _open_tool(page, "speech")
        page.locator("#councilSpeechSaved .council-saved-open").first.click()
        page.wait_for_timeout(400)
        _open_tool(page, "sns")
        page.locator("#councilSnsSaved .council-saved-open").first.click()
        page.wait_for_timeout(400)
        _open_tool(page, "meeting")
        page.locator("#councilMeetingTabBook").click()  # #10580: archive lives in the 활동집 tab
        page.locator("#councilMeetingArchive .council-archive-item button").first.click()
        page.wait_for_timeout(300)
        # #10640 7: 기록 제목을 누르면 '회의 정리' 탭으로 옮겨 간다 — 책 목록은 활동집 탭에 있다.
        page.locator("#councilMeetingTabBook").click()
        page.wait_for_timeout(200)
        page.locator(".council-book-open").first.click()
        page.wait_for_timeout(400)
        state = page.evaluate(
            """() => {
              const ids = [...document.querySelectorAll('[id]')].map((el) => el.id).filter(Boolean);
              const seen = new Set(); const dup = [];
              ids.forEach((id) => { if (seen.has(id)) dup.push(id); seen.add(id); });
              const card = document.getElementById('councilSnsTitle');
              const result = document.getElementById('councilSnsResultTitle');
              return {count: ids.length, dup: [...new Set(dup)],
                      card: card ? card.tagName + ':' + card.textContent : null,
                      result: result ? result.tagName + ':' + result.textContent : null};
            }"""
        )
        assert state["dup"] == [], state
        assert state["count"] > 40, state
        assert state["card"] == "H2:SNS 홍보", state
        assert state["result"] == "H3:인스타그램 게시글", state
        # 결과 제목 id 는 결과 칸 안에 있다.
        inside = page.evaluate(
            "() => !!document.querySelector('#councilSnsResult #councilSnsResultTitle')"
        )
        assert inside is True
    finally:
        ctx.close()
