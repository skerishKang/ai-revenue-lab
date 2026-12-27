# -*- coding: utf-8 -*-
"""#10579: SNS posts for all three media in one press, each kept in its own tab.

The fake server follows the shipped project-file rules: PUT on a non text/plain
file answers 422, a doc_kind name clash answers 409, a trashed file leaves the
list, and /permanent only takes a file that is already in the trash.
"""
from __future__ import annotations

import json
import mimetypes
import re
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
THEMES = STATIC.parents[1] / "padiem-chat" / "static"
PORT = 9475
HOST = f"http://127.0.0.1:{PORT}"
BASE = f"{HOST}/apps/council/"
PROJECT = "test-council"
FILES = f"/api/projects/{PROJECT}/files"
HEIGHTS = {360: 780, 390: 844, 620: 900, 820: 1180, 1280: 900}
STYLES = ("light", "classic", "modern", "dark", "minimal")
ROSTER = "SNS 사진 구성.json"
PLATFORMS = ("blog", "facebook", "instagram")
PROMPT_MARK = (("blog", "블로그 게시글"), ("facebook", "페이스북 게시글"), ("instagram", "인스타그램 게시글"))
ANSWER = {
    "blog": "블로그 제목\n\n블로그 본문입니다.",
    "facebook": "페이스북 본문입니다.",
    "instagram": "인스타그램 본문입니다.",
}
SAVE_ALL_MIN = 2
# #10579 review: named limits for the new layout checks (phones, alignment, rows).
PHONE_MAX = 620
EDGE_TOLERANCE = 1.5
MARKER_COLUMN_MIN = 16
MARKER_ROW_SLACK = 30

S: dict = {}


def _reset(files=None, **extra):
    S.clear()
    S.update({
        "files": {}, "trash": {}, "permanent": [], "permanent_names": {}, "seq": 0,
        "puts": [], "roster_posts": 0, "chat": [], "chat_max": 0, "chat_inflight": 0,
        "chat_delay": {}, "fail_chat": {}, "login_chat": "",
        "fail_post_names": set(), "fail_list": False,
    })
    S.update(extra)
    for f in (files or []):
        S["files"][f["id"]] = dict(f)


def _meta(f):
    return {k: v for k, v in f.items() if k not in ("content", "bytes", "stamp")}


def _add(name, media_type="text/plain", doc_kind="", content="", bytes_=None, **dates):
    S["seq"] += 1
    fid = dates.pop("id", None) or ("f" + str(S["seq"]))
    stamp = S["seq"]
    f = {"id": fid, "name": name, "media_type": media_type, "doc_kind": doc_kind,
         "content": content, "bytes": bytes_, "stamp": stamp,
         "created_at": dates.get("created_at", "2026-12-27T05:%02d:00Z" % (stamp % 60)),
         "updated_at": dates.get("updated_at", "2026-12-27T05:%02d:00Z" % (stamp % 60))}
    S["files"][fid] = f
    return f


