# -*- coding: utf-8 -*-
"""#10578: SNS photo composition (roster) save and read, text labels, meeting list.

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
HEIGHTS = {360: 780, 390: 844, 820: 1180, 1280: 900}
STYLES = ("light", "classic", "modern", "dark", "minimal")
ROSTER = "SNS 사진 구성.json"

S: dict = {}


def _reset(files=None, **extra):
    S.clear()
    S.update({
        "files": {}, "trash": {}, "calls": [], "permanent": [], "seq": 0,
        "permanent_names": {}, "fail_list": False, "fail_roster_get": 0,
        "delay_original": {}, "fail_upload_names": set(),
        "fail_roster_post": 0, "delay": {}, "fail_original": {}, "puts": [],
        "answer": {"sns": "인스타그램 새 글\n\n본문입니다.", "meeting": "1. 회의 요약\n본문",
                   "book": "활동집 제목\n\n본문", "fact": "활동집 제목\n\n본문\n\n고친 곳: 0"},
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


class _Handler(BaseHTTPRequestHandler):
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
        ans = S["answer"]
        if "[초안]" in prompt:
            text = ans.get("fact", "")
        elif "사용자가 선택한 활동 기록" in prompt:
            text = ans.get("book", "")
        elif "회의 내용을 정리" in prompt:
            text = ans.get("meeting", "")
        elif "다음 행사 정보를 바탕으로" in prompt:
            text = ans.get("sns", "")
        else:
            text = "축사 본문입니다."
        body_text = ("data: " + json.dumps({"delta": text}, ensure_ascii=False)
                     + '\n\nevent: done\ndata: {"done":true}\n\n')
        self._send(200, raw=body_text.encode("utf-8"), content_type="text/event-stream")

    def _files_collection(self, method, raw):
        S["calls"].append([method, FILES])
        if method == "GET":
            # A failed read is not an empty project: the client must tell them apart.
            if S["fail_list"]:
                return self._send(503, {"error": {"code": "store_unavailable"}})
            return self._send(200, {"files": [_meta(f) for f in S["files"].values()]})
        if method != "POST":
            return self._send(405)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        if ctype == "application/octet-stream":
            name = unquote(self.headers.get("X-Padiem-Filename") or "photo")
            if name in S["fail_upload_names"]:
                return self._send(503, {"error": {"code": "store_unavailable"}})
            media = self.headers.get("X-Padiem-Media-Type") or "application/octet-stream"
            f = _add(name, media_type=media, bytes_=raw)
            return self._send(200, {"file": _meta(f)})
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}
        name = body.get("name", "")
        doc_kind = body.get("doc_kind", "") or ""
        if name == ROSTER and S["fail_roster_post"] > 0:
            S["fail_roster_post"] -= 1
            return self._send(503, {"error": {"code": "store_unavailable"}})
        if doc_kind:
            same = next((f for f in S["files"].values()
                         if f["name"] == name and f["doc_kind"] == doc_kind), None)
            if same:
                return self._send(409, {"error": {"code": "name_taken", "existing": {"id": same["id"], "name": same["name"]}}})
        f = _add(name, media_type=body.get("media_type", "text/plain"), doc_kind=doc_kind,
                 content=body.get("text", ""))
        return self._send(200, {"file": _meta(f)})

    def _file_item(self, method, rest, raw):
        parts = rest.split("/")
        fid = parts[0]
        tail = "/".join(parts[1:])
        S["calls"].append([method, FILES + "/" + fid + ("/" + tail if tail else "")])
        f = S["files"].get(fid)
        if method == "GET" and tail == "original":
            wait = S["delay_original"].get(fid, 0)
            if wait:
                time.sleep(wait)
            if S["fail_original"].get(fid, 0) > 0:
                S["fail_original"][fid] -= 1
                return self._send(404, {})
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
            wait = S["delay"].get(fid, 0)
            if wait:
                time.sleep(wait)
            if f["name"] == ROSTER and S["fail_roster_get"] > 0:
                S["fail_roster_get"] -= 1
                return self._send(503, {"error": {"code": "store_unavailable"}})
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
    data = page.evaluate("Array.from(atob(document.createElement('canvas').toDataURL('image/png').split(',')[1]), c => c.charCodeAt(0))")
    page.locator("#councilSnsPhotoInput").set_input_files(
        [{"name": n, "mimeType": "image/png", "buffer": bytes(data)} for n in names]
    )


def _photo(page, names=("new.png",)):
    _pick_photos(page, names)
    # Wait for these photos to show; a slow roster load may add its own beside them.
    page.wait_for_function(
        "names => { const shown = Array.from(document.querySelectorAll('.council-photo-name'))"
        ".map(n => n.textContent); return names.every(n => shown.includes(n)); }",
        arg=list(names))


def _sns_generate_and_save(page, text="새 글 본문", platform="instagram"):
    page.locator(f'.council-sns-tab[data-platform="{platform}"]').click()
    page.locator("#councilSnsForm [name=event]").fill("주민 정원 사업 설명회")
    page.locator("#councilSnsForm [name=content]").fill("정원 사업 신청 방법 안내")
    page.locator("#councilSnsGenerate").click()
    page.wait_for_function("() => { const o = document.querySelector('#councilSnsOutput'); return o && o.value.trim().length > 0 && !document.querySelector('#councilSnsGenerate').disabled; }")
    page.locator("#councilSnsSave").click()
    page.wait_for_function("() => document.querySelector('#councilSnsSave').textContent === '저장됨'")
    page.wait_for_timeout(400)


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


def _img(fid, name, **dates):
    return {"id": fid, "name": name, "media_type": "image/png", "doc_kind": "",
            "content": "", "bytes": b"\x89PNG\r\n\x1a\n" + fid.encode(), **dates}


def _roster(fid, version, photos, posts=None, draft=None, **dates):
    body = {"version": version, "photos": photos}
    if posts is not None:
        body["posts"] = posts
    if draft is not None:
        body["draft"] = draft
    return {"id": fid, "name": ROSTER, "media_type": "application/json", "doc_kind": "",
            "content": json.dumps(body, ensure_ascii=False), **dates}


def _post(fid, name, kind="sns", text="저장된 글", **dates):
    return {"id": fid, "name": name, "media_type": "text/plain", "doc_kind": kind,
            "content": text, **dates}


def test_photo_changed_and_saved_returns_on_reentry(browser):
    p_old = _img("img1", "old.png")
    old_roster = _roster("r1", 2, [{"fileId": "img1", "name": "old.png", "position": "auto"}])
    with _open(browser, 390, files=[p_old, old_roster]) as (page, state):
        _tool(page, "sns")
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        assert page.locator(".council-photo-name").all_inner_texts() == ["old.png"]
        page.locator(".council-photo-remove").first.click()
        page.locator(".council-photo-confirm-yes").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '0장'")
        page.wait_for_timeout(400)
        _photo(page, ["new.png"])
        page.wait_for_timeout(400)
        state["answer"]["sns"] = "새 사진 글 본문입니다."
        _sns_generate_and_save(page)
        # no PUT on the json roster (the server refuses it with 422)
        assert all(code == 200 for _, code in state["puts"]), state["puts"]
        assert len(_roster_files()) == 1, _roster_files()
        # only rosters are permanently removed — never a photo or a saved post
        assert state["permanent"] and all(n == ROSTER for n in state["permanent_names"].values()), (
            state["permanent"], state["permanent_names"])
        assert "img1" not in state["permanent"]
        # re-enter the tool in a fresh page: photo, text and platform return
        page.reload()
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        page.wait_for_timeout(600)
        if not page.locator("html.council-in-workspace").count():
            _tool(page, "sns")
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        assert page.locator(".council-photo-name").all_inner_texts() == ["new.png"]
        assert page.locator("#councilSnsOutput").input_value() == "새 사진 글 본문입니다."
        assert page.locator("#councilSnsResultTitle").inner_text() == "인스타그램 게시글"
        assert page.locator(".council-sns-tab[data-platform=instagram]").get_attribute("aria-pressed") == "true"


def test_two_saved_posts_open_with_their_own_photos_and_old_post_clears(browser):
    files = [
        _img("imgA", "가.png"), _img("imgB", "나.png"),
        _post("postA", "SNS_인스타그램_행사가_2026-12-27.txt", text="가 글"),
        _post("postB", "SNS_페이스북_행사나_2026-12-27.txt", text="나 글"),
        _post("postOld", "SNS_인스타그램_옛글_2026-12-20.txt", text="옛 글"),
        _roster("r1", 3, [], posts={
            "postA": [{"fileId": "imgA", "name": "가.png", "position": "auto"}],
            "postB": [{"fileId": "imgB", "name": "나.png", "position": "auto"}],
        }),
    ]
    with _open(browser, 390, files=files) as (page, state):
        _tool(page, "sns")
        page.locator("#councilSnsSaved .council-saved-open").first.wait_for()
        page.locator("#councilSnsSaved .council-saved-open", has_text="행사가").click()
        page.wait_for_function("document.querySelector('#councilSnsOutput').value === '가 글'")
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        assert page.locator(".council-photo-name").all_inner_texts() == ["가.png"]
        page.locator("#councilSnsSaved .council-saved-open", has_text="행사나").click()
        page.wait_for_function("document.querySelector('#councilSnsOutput').value === '나 글'")
        page.wait_for_function("document.querySelectorAll('.council-photo-name')[0]?.textContent === '나.png'")
        assert page.locator(".council-photo-name").all_inner_texts() == ["나.png"]
        page.locator("#councilSnsSaved .council-saved-open", has_text="옛글").click()
        page.wait_for_function("document.querySelector('#councilSnsOutput').value === '옛 글'")
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '0장'")
        # opening posts never deletes photos
        assert all(n == ROSTER for n in state["permanent_names"].values()), state["permanent_names"]


def test_newest_roster_wins_and_old_version_still_opens_and_one_roster_stays(browser):
    files = [
        _img("imgOld", "예전.png"), _img("imgNew", "최신.png"),
        _roster("rOld", 2, [{"fileId": "imgOld", "name": "예전.png", "position": "auto"}],
                created_at="2026-12-26T01:00:00Z", updated_at="2026-12-26T01:00:00Z"),
        _roster("rNew", 2, [{"fileId": "imgNew", "name": "최신.png", "position": "auto"}],
                created_at="2026-12-27T01:00:00Z", updated_at="2026-12-27T01:00:00Z"),
    ]
    with _open(browser, 390, files=files) as (page, state):
        _tool(page, "sns")
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        assert page.locator(".council-photo-name").all_inner_texts() == ["최신.png"]
        # a change replaces both old rosters: only one roster remains
        page.locator(".council-photo-remove").first.click()
        page.locator(".council-photo-confirm-yes").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '0장'")
        page.wait_for_timeout(600)
        assert len(_roster_files()) == 1
        assert sorted(state["permanent"]) == ["rNew", "rOld"], state["permanent"]


def test_roster_post_failure_shows_notice_and_retry_recovers(browser):
    files = [
        _img("img1", "현장.png"),
        _roster("r1", 2, [{"fileId": "img1", "name": "현장.png", "position": "auto"}]),
    ]
    with _open(browser, 390, files=files) as (page, state):
        state["fail_roster_post"] = 1
        _tool(page, "sns")
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        page.locator(".council-photo-remove").first.click()
        page.locator(".council-photo-confirm-yes").click()
        line = page.locator("#councilSnsPhotoFailure")
        line.wait_for(state="visible")
        assert line.inner_text().startswith("사진 구성을 저장하지 못했습니다. 다시 시도해 주세요.")
        retry = line.locator(".council-notice-retry")
        assert retry.inner_text() == "다시 시도"
        retry.click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoFailure').hidden === true")
        page.wait_for_timeout(400)
        assert len(_roster_files()) == 1
        assert _roster_json()["photos"] == []
        # photos and posts are never permanently deleted
        assert all(n == ROSTER for n in state["permanent_names"].values()), state["permanent_names"]


def test_early_write_waits_for_roster_load_and_unreadable_photo_stays(browser):
    files = [
        _img("img1", "하나.png"), _img("img2", "둘.png"),
        _roster("r1", 2, [
            {"fileId": "img1", "name": "하나.png", "position": "auto"},
            {"fileId": "img2", "name": "둘.png", "position": "auto"},
        ]),
    ]
    with _open(browser, 390, files=files) as (page, state):
        state["delay"]["r1"] = 1.2
        state["fail_original"]["img2"] = 1
        _tool(page, "sns")
        _photo(page, ["셋.png"])
        page.wait_for_timeout(2500)
        roster = _roster_json()
        ids = [p["fileId"] for p in roster["photos"]]
        assert "img1" in ids and "img2" in ids and len(ids) == 3, ids


def test_new_post_start_clears_and_reentry_stays_empty(browser):
    with _open(browser, 390) as (page, state):
        _tool(page, "sns")
        _photo(page, ["사진.png"])
        state["answer"]["sns"] = "결과 본문입니다."
        page.locator("#councilSnsForm [name=event]").fill("겨울 행사")
        page.locator("#councilSnsForm [name=content]").fill("행사 내용")
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function("document.querySelector('#councilSnsOutput').value === '결과 본문입니다.'")
        page.locator("#councilSnsNewPost").click()
        confirm = page.locator("#councilSnsNewPostConfirm")
        confirm.wait_for(state="visible")
        assert "저장하지 않은 글이 있습니다. 새로 시작할까요?" in confirm.inner_text()
        confirm.get_by_role("button", name="취소").click()
        assert confirm.is_hidden()
        assert page.locator("#councilSnsOutput").input_value() == "결과 본문입니다."
        page.locator("#councilSnsNewPost").click()
        confirm.get_by_role("button", name="새로 시작").click()
        page.wait_for_timeout(500)
        assert page.locator("#councilSnsForm [name=event]").input_value() == ""
        assert page.locator("#councilSnsForm [name=content]").input_value() == ""
        assert page.locator("#councilSnsOutput").input_value() == ""
        assert page.locator("#councilSnsResult").is_hidden()
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "0장"
        assert page.evaluate("document.activeElement.name") == "event"
        # the uploaded photo is kept in the project (never permanently deleted)
        assert any(f["name"] == "사진.png" for f in state["files"].values())
        page.wait_for_timeout(500)
        page.reload()
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        page.wait_for_timeout(600)
        if not page.locator("html.council-in-workspace").count():
            _tool(page, "sns")
        page.wait_for_timeout(600)
        assert page.locator("#councilSnsResult").is_hidden()
        assert page.locator("#councilSnsForm [name=event]").input_value() == ""
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "0장"




def test_label_only_lines_are_removed_for_screen_copy_save_and_download(browser):
    with _open(browser, 390) as (page, state):
        state["answer"]["sns"] = "제목\n\n봄 행사 안내\n\n본문: 이 문장은 그대로예요.\n\n해시태그\n#봄 #행사\n\n제목:"
        page = page
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        _tool(page, "sns")
        page.locator("#councilSnsForm [name=event]").fill("봄 행사")
        page.locator("#councilSnsForm [name=content]").fill("내용")
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function("!document.querySelector('#councilSnsGenerate').disabled && document.querySelector('#councilSnsOutput').value.trim().length > 0")
        text = page.locator("#councilSnsOutput").input_value()
        assert text == "봄 행사 안내\n\n본문: 이 문장은 그대로예요.\n\n#봄 #행사", repr(text)
        page.locator("#councilSnsCopy").click()
        page.wait_for_timeout(200)
        # the OS clipboard line breaks differ on Windows; the text itself is the same
        assert page.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n") == text
        page.locator("#councilSnsSave").click()
        page.wait_for_function("document.querySelector('#councilSnsSave').textContent === '저장됨'")
        saved = next(f for f in state["files"].values() if f["doc_kind"] == "sns")
        assert saved["content"] == text
        with page.expect_download() as dl:
            page.locator("#councilSnsDownload").click()
        downloaded = Path(dl.value.path()).read_text(encoding="utf-8")
        assert downloaded.strip() == text


def _meeting(fid, name, day, text="본문"):
    return {"id": fid, "name": name, "media_type": "text/plain", "doc_kind": "meeting",
            "content": "회의 일시: %sT10:00\n\n%s" % (day, text), "created_at": day + "T01:00:00Z",
            "updated_at": day + "T01:00:00Z"}


def test_meeting_save_shows_the_new_record_within_a_second_while_other_read_is_slow(browser):
    files = [_meeting("m1", "첫 회의.txt", "2026-12-01"), _meeting("m2", "둘째 회의.txt", "2026-12-02")]
    with _open(browser, 390, files=files) as (page, state):
        state["delay"]["m1"] = 3.0
        _tool(page, "meeting")
        page.locator("#councilMeetingForm [name=title]").fill("방금 저장한 회의")
        page.locator("#councilMeetingForm [name=when]").fill("2026-12-27T10:00")
        page.locator("#councilMeetingForm [name=content]").fill("회의 메모 내용")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function("!document.querySelector('#councilMeetingGenerate').disabled && document.querySelector('#councilMeetingOutput').value.trim().length > 0")
        t0 = time.time()
        page.locator("#councilMeetingSave").click()
        page.wait_for_function("() => Array.from(document.querySelectorAll('#councilMeetingArchive .council-archive-name')).some(n => n.textContent.trim() === '방금 저장한 회의')")
        assert time.time() - t0 < 1.0, time.time() - t0
        names = page.locator("#councilMeetingArchive .council-archive-name").all_inner_texts()
        assert any("방금 저장한 회의" in n for n in names), names
        # its date comes from the form input
        meta = page.locator("#councilMeetingArchive .council-archive-count").all_inner_texts()
        assert "(2026-12-27)" in meta, meta


def test_meeting_save_keeps_book_draft_checks_order_and_period_and_skips_rereads(browser):
    files = [_meeting("m1", "첫 회의.txt", "2026-12-01"), _meeting("m2", "둘째 회의.txt", "2026-12-02")]
    with _open(browser, 390, files=files) as (page, state):
        _tool(page, "meeting")
        page.wait_for_function("document.querySelectorAll('.council-book-check').length === 2")
        # #10580: records, the period fold and the draft live in the 활동집 tab.
        page.locator("#councilMeetingTabBook").click()
        page.locator("#councilBookPeriodMore summary").click()
        state["answer"]["book"] = "활동집 첫 줄\n\n본문"
        state["answer"]["fact"] = "활동집 첫 줄\n\n본문\n\n고친 곳: 0"
        page.locator(".council-book-check").nth(1).check()
        page.locator(".council-book-check").nth(0).check()
        page.locator("#councilBookStart").fill("2026-12-01")
        page.locator("#councilBookEnd").fill("2026-12-31")
        page.locator("#councilBookGenerate").click()
        page.wait_for_function("document.querySelector('#councilBookFactResult').textContent.length > 0")
        before_book = page.locator("#councilBookOutput").input_value()
        before_fact = page.locator("#councilBookFactResult").inner_text()
        calls_before = [c for c in state["calls"] if c[0] == "GET" and c[1].endswith("/" + "m2")]
        page.locator("#councilMeetingTabNotes").click()
        page.locator("#councilMeetingForm [name=title]").fill("새 회의")
        page.locator("#councilMeetingForm [name=when]").fill("2026-12-27T09:00")
        page.locator("#councilMeetingForm [name=content]").fill("내용")
        page.locator("#councilMeetingGenerate").click()
        page.wait_for_function("!document.querySelector('#councilMeetingGenerate').disabled && document.querySelector('#councilMeetingOutput').value.trim().length > 0")
        page.locator("#councilMeetingSave").click()
        page.wait_for_function("() => Array.from(document.querySelectorAll('#councilMeetingArchive .council-archive-name')).some(n => n.textContent.trim() === '새 회의')")
        page.locator("#councilMeetingTabBook").click()
        page.wait_for_timeout(300)
        assert page.locator("#councilBookOutput").input_value() == before_book
        assert page.locator("#councilBookFactResult").inner_text() == before_fact
        assert page.locator(".council-book-check:checked").count() == 2
        assert page.locator("#councilBookStart").input_value() == "2026-12-01"
        assert page.locator("#councilBookEnd").input_value() == "2026-12-31"
        calls_after = [c for c in state["calls"] if c[0] == "GET" and c[1].endswith("/" + "m2")]
        assert len(calls_after) == len(calls_before), (calls_before, calls_after)


def test_new_post_button_layout_overflow_and_contrast(browser):
    for width in (360, 390, 820, 1280):
        for style in STYLES:
            with _open(browser, width, style=style) as (page, state):
                _tool(page, "sns")
                page.locator("#councilSnsForm [name=event]").fill("행사")
                page.locator("#councilSnsForm [name=content]").fill("내용")
                page.locator("#councilSnsGenerate").click()
                page.wait_for_function("!document.querySelector('#councilSnsGenerate').disabled && document.querySelector('#councilSnsOutput').value.trim().length > 0")
                page.wait_for_timeout(120)
                m = page.evaluate("""() => {
                    const b = document.getElementById('councilSnsNewPost');
                    const r = b.getBoundingClientRect();
                    const cs = getComputedStyle(b);
                    const box = document.getElementById('councilSnsResult');
                    return {overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                            h: r.height, w: r.width, visible: b.checkVisibility(),
                            color: cs.color, bg: cs.backgroundColor,
                            under: getComputedStyle(box).backgroundColor};
                }""")
                assert m["overflow"] <= 0, (width, style, m)
                assert m["visible"] and m["h"] >= 44, (width, style, m)
                assert contrast(m["color"], m["bg"], m["under"]) >= 4.5, (width, style, m)
                page.locator("#councilSnsNewPost").click()
                c = page.evaluate("""() => {
                    const box = document.getElementById('councilSnsNewPostConfirm');
                    const under = getComputedStyle(document.getElementById('councilSnsResult')).backgroundColor;
                    const out = {visible: box.checkVisibility(), text: box.innerText};
                    out.buttons = Array.from(box.querySelectorAll('button')).map(b => {
                        const cs = getComputedStyle(b); const r = b.getBoundingClientRect();
                        return {h: r.height, color: cs.color, bg: cs.backgroundColor, under};
                    });
                    return out;
                }""")
                assert c["visible"], (width, style, c)
                assert "저장하지 않은 글이 있습니다. 새로 시작할까요?" in c["text"]
                for b in c["buttons"]:
                    assert b["h"] >= 44, (width, style, b)
                    assert contrast(b["color"], b["bg"], b["under"]) >= 4.5, (width, style, b)


def test_failed_file_list_keeps_previous_roster_and_shows_notice(browser):
    files = [_img("img1", "현장.png"),
             _roster("r1", 2, [{"fileId": "img1", "name": "현장.png", "position": "auto"}])]
    with _open(browser, 390, files=files, fail_list=True) as (page, state):
        _tool(page, "sns")
        page.wait_for_timeout(500)
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "0장"
        _photo(page, ["새.png"])
        line = page.locator("#councilSnsPhotoFailure")
        line.wait_for(state="visible")
        assert line.inner_text().startswith("사진 구성을 저장하지 못했습니다. 다시 시도해 주세요.")
        page.wait_for_timeout(300)
        # a read that failed never rewrites or removes the stored composition
        assert len(_roster_files()) == 1
        assert [p["fileId"] for p in _roster_json()["photos"]] == ["img1"]
        assert state["permanent"] == []
        # once the list answers again, the retry keeps the old photo and adds the new one
        state["fail_list"] = False
        line.locator(".council-notice-retry").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoFailure').hidden === true")
        page.wait_for_timeout(500)
        assert len(_roster_files()) == 1
        ids = sorted(p["fileId"] for p in _roster_json()["photos"])
        assert "img1" in ids and len(ids) == 2, ids


def test_roster_read_failure_keeps_previous_composition_when_a_photo_is_added(browser):
    files = [_img("img1", "하나.png"),
             _roster("r1", 2, [{"fileId": "img1", "name": "하나.png", "position": "auto"}])]
    with _open(browser, 390, files=files, fail_roster_get=1) as (page, state):
        _tool(page, "sns")
        page.wait_for_timeout(400)
        _photo(page, ["둘.png"])
        page.wait_for_timeout(700)
        assert len(_roster_files()) == 1
        ids = sorted(p["fileId"] for p in _roster_json()["photos"])
        assert "img1" in ids and len(ids) == 2, ids


def test_reopened_post_photo_with_unreadable_original_stays_after_save(browser):
    files = [
        _img("imgA", "가.png"),
        _post("postA", "SNS_인스타그램_행사가_2026-12-27.txt", text="가 글"),
        _roster("r1", 3, [], posts={
            "postA": [{"fileId": "imgA", "name": "가.png", "position": "auto"}],
        }),
    ]
    with _open(browser, 390, files=files) as (page, state):
        state["fail_original"]["imgA"] = 3
        _tool(page, "sns")
        page.locator("#councilSnsSaved .council-saved-open").first.wait_for()
        page.locator("#councilSnsSaved .council-saved-open", has_text="행사가").click()
        page.wait_for_function("document.querySelector('#councilSnsOutput').value === '가 글'")
        page.wait_for_timeout(400)
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "0장"
        page.locator("#councilSnsSave").click()
        page.locator(".council-save-overwrite").wait_for(state="visible")
        page.locator(".council-save-overwrite").click()
        page.wait_for_function("document.querySelector('#councilSnsSave').textContent === '저장됨'")
        page.wait_for_timeout(500)
        roster = _roster_json()
        assert roster["posts"]["postA"] == [
            {"fileId": "imgA", "name": "가.png", "position": "auto"}], roster


def test_deleted_photo_leaves_the_composition(browser):
    files = [_img("img1", "남은.png"),
             _roster("r1", 2, [
                 {"fileId": "img1", "name": "남은.png", "position": "auto"},
                 {"fileId": "gone2", "name": "지운.png", "position": "auto"},
             ])]
    with _open(browser, 390, files=files) as (page, state):
        _tool(page, "sns")
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        assert page.locator(".council-photo-name").all_inner_texts() == ["남은.png"]
        _photo(page, ["새.png"])
        page.wait_for_timeout(500)
        ids = [p["fileId"] for p in _roster_json()["photos"]]
        assert "gone2" not in ids and "img1" in ids and len(ids) == 2, ids


def test_new_post_during_photo_load_keeps_the_late_photos_out(browser):
    files = [_img("img1", "하나.png"),
             _roster("r1", 3, [{"fileId": "img1", "name": "하나.png", "position": "auto"}],
                     draft={"text": "저장된 글", "platform": "instagram"})]
    with _open(browser, 390, files=files) as (page, state):
        state["delay_original"]["img1"] = 1.5
        _tool(page, "sns")
        page.wait_for_function("document.querySelector('#councilSnsOutput').value === '저장된 글'")
        page.locator("#councilSnsNewPost").click()
        page.locator("#councilSnsNewPostConfirm").get_by_role("button", name="새로 시작").click()
        page.wait_for_timeout(2200)
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "0장"
        assert page.locator("#councilSnsOutput").input_value() == ""
        assert page.locator("#councilSnsResult").is_hidden()


def test_shared_photo_removal_keeps_the_file_for_the_other_post(browser):
    files = [
        _img("imgS", "같은.png"),
        _post("postA", "SNS_인스타그램_행사가_2026-12-27.txt", text="가 글"),
        _post("postB", "SNS_페이스북_행사나_2026-12-27.txt", text="나 글"),
        _roster("r1", 3, [], posts={
            "postA": [{"fileId": "imgS", "name": "같은.png", "position": "auto"}],
            "postB": [{"fileId": "imgS", "name": "같은.png", "position": "auto"}],
        }),
    ]
    with _open(browser, 390, files=files) as (page, state):
        _tool(page, "sns")
        page.locator("#councilSnsSaved .council-saved-open").first.wait_for()
        page.locator("#councilSnsSaved .council-saved-open", has_text="행사가").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        page.locator(".council-photo-remove").first.click()
        page.locator(".council-photo-confirm-yes").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '0장'")
        note = page.locator(".council-photo-trash-notice")
        note.wait_for(state="visible")
        assert note.inner_text().strip() == "이 글에서 사진을 뺐습니다. 저장한 글에는 그대로 있습니다."
        assert note.locator(".council-photo-trash-undo").count() == 0
        page.wait_for_timeout(500)
        # the file stays in the project and the other post keeps it
        assert "imgS" in state["files"] and "imgS" not in state["trash"]
        roster = _roster_json()
        assert roster["posts"]["postB"] == [
            {"fileId": "imgS", "name": "같은.png", "position": "auto"}], roster
        assert roster["posts"]["postA"] == [{"fileId": "imgS", "name": "같은.png", "position": "auto"}], roster
        page.locator("#councilSnsSaved .council-saved-open", has_text="행사나").click()
        page.wait_for_function("document.querySelector('#councilSnsPhotoCount').textContent.trim() === '1장'")
        assert page.locator(".council-photo-name").all_inner_texts() == ["같은.png"]


def test_partial_upload_keeps_the_uploaded_photo_and_the_failure_notice(browser):
    with _open(browser, 390) as (page, state):
        state["fail_upload_names"] = {"실패.png"}
        _tool(page, "sns")
        _pick_photos(page, ["성공.png", "실패.png"])
        page.wait_for_function(
            "Array.from(document.querySelectorAll('.council-photo-name')).some(n => n.textContent === '성공.png')")
        line = page.locator("#councilSnsPhotoFailure")
        line.wait_for(state="visible")
        page.wait_for_timeout(700)
        # the roster save that worked never clears the upload failure notice
        assert line.inner_text().startswith("사진 저장 실패: 실패.png")
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "1장"
        assert [p["name"] for p in _roster_json()["photos"]] == ["성공.png"]