def _platform_of(prompt):
    for key, mark in PROMPT_MARK:
        if mark in prompt:
            return key
    return "blog"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, payload=None, content_type="application/json", raw=None):
        body = raw if raw is not None else json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._api("GET")

    def do_POST(self):
        self._api("POST")

    def do_PUT(self):
        self._api("PUT")

    def do_DELETE(self):
        self._api("DELETE")

    def _api(self, method):
        url = urlsplit(self.path)
        path = url.path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not path.startswith("/api/"):
            if method == "GET":
                self._static(path)
            else:
                self._send(404)
            return
        if path == "/api/auth/status":
            return self._send(200, {"authenticated": True, "member_grade": "pro", "user": {"id": "t1", "name": "시험"}})
        if path == "/api/account/model-selection":
            return self._send(200, {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"})
        if path == "/api/projects":
            return self._send(200, {"projects": [{"id": PROJECT, "name": "의원3종"}]})
        if path == "/api/pc/pairings":
            return self._send(200, {"links": []})
        if path == "/api/chat/stream":
            return self._chat(raw)
        if path == FILES:
            return self._files_collection(method, raw)
        if path.startswith(FILES + "/"):
            return self._file_item(method, path[len(FILES) + 1:], raw)
        return self._send(404, {})

    def _static(self, path):
        if path in ("/apps/council", "/apps/council/"):
            target = STATIC / "index.html"
        elif path.startswith("/apps/council/static/"):
            target = (STATIC / path.partition("/static/")[2]).resolve()
            if not target.is_relative_to(STATIC):
                return self.send_error(404)
        elif path in ("/padiem-tokens.css", "/padiem-themes.css"):
            target = THEMES / path[1:]
        else:
            return self.send_error(404)
        if not target.is_file():
            return self.send_error(404)
        data = target.read_bytes()
        self._send(200, raw=data, content_type=mimetypes.guess_type(str(target))[0] or "application/octet-stream")

    def _chat(self, raw):
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}
        prompt = ""
        try:
            prompt = body["messages"][0]["content"]
        except Exception:
            pass
        key = _platform_of(prompt)
        S["chat_inflight"] += 1
        S["chat_max"] = max(S["chat_max"], S["chat_inflight"])
        S["chat"].append({"platform": key, "prompt": prompt})
        try:
            wait = S["chat_delay"].get(key, 0)
            if wait:
                time.sleep(wait)
            if S["login_chat"] == key:
                return self._send(401, {"error": {"code": "login_required"}})
            if S["fail_chat"].get(key, 0) > 0:
                S["fail_chat"][key] -= 1
                return self._send(500, {"error": {"code": "upstream_failed"}})
            text = ANSWER[key]
        finally:
            S["chat_inflight"] -= 1
        body_text = ("data: " + json.dumps({"delta": text}, ensure_ascii=False)
                     + '\n\nevent: done\ndata: {"done":true}\n\n')
        self._send(200, raw=body_text.encode("utf-8"), content_type="text/event-stream")

    def _files_collection(self, method, raw):
        if method == "GET":
            if S["fail_list"]:
                return self._send(503, {"error": {"code": "store_unavailable"}})
            return self._send(200, {"files": [_meta(f) for f in S["files"].values()]})
        if method != "POST":
            return self._send(405)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if ctype == "application/octet-stream":
            name = unquote(self.headers.get("X-Padiem-Filename") or "photo")
            media = self.headers.get("X-Padiem-Media-Type") or "application/octet-stream"
            f = _add(name, media_type=media, bytes_=raw)
            return self._send(200, {"file": _meta(f)})
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        name = body.get("name", "")
        doc_kind = body.get("doc_kind", "") or ""
        if name in S["fail_post_names"]:
            return self._send(503, {"error": {"code": "store_unavailable"}})
        if doc_kind:
            same = next((f for f in S["files"].values()
                         if f["name"] == name and f["doc_kind"] == doc_kind), None)
            if same:
                return self._send(409, {"error": {"code": "name_taken",
                                                  "existing": {"id": same["id"], "name": same["name"]}}})
        if name == ROSTER:
            S["roster_posts"] += 1
        f = _add(name, media_type=body.get("media_type", "text/plain"), doc_kind=doc_kind,
                 content=body.get("text", ""))
        return self._send(200, {"file": _meta(f)})

    def _file_item(self, method, rest, raw):
        parts = rest.split("/")
        fid = parts[0]
        tail = "/".join(parts[1:])
        f = S["files"].get(fid)
        if method == "GET" and tail == "original":
            if not f:
                return self._send(404, {})
            if f["bytes"] is not None:
                return self._send(200, raw=f["bytes"], content_type=f["media_type"] or "application/octet-stream")
            return self._send(200, raw=f["content"].encode("utf-8"), content_type="text/plain; charset=utf-8")
        if method == "POST" and tail == "restore":
            t = S["trash"].pop(fid, None)
            if not t:
                return self._send(404, {})
            S["files"][fid] = t
            return self._send(200, {"file": _meta(t)})
        if method == "DELETE" and tail == "permanent":
            if fid not in S["trash"]:
                return self._send(404, {})
            gone = S["trash"].pop(fid)
            S["permanent"].append(fid)
            S["permanent_names"][fid] = gone.get("name", "")
            return self._send(204, raw=b"")
        if not f:
            return self._send(404, {})
        if method == "DELETE":
            S["trash"][fid] = S["files"].pop(fid)
            return self._send(204, raw=b"")
        if method == "GET":
            payload = {**_meta(f), "content": f["content"]}
            return self._send(200, {"file": payload})
        if method == "PUT":
            if f["media_type"] != "text/plain":
                S["puts"].append([fid, 422])
                return self._send(422, {"error": {"code": "invalid_document",
                                                  "message": "글 문서만 덮어쓸 수 있습니다."}})
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                body = {}
            f["content"] = body.get("text", "")
            S["puts"].append([fid, 200])


            return self._send(200, {"file": _meta(f), "previous": None})
        return self._send(405)


@pytest.fixture(scope="module")
def browser():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            instance = pw.chromium.launch(headless=True)
            try:
                yield instance
            finally:
                instance.close()
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _open(browser, width=390, style="light", files=None, **extra):
    _reset(files, **extra)
    ctx = browser.new_context(viewport={"width": width, "height": HEIGHTS[width]}, locale="ko-KR",
                              timezone_id="Asia/Seoul", reduced_motion="reduce")
    ctx.set_default_timeout(8000)
    ctx.add_init_script(
        "localStorage.removeItem('padiem-council-tool');"
        + "localStorage.setItem('padiem-council-style', '%s');" % style
    )
    try:
        page = ctx.new_page()
        page.goto(BASE)
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        yield page, S
    finally:
        ctx.close()


def _tool(page, tool):
    page.locator(f'button.council-card-select[data-tool="{tool}"]').first.click()
    page.locator(f'html[data-active-tool="{tool}"] #councilBack').wait_for()
    page.wait_for_timeout(200)


def _pick_photos(page, names):
    data = page.evaluate(
        "Array.from(atob(document.createElement('canvas').toDataURL('image/png').split(',')[1]),"
        " c => c.charCodeAt(0))")
    page.locator("#councilSnsPhotoInput").set_input_files(
        [{"name": n, "mimeType": "image/png", "buffer": bytes(data)} for n in names]
    )


def _photo(page, names=("new.png",)):
    _pick_photos(page, names)
    page.wait_for_function(
        "names => { const shown = Array.from(document.querySelectorAll('.council-photo-name'))"
        ".map(n => n.textContent); return names.every(n => shown.includes(n)); }",
        arg=list(names))


def _fill(page, event="주민 정원 사업 설명회", content="정원 사업 신청 방법 안내"):
    page.locator("#councilSnsForm [name=event]").fill(event)
    page.locator("#councilSnsForm [name=content]").fill(content)


def _tab(page, key):
    page.locator(f'.council-sns-tab[data-platform="{key}"]').click()


def _output(page):
    return page.locator("#councilSnsOutput").input_value()


def _batch_done(page):
    page.wait_for_function(
        "() => !document.querySelector('#councilSnsGenerateAll').disabled"
        " && !document.querySelector('#councilSnsGenerate').disabled", timeout=15000)


def _batch(page):
    page.locator("#councilSnsGenerateAll").click()
    _batch_done(page)


def _roster_files():
    return [f for f in S["files"].values() if f["name"] == ROSTER]


def _roster_json(f=None):
    f = f or _roster_files()[0]
    return json.loads(f["content"])


def rgba(value):
    value = value.strip().lower()
    if value == "transparent":
        return [0, 0, 0, 0]
    vals = [float(v) for v in re.findall(r"[-+]?(?:\d*\.)?\d+", value)]
    if value.startswith("color(srgb"):
        return [*vals[:3], vals[3] if len(vals) > 3 else 1]
    return [*[v / 255 for v in vals[:3]], vals[3] if len(vals) > 3 else 1]


def contrast(ink, surface, under="rgb(255, 255, 255)"):
    def comp(a, b):
        return [a[i] * a[3] + b[i] * (1 - a[3]) for i in range(3)]

    def lum(rgb):
        def ch(v):
            return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
        return sum(c * ch(v) for c, v in zip((.2126, .7152, .0722), rgb))

    bg = comp(rgba(surface), comp(rgba(under), [1, 1, 1]))
    fg = comp(rgba(ink), bg)
    x, y = lum(fg), lum(bg)
    return (max(x, y) + .05) / (min(x, y) + .05)


def test_one_press_builds_three_in_order_and_each_tab_keeps_its_own(browser):
    with _open(browser, 390, chat_delay={"blog": 0.8}) as (page, state):
        _tool(page, "sns")
        _fill(page)
        page.locator("#councilSnsGenerateAll").click()
        page.wait_for_function(
            "() => (document.querySelector('#councilSnsNotice').textContent || '').includes('3개 중 1개 만드는 중 — 블로그')")
        busy = page.evaluate("""() => ({
            gen: document.querySelector('#councilSnsGenerate').disabled,
            all: document.querySelector('#councilSnsGenerateAll').disabled,
            save: document.querySelector('#councilSnsSave').disabled })""")
        assert busy == {"gen": True, "all": True, "save": True}, busy
        _batch_done(page)
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '세 매체 글이 준비됐습니다. 탭을 눌러 확인하세요.'")
        # one at a time, in the order blog -> facebook -> instagram
        assert [c["platform"] for c in state["chat"]] == list(PLATFORMS), state["chat"]
        assert state["chat_max"] == 1, state["chat_max"]
        for key in PLATFORMS:
            _tab(page, key)
            page.wait_for_function(
                "t => document.querySelector('#councilSnsOutput').value === t", arg=ANSWER[key])
            assert page.locator("#councilSnsResultTitle").inner_text() == {
                "blog": "블로그 게시글", "facebook": "페이스북 게시글",
                "instagram": "인스타그램 게시글"}[key]
            assert page.locator("#councilSnsResult").is_visible()
            tab = page.locator(f'.council-sns-tab[data-platform="{key}"]')
            assert tab.locator(".council-sns-tab-check").inner_text().strip() == "✓"
            assert "글 있음" in tab.inner_text()
        # the request text is the shipped buildSnsPrompt with only the medium changed
        assert "다음 행사 정보를 바탕으로 블로그 게시글:" in state["chat"][0]["prompt"]
        assert "다음 행사 정보를 바탕으로 인스타그램 게시글:" in state["chat"][2]["prompt"]
        assert "행사명: 주민 정원 사업 설명회" in state["chat"][1]["prompt"]


def test_tab_without_a_post_hides_the_result_and_hand_edits_stay(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page)
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsOutput').value === '블로그 제목\\n\\n블로그 본문입니다.'")
        page.locator("#councilSnsEdit").click()
        page.locator("#councilSnsOutput").fill("손으로 고친 블로그 글")
        _tab(page, "facebook")
        line = page.locator("#councilSnsEmptyLine")
        line.wait_for(state="visible")
        assert line.inner_text().strip() == "페이스북 글은 아직 없습니다."
        assert page.locator("#councilSnsResult").is_hidden()
        assert page.locator("#councilSnsResultTitle").inner_text() == "페이스북 게시글"
        assert page.locator('.council-sns-tab[data-platform="facebook"] .council-sns-tab-check').count() == 0
        _tab(page, "blog")
        assert _output(page) == "손으로 고친 블로그 글"
        assert page.locator("#councilSnsEmptyLine").is_hidden()
        assert page.locator("#councilSnsResult").is_visible()


def test_switching_tabs_while_building_never_moves_the_post(browser):
    with _open(browser, 390, chat_delay={"blog": 0.8}) as (page, state):
        _tool(page, "sns")
        _fill(page)
        page.locator("#councilSnsGenerateAll").click()
        _tab(page, "instagram")
        # #10579 6: while building, the '아직 없습니다' line never shows.
        assert page.locator("#councilSnsEmptyLine").is_hidden()
        assert page.locator("#councilSnsEmptyLine").text_content() == ""
        _batch_done(page)
        page.wait_for_function(
            "() => document.querySelector('#councilSnsOutput').value === '인스타그램 본문입니다.'")
        # the tab the owner moved to was never changed by the build
        assert page.locator('.council-sns-tab[data-platform="instagram"]').get_attribute("aria-pressed") == "true"
        _tab(page, "blog")
        page.wait_for_function(
            "() => document.querySelector('#councilSnsOutput').value === '블로그 제목\\n\\n블로그 본문입니다.'")
        _tab(page, "facebook")
        page.wait_for_function("() => document.querySelector('#councilSnsOutput').value === '페이스북 본문입니다.'")


def test_second_failure_keeps_first_and_third_and_retry_rebuilds_that_one(browser):
    with _open(browser, 390, fail_chat={"facebook": 1}) as (page, state):
        _tool(page, "sns")
        _fill(page)
        _batch(page)
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent.includes('페이스북 글을 만들지 못했습니다.')")
        retry = page.locator("#councilSnsNotice .council-notice-retry")
        assert retry.inner_text().strip() == "페이스북 다시 만들기"
        _tab(page, "blog")
        assert _output(page).startswith("블로그 제목")
        _tab(page, "instagram")
        assert _output(page) == "인스타그램 본문입니다."
        _tab(page, "facebook")
        assert _output(page) == ""
        assert page.locator("#councilSnsEmptyLine").is_visible()
        _batch_done(page)
        # rebuilt from the blog tab: the answer still lands in the medium that
        # failed, and the tab on screen is not changed under the owner
        _tab(page, "blog")
        retry.click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '페이스북 글을 만들었습니다.'")
        assert page.locator('.council-sns-tab[data-platform="blog"]').get_attribute("aria-pressed") == "true"
        assert _output(page).startswith("블로그 제목")
        assert page.locator('.council-sns-tab[data-platform="facebook"] .council-sns-tab-check').count() == 1
        _tab(page, "facebook")
        page.wait_for_function("() => document.querySelector('#councilSnsOutput').value === '페이스북 본문입니다.'")
        assert [c["platform"] for c in state["chat"]] == ["blog", "facebook", "instagram", "facebook"]


def test_two_failures_show_both_rows_and_login_loss_stops_at_once(browser):
    with _open(browser, 390, fail_chat={"blog": 1, "instagram": 1}) as (page, state):
        _tool(page, "sns")
        _fill(page)
        _batch(page)
        page.wait_for_function(
            "() => document.querySelectorAll('#councilSnsNotice .council-sns-failure-row').length === 2")
        texts = page.locator("#councilSnsNotice .council-sns-failure-text").all_inner_texts()
        assert texts == ["블로그 글을 만들지 못했습니다.", "인스타그램 글을 만들지 못했습니다."], texts
        labels = [b.inner_text().strip() for b in
                  page.locator("#councilSnsNotice .council-notice-retry").all()]
        assert labels == ["블로그 다시 만들기", "인스타그램 다시 만들기"], labels
        _tab(page, "facebook")
        assert _output(page) == "페이스북 본문입니다."
    with _open(browser, 390, login_chat="facebook") as (page, state):
        _tool(page, "sns")
        _fill(page)
        _batch(page)
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent.includes('로그인이 필요합니다')")
        assert [c["platform"] for c in state["chat"]] == ["blog", "facebook"], state["chat"]
        assert page.locator("#councilSnsNotice .council-notice-retry").count() == 1


def test_typing_during_the_build_mixes_into_no_post(browser):
    with _open(browser, 390, chat_delay={"blog": 0.6}) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 정원 행사", content="정원 행사 내용")
        page.locator("#councilSnsGenerateAll").click()
        page.wait_for_function(
            "() => (document.querySelector('#councilSnsNotice').textContent || '').includes('만드는 중')")
        page.locator("#councilSnsForm [name=event]").fill("나중에 바꾼 행사")
        _batch_done(page)
        assert len(state["chat"]) == 3
        for call in state["chat"]:
            assert "행사명: 겨울 정원 행사" in call["prompt"], call["prompt"]
            assert "나중에 바꾼 행사" not in call["prompt"], call["prompt"]


def test_save_all_uses_own_names_renames_a_clash_and_writes_the_roster_once(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 행사", content="행사 내용")
        _photo(page, ["현장.png"])
        _batch(page)
        page.wait_for_timeout(300)
        before = state["roster_posts"]
        last = len(state["chat"])
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '3개 글을 내 기록에 저장했습니다.'")
        assert len(state["chat"]) == last
        names = sorted(f["name"] for f in state["files"].values() if f["doc_kind"] == "sns")
        assert [n.split("_")[1] for n in names] == ["블로그", "인스타그램", "페이스북"], names
        assert all(f["name"].startswith("SNS_") and f["name"].endswith(".txt")
                   for f in state["files"].values() if f["doc_kind"] == "sns")
        # the roster was written once for the whole save and names all three posts
        assert state["roster_posts"] == before + 1, (before, state["roster_posts"])
        roster = _roster_json()
        assert len(roster["posts"]) == 3, roster["posts"]
        for entries in roster["posts"].values():
            assert [e["name"] for e in entries] == ["현장.png"], entries
        assert [p["name"] for p in roster["photos"]] == ["현장.png"]
        assert page.locator("#councilSnsSaveAll").count() == 0
        # two edited posts bring the button back as '두 글 모두 저장'; a taken
        # name is skipped with (2) and never asked about, never overwritten
        _tab(page, "blog")
        # #10579 1: a finished build shows the preview; the textarea belongs to 고치기.
        page.locator("#councilSnsEdit").click()
        page.locator("#councilSnsOutput").fill("고친 블로그 글")
        _tab(page, "instagram")
        page.locator("#councilSnsOutput").fill("고친 인스타그램 글")
        page.wait_for_function(
            "() => document.querySelector('#councilSnsSaveAll').textContent === '두 글 모두 저장'")
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '2개 글을 내 기록에 저장했습니다.'")
        assert page.locator(".council-save-choice").count() == 0
        names = sorted(f["name"] for f in state["files"].values() if f["doc_kind"] == "sns")
        assert sum("(2)" in n for n in names) == 2, names
        assert not any(code != 200 for _, code in state["puts"]), state["puts"]


def test_save_all_partial_failure_keeps_what_worked_and_names_the_rest(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 행사", content="행사 내용")
        _batch(page)
        page.wait_for_timeout(200)
        assert not [f for f in state["files"].values() if f["doc_kind"] == "sns"]
        today = page.evaluate(
            "() => { const d = new Date(); const p = n => n < 10 ? '0' + n : String(n);"
            " return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()); }")
        state["fail_post_names"].add("SNS_페이스북_겨울 행사_" + today + ".txt")
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function(
            "() => document.querySelectorAll('#councilSnsNotice .council-sns-failure-row').length === 1")
        assert page.locator("#councilSnsNotice .council-sns-failure-text").inner_text().strip() == "페이스북 글을 저장하지 못했습니다."
        assert page.locator("#councilSnsNotice .council-notice-retry").inner_text().strip() == "다시 시도"
        saved = sorted(f["name"] for f in state["files"].values() if f["doc_kind"] == "sns")
        assert len(saved) == 2 and all("페이스북" not in n for n in saved), saved
        _tab(page, "blog")
        page.wait_for_timeout(50)
        assert page.locator("#councilSnsSaveAll").count() == 0
        state["fail_post_names"].clear()
        page.locator("#councilSnsNotice .council-notice-retry").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '1개 글을 내 기록에 저장했습니다.'")
        assert len([f for f in state["files"].values() if f["doc_kind"] == "sns"]) == 3


def test_start_new_post_clears_all_three_and_asks_first(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page)
        _batch(page)
        page.wait_for_timeout(200)
        page.locator("#councilSnsNewPost").click()
        confirm = page.locator("#councilSnsNewPostConfirm")
        confirm.wait_for(state="visible")
        assert "저장하지 않은 글이 있습니다. 새로 시작할까요?" in confirm.inner_text()
        confirm.get_by_role("button", name="새로 시작").click()
        page.wait_for_timeout(400)
        for key in PLATFORMS:
            _tab(page, key)
            page.wait_for_timeout(50)
            assert _output(page) == "", key
            assert page.locator("#councilSnsResult").is_hidden(), key
            # #10579 6: no medium holds a post, so the line stays hidden and empty.
            assert page.locator("#councilSnsEmptyLine").is_hidden(), key
            assert page.locator("#councilSnsEmptyLine").text_content() == "", key
            assert page.locator(f'.council-sns-tab[data-platform="{key}"] .council-sns-tab-check').count() == 0
        # a saved post does not ask
        _fill(page, event="행사", content="내용")
        page.locator("#councilSnsGenerateAll").click()
        _batch_done(page)
        page.wait_for_timeout(200)
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '3개 글을 내 기록에 저장했습니다.'")
        page.locator("#councilSnsNewPost").click()
        page.wait_for_timeout(200)
        assert page.locator("#councilSnsNewPostConfirm").is_hidden()
        assert _output(page) == ""


def test_reopened_post_lands_in_its_own_tab_only(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 행사", content="행사 내용")
        _batch(page)
        page.wait_for_timeout(200)
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '3개 글을 내 기록에 저장했습니다.'")
        page.wait_for_timeout(300)
        _tab(page, "blog")
        # #10579 1: editing starts from 고치기; the build result is a preview first.
        page.locator("#councilSnsEdit").click()
        page.locator("#councilSnsOutput").fill("저장하지 않은 블로그 글")
        _tab(page, "instagram")
        page.locator("#councilSnsOutput").fill("저장하지 않은 인스타그램 글")
        page.locator("#councilSnsSaved .council-saved-open").first.wait_for()
        assert page.locator("#councilSnsSaved .council-saved-open", has_text="페이스북").count() == 1
        page.locator("#councilSnsSaved .council-saved-open", has_text="페이스북").click()
        page.wait_for_function("() => document.querySelector('#councilSnsOutput').value === '페이스북 본문입니다.'")
        assert page.locator('.council-sns-tab[data-platform="facebook"]').get_attribute("aria-pressed") == "true"
        _tab(page, "blog")
        assert _output(page) == "저장하지 않은 블로그 글"
        _tab(page, "instagram")
        assert _output(page) == "저장하지 않은 인스타그램 글"


def test_photo_a_saved_post_still_names_stays_in_the_project(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 행사", content="행사 내용")
        _photo(page, ["같은.png"])
        _batch(page)
        page.wait_for_timeout(200)
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function(
            "() => document.querySelector('#councilSnsNotice').textContent === '3개 글을 내 기록에 저장했습니다.'")
        page.wait_for_timeout(300)
        photo_id = next(f["id"] for f in state["files"].values() if f["name"] == "같은.png")
        page.locator(".council-photo-remove").first.click()
        page.locator(".council-photo-confirm-yes").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '0장'")
        note = page.locator(".council-photo-trash-notice")
        note.wait_for(state="visible")
        assert note.inner_text().strip() == "이 글에서 사진을 뺐습니다. 저장한 글에는 그대로 있습니다."
        assert note.locator(".council-photo-trash-undo").count() == 0
        page.wait_for_timeout(500)
        assert photo_id in state["files"] and photo_id not in state["trash"]
        roster = _roster_json()
        assert len(roster["posts"]) == 3, roster["posts"]
        for entries in roster["posts"].values():
            assert "같은.png" in [e["name"] for e in entries], entries
        # a photo no saved post names still goes to the trash with 되돌리기
        _photo(page, ["새.png"])
        page.wait_for_timeout(400)
        new_id = next(f["id"] for f in state["files"].values() if f["name"] == "새.png")
        page.locator(".council-photo-remove").first.click()
        page.locator(".council-photo-confirm-yes").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '0장'")
        page.wait_for_function(
            "() => document.querySelector('.council-photo-trash-notice').textContent.includes('사진을 지웠습니다')")
        assert page.locator(".council-photo-trash-undo").count() == 1
        assert new_id in state["trash"] and new_id not in state["files"]


_LAYOUT_SHAPE = """() => {
    const bg = (node) => { let n = node; while (n && n.nodeType === 1) {
        const v = getComputedStyle(n).backgroundColor;
        if (v && v !== 'transparent' && v !== 'rgba(0, 0, 0, 0)') return v;
        n = n.parentElement; } return 'rgb(255, 255, 255)'; };
    const pick = (id) => { const b = document.getElementById(id), cs = getComputedStyle(b), r = b.getBoundingClientRect();
        return {h: r.height, w: r.width, color: cs.color, bg: cs.backgroundColor,
                border: parseFloat(cs.borderTopWidth), under: bg(b.parentElement)}; };
    const np = document.getElementById('councilSnsNewPost'), ed = document.getElementById('councilSnsEdit');
    return {overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        buttons: ['councilSnsGenerate', 'councilSnsGenerateAll', 'councilSnsSaveAll',
                  'councilSnsNewPost', 'councilSnsEdit'].map(pick),
        same: getComputedStyle(np).backgroundColor === getComputedStyle(ed).backgroundColor
              && getComputedStyle(np).borderTopColor === getComputedStyle(ed).borderTopColor};
}"""


def test_new_buttons_clear_layout_and_contrast_in_five_styles(browser):
    for width in (360, 390, 820, 1280):
        # The five styles are one html[data-style] switch, so one opened page
        # covers all of them instead of loading the app twenty times.
        with _open(browser, width, style=STYLES[0]) as (page, state):
            _tool(page, "sns")
            _fill(page)
            page.locator("#councilSnsGenerateAll").click()
            _batch_done(page)
            for style in STYLES:
                page.evaluate("s => { document.documentElement.dataset.style = s; }", style)
                page.wait_for_timeout(60)
                m = page.evaluate(_LAYOUT_SHAPE)
                assert m["overflow"] <= 0, (width, style, m)
                for b in m["buttons"]:
                    assert b["h"] >= 44, (width, style, b)
                    assert contrast(b["color"], b["bg"], b["under"]) >= 4.5, (width, style, b)
                assert m["buttons"][1]["border"] >= 1, (width, style, m["buttons"][1])
                assert m["same"], (width, style)
# ── #10579 review: the eight findings, one test per behaviour ───────────────

_SHAPE = """() => { const p = document.querySelector('#councilSnsPreview'), b = document.querySelector('#councilSnsOutput');
  return {preview: !p.hidden, hiddenBox: b.hidden, edit: document.querySelector('#councilSnsEdit').textContent,
          text: p.innerText, photos: Array.from(p.querySelectorAll('img')).map(i => i.alt)}; }"""

_MARKER_SHAPE = """() => { const line = document.querySelector('#councilSnsNotice'),
  box = line.querySelector('.council-sns-failure-rows'), lr = line.getBoundingClientRect(), br = box.getBoundingClientRect();
  return {col: getComputedStyle(box).gridColumnStart, lineH: lr.height, rowsH: br.height,
          gapLeft: br.left - lr.left, padLeft: parseFloat(getComputedStyle(line).paddingLeft),
          rowCount: box.querySelectorAll('.council-sns-failure-row').length}; }"""

def test_batch_result_shows_preview_with_photo_and_button_names_match(browser):
    with _open(browser, 390, chat_delay={"facebook": 0.8}) as (page, state):
        _tool(page, "sns")
        _fill(page)
        _photo(page, ["현장.png"])
        page.locator("#councilSnsGenerateAll").click()
        # the moment the first post lands, the preview (with its photo) shows
        page.wait_for_function("t => document.querySelector('#councilSnsOutput').value === t", arg=ANSWER["blog"])
        first = page.evaluate(_SHAPE)
        assert first["preview"] and first["hiddenBox"] and first["edit"] == "고치기", first
        assert first["photos"] == ["현장.png"], first
        _batch_done(page)
        page.wait_for_function("() => document.querySelector('#councilSnsNotice').textContent === '세 매체 글이 준비됐습니다. 탭을 눌러 확인하세요.'")
        for key in PLATFORMS:
            _tab(page, key)
            seen = page.evaluate(_SHAPE)
            assert seen["preview"] and seen["hiddenBox"] and seen["edit"] == "고치기", (key, seen)
            assert ANSWER[key] in seen["text"] and seen["photos"] == ["현장.png"], (key, seen)
        # 고치기 keeps every tab in the edit screen, and the button says so
        page.locator("#councilSnsEdit").click()
        assert page.locator("#councilSnsEdit").inner_text().strip() == "미리보기로"
        for key in ("instagram", "blog"):
            _tab(page, key)
            assert page.locator("#councilSnsOutput").is_visible() and page.locator("#councilSnsPreview").is_hidden()
            assert page.locator("#councilSnsEdit").inner_text().strip() == "미리보기로"
        assert _output(page).startswith("블로그 제목")

def test_new_batch_clears_old_posts_and_a_failed_medium_is_not_saved(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 행사", content="겨울 행사 내용")
        _batch(page)
        page.wait_for_timeout(200)
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function("() => document.querySelector('#councilSnsNotice').textContent === '3개 글을 내 기록에 저장했습니다.'")
        page.wait_for_timeout(200)
        # a new event, and facebook fails: the old facebook post must not linger
        page.locator("#councilSnsForm [name=event]").fill("봄 행사")
        state["fail_chat"]["facebook"] = 1
        _batch(page)
        page.wait_for_function("() => document.querySelector('#councilSnsNotice').textContent.includes('페이스북 글을 만들지 못했습니다.')")
        _tab(page, "facebook")
        assert _output(page) == "" and page.locator("#councilSnsResult").is_hidden()
        assert page.locator('.council-sns-tab[data-platform="facebook"] .council-sns-tab-check').count() == 0
        _tab(page, "blog")
        assert page.locator("#councilSnsSaveAll").inner_text().strip() == "두 글 모두 저장"
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function("() => document.querySelector('#councilSnsNotice').textContent === '2개 글을 내 기록에 저장했습니다.'")
        _tab(page, "facebook")
        assert page.locator("#councilSnsSave").is_disabled() and _output(page) == ""
        names = sorted(f["name"] for f in state["files"].values() if f["doc_kind"] == "sns")
        assert sorted(n.split("_")[1] for n in names if "봄 행사" in n) == ["블로그", "인스타그램"], names

def test_unsaved_posts_ask_before_a_new_batch_and_cancel_keeps_them(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page)
        _photo(page, ["현장.png"])
        _batch(page)
        page.wait_for_timeout(150)
        calls = len(state["chat"])
        page.locator("#councilSnsGenerateAll").click()
        confirm = page.locator("#councilSnsBatchConfirm")
        confirm.wait_for(state="visible")
        assert "저장하지 않은 글이 있습니다. 새로 만들까요?" in confirm.inner_text()
        assert confirm.get_by_role("button", name="새로 만들기").count() == 1
        assert confirm.get_by_role("button", name="취소").count() == 1
        page.wait_for_timeout(250)
        assert len(state["chat"]) == calls, state["chat"]
        confirm.get_by_role("button", name="취소").click()
        confirm.wait_for(state="hidden")
        for key in PLATFORMS:
            _tab(page, key)
            assert _output(page) == ANSWER[key], key
        assert page.locator("#councilSnsForm [name=event]").input_value() == "주민 정원 사업 설명회"
        assert page.locator("#councilSnsForm [name=content]").input_value() == "정원 사업 신청 방법 안내"
        assert page.locator(".council-photo-name").first.inner_text() == "현장.png"
        page.locator("#councilSnsGenerateAll").click()
        confirm.wait_for(state="visible")
        confirm.get_by_role("button", name="새로 만들기").click()
        _batch_done(page)
        assert len(state["chat"]) == calls + 3
        for key in PLATFORMS:
            _tab(page, key)
            assert _output(page) == ANSWER[key], key

def test_save_keeps_the_medium_pressed_even_after_switching_tabs(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 행사", content="행사 내용")
        _batch(page)
        page.wait_for_timeout(200)
        _tab(page, "blog")
        page.locator("#councilSnsEdit").click()
        page.locator("#councilSnsSave").click()
        page.wait_for_function("() => document.querySelector('#councilSnsNotice').textContent.includes('내 기록에 저장했습니다')")
        page.locator("#councilSnsOutput").fill("고친 블로그 글")
        page.wait_for_timeout(150)
        page.locator("#councilSnsSave").click()
        page.locator(".council-save-choice").wait_for(state="visible")
        # move to another medium while the name question is still open
        _tab(page, "facebook")
        page.locator("#councilSnsOutput").fill("페이스북에 적은 다른 글")
        page.locator(".council-save-as-new").click()
        page.wait_for_function("() => document.querySelectorAll('#councilSnsSaved .council-saved-open').length === 2")
        page.wait_for_timeout(300)
        sns_files = [f for f in state["files"].values() if f["doc_kind"] == "sns"]
        assert sorted(f["content"] for f in sns_files) == ["고친 블로그 글", "블로그 제목\n\n블로그 본문입니다."], sns_files
        assert any("블로그" in f["name"] and "(2)" in f["name"] for f in sns_files), sns_files
        roster = _roster_json()
        assert roster["draft"]["platform"] == "blog" and roster["draft"]["text"] == "고친 블로그 글", roster["draft"]
        # the other medium's hand edit was never saved and is still there
        assert _output(page) == "페이스북에 적은 다른 글"
        assert page.locator('.council-sns-tab[data-platform="facebook"] .council-sns-tab-check').count() == 1
        _tab(page, "instagram")
        assert _output(page) == "인스타그램 본문입니다."

def test_offtopic_notice_is_per_medium_and_uses_its_own_event_words(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        # only the instagram answer misses the event words
        _fill(page, event="블로그 페이스북", content="정원 사업 신청 방법 안내")
        _batch(page)
        notice = page.locator("#councilSnsResultOfftopic")
        for key, visible in (("blog", False), ("facebook", False), ("instagram", True)):
            _tab(page, key)
            assert notice.is_visible() == visible, key
        page.locator("#councilSnsEdit").click()
        page.locator("#councilSnsOutput").fill("인스타그램에 블로그 얘기 추가")
        assert notice.is_hidden()
        _tab(page, "blog")
        page.locator("#councilSnsOutput").fill("행사와 상관없는 글")
        assert notice.is_visible()
        _tab(page, "facebook")
        assert notice.is_hidden()

def test_each_failure_row_retries_only_its_own_medium(browser):
    with _open(browser, 390, fail_chat={"blog": 1, "instagram": 1}) as (page, state):
        _tool(page, "sns")
        _fill(page)
        _batch(page)
        rows = page.locator("#councilSnsNotice .council-sns-failure-row")
        rows.first.wait_for(state="visible")
        assert rows.count() == 2
        page.locator("#councilSnsNotice .council-notice-retry", has_text="블로그 다시 만들기").click()
        page.wait_for_function("() => document.querySelectorAll('#councilSnsNotice .council-sns-failure-row').length === 1")
        _batch_done(page)
        assert page.locator("#councilSnsNotice .council-sns-failure-text").all_inner_texts() == ["인스타그램 글을 만들지 못했습니다."]
        assert page.locator("#councilSnsNotice .council-notice-retry").inner_text().strip() == "인스타그램 다시 만들기"
        # the '!' keeps its own column beside the row, never a line of its own
        m = page.evaluate(_MARKER_SHAPE)
        assert m["col"] == "2" and m["rowCount"] == 1, m
        assert m["gapLeft"] >= m["padLeft"] + MARKER_COLUMN_MIN, m
        assert m["lineH"] <= m["rowsH"] + MARKER_ROW_SLACK, m
        page.locator("#councilSnsNotice .council-notice-retry").click()
        page.wait_for_function("() => document.querySelector('#councilSnsNotice').textContent === '인스타그램 글을 만들었습니다.'")
        _batch_done(page)
        for key in PLATFORMS:
            _tab(page, key)
            assert _output(page) == ANSWER[key], key
        assert [c["platform"] for c in state["chat"]] == ["blog", "facebook", "instagram", "blog", "instagram"]
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _fill(page, event="겨울 행사", content="행사 내용")
        _batch(page)
        page.wait_for_timeout(150)
        today = page.evaluate("() => { const d = new Date(), p = n => n < 10 ? '0' + n : String(n); return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()); }")
        state["fail_post_names"].update(["SNS_블로그_겨울 행사_" + today + ".txt", "SNS_인스타그램_겨울 행사_" + today + ".txt"])
        page.locator("#councilSnsSaveAll").click()
        page.wait_for_function("() => document.querySelectorAll('#councilSnsNotice .council-sns-failure-row').length === 2")
        state["fail_post_names"].clear()
        page.locator("#councilSnsNotice .council-notice-retry").first.click()
        page.wait_for_function("() => document.querySelectorAll('#councilSnsNotice .council-sns-failure-row').length === 1")
        assert page.locator("#councilSnsNotice .council-sns-failure-text").all_inner_texts() == ["인스타그램 글을 저장하지 못했습니다."]
        saved = sorted(f["name"] for f in state["files"].values() if f["doc_kind"] == "sns")
        assert len(saved) == 2 and any("블로그" in n for n in saved) and all("인스타그램" not in n for n in saved), saved
        page.locator("#councilSnsNotice .council-notice-retry").click()
        page.wait_for_function("() => document.querySelector('#councilSnsNotice').textContent === '1개 글을 내 기록에 저장했습니다.'")
        assert len([f for f in state["files"].values() if f["doc_kind"] == "sns"]) == 3

def test_empty_line_shows_only_between_media_and_lines_up_with_the_form(browser):
    with _open(browser, 390, fail_chat={"facebook": 1}, chat_delay={"blog": 0.8}) as (page, state):
        _tool(page, "sns")
        for width in (390, 1280):
            if width != 390:
                # same tab, wider window: the second width needs no second browser.
                _reset(fail_chat={"facebook": 1}, chat_delay={"blog": 0.8})
                page.set_viewport_size({"width": width, "height": HEIGHTS[width]})
                page.goto(BASE)
                page.locator("#councilAuthAction", has_text="내 계정").wait_for()
                _tool(page, "sns")
            line = page.locator("#councilSnsEmptyLine")
            assert line.is_hidden(), width
            _fill(page)
            page.locator("#councilSnsGenerateAll").click()
            page.wait_for_function("() => (document.querySelector('#councilSnsNotice').textContent || '').includes('만드는 중')")
            _tab(page, "facebook")
            assert line.is_hidden() and line.text_content() == "", width
            _batch_done(page)
            page.wait_for_function("() => !document.querySelector('#councilSnsEmptyLine').hidden")
            assert line.inner_text().strip() == "페이스북 글은 아직 없습니다.", width
            edges = page.evaluate("() => ({line: document.querySelector('#councilSnsEmptyLine').getBoundingClientRect().left,"
                                  " form: document.querySelector('#councilSnsForm').getBoundingClientRect().left})")
            assert abs(edges["line"] - edges["form"]) <= EDGE_TOLERANCE, (width, edges)
            _tab(page, "blog")
            assert line.is_hidden(), width

def test_phone_buttons_share_the_line_and_only_the_pressed_one_says_busy(browser):
    _PHONE_JS = ("() => { const g = document.querySelector('#councilSnsGenerate').getBoundingClientRect(),"
                 " a = document.querySelector('#councilSnsGenerateAll').getBoundingClientRect(),"
                 " f = document.querySelector('#councilSnsForm .council-form-actions').getBoundingClientRect();"
                 " return {gw: g.width, aw: a.width, fw: f.width, gbottom: g.bottom, atop: a.top}; }")
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        for width in (360, 390, PHONE_MAX):
            page.set_viewport_size({"width": width, "height": HEIGHTS[width]})
            page.wait_for_timeout(60)
            m = page.evaluate(_PHONE_JS)
            assert abs(m["gw"] - m["aw"]) <= EDGE_TOLERANCE and abs(m["aw"] - m["fw"]) <= EDGE_TOLERANCE, (width, m)
            assert m["atop"] >= m["gbottom"] - EDGE_TOLERANCE, (width, m)
        page.set_viewport_size({"width": 390, "height": HEIGHTS[390]})
        state["chat_delay"]["blog"] = 0.8
        _fill(page)
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function("() => document.querySelector('#councilSnsGenerate').textContent.indexOf('생성 중') === 0")
        single = page.evaluate("() => ({gen: document.querySelector('#councilSnsGenerate').textContent, all:"
                               " document.querySelector('#councilSnsGenerateAll').textContent,"
                               " allOff: document.querySelector('#councilSnsGenerateAll').disabled})")
        assert single["gen"].startswith("생성 중") and single["all"] == "세 매체 한 번에" and single["allOff"], single
        _batch_done(page)
        page.wait_for_function("() => document.querySelector('#councilSnsGenerate').textContent === '초안 생성'"
                               " && !document.querySelector('#councilSnsGenerateAll').disabled")
        page.locator("#councilSnsGenerateAll").click()
        page.locator("#councilSnsBatchConfirm").wait_for(state="visible")
        page.locator("#councilSnsBatchYes").click()
        page.wait_for_function("() => document.querySelector('#councilSnsGenerateAll').textContent.indexOf('생성 중') === 0")
        batch = page.evaluate("() => ({gen: document.querySelector('#councilSnsGenerate').textContent, genOff:"
                              " document.querySelector('#councilSnsGenerate').disabled,"
                              " all: document.querySelector('#councilSnsGenerateAll').textContent})")
        assert batch["gen"] == "초안 생성" and batch["genOff"] and batch["all"].startswith("생성 중"), batch
        _batch_done(page)
