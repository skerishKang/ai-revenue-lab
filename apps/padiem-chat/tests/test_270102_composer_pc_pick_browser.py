"""#10680 — composer '파일 붙이기' asks where the file comes from when a PC is linked.

Headless browser check on the real static/ with a stubbed API (no service):
  1. no PC / unknown PC  -> the device file chooser opens at once, no menu
  2. linked PC           -> two-line menu, Esc / outside press / keyboard work
  3. six formats brought in from the PC -> chips appear, and the send request
     matches the one a local attach of the same file produces
  4. over 20 MB, missing file, count limit -> the same wording a local pick shows
  5. cancel -> nothing attached
  6. captures at 390 px and 1280 px

Run with the plain system Python:
    python tests/test_270102_composer_pc_pick_browser.py
"""
from __future__ import annotations

import hashlib
import http.server
import json
import re
import threading
from pathlib import Path

try:  # pragma: no cover - a runner without the browser harness skips the file
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

import pytest

pytestmark = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

ROOT = Path(__file__).resolve().parent
STATIC = ROOT.parent / "static"
SHOTS = ROOT / "_shots_270102_composer_pc" if False else Path(__file__).resolve().parent / "composer-pc-shots"

SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True, "history_ready": True,
    "session_state": "signed_in", "member_grade": "free", "project_files_ready": True,
    "user": {"email": "member@example.invalid", "name": "Member"},
}
LINK = {
    "ok": True,
    "links": [{
        "link_id": "link." + "a" * 32, "mesh_node_id": "node//mesh-1",
        "label": "테스트 PC", "device_kind": "pc", "state": "active",
        "online": True, "connection_state": "ready",
        "last_seen_at": "2026-12-21T01:00:00Z", "command_ready": "ready",
        "drivesStatus": "pending",
    }],
    "codes": [],
}
NO_PC = {"ok": True, "links": [], "codes": []}


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def _fulfil(route, body, content_type="application/json", status=200):
    data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
    route.fulfill(status=status, content_type=content_type, body=data)


def _make_fixtures(folder: Path) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    files = {
        "note.docx": b"PK\x03\x04 fake docx bytes for the composer test",
        "sheet.xlsx": b"PK\x03\x04 fake xlsx bytes for the composer test",
        "paper.pdf": b"%PDF-1.4\n% composer test fixture\n%%EOF",
        "form.hwpx": b"PK\x03\x04 fake hwpx bytes for the composer test",
        "plain.txt": "안녕하세요. 대화 입력칸 시험용 글입니다.\n".encode("utf-8"),
    }
    # A real tiny JPEG so the browser reads it as an image.
    jpeg = bytes.fromhex(
        "ffd8ffe000104a46494600010100000100010000ffdb004300"
        "080606070605080707070909080a0c140d0c0b0b0c1912130f141d1a1f1e1d1a1c1c20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432"
        "ffc0000b080001000101011100ffc40014000100000000000000000000000000000009"
        "ffc40014100100000000000000000000000000000000"
        "ffda0008010100003f007fffffd9"
    )
    files["photo.jpg"] = jpeg
    out = {}
    for name, data in files.items():
        path = folder / name
        if not path.exists():
            path.write_bytes(data)
        out[name] = path
    return out


def _wire(page, state, fixtures):
    """Stub every API the first screen reads; PC browse/result/file are fixtures."""
    drive = fixtures["note.docx"].drive  # "E:"
    # Walk from the drive root down to the fixture folder, one folder per level.
    full = str(fixtures["note.docx"].parent).replace("\\", "/")
    parts = [p for p in full.split("/") if p]
    table = {".": [{"name": drive, "kind": "folder"}]}
    path = drive
    for part in parts[1:]:
        table[path] = [{"name": part, "kind": "folder"}]
        path = path + "/" + part
    table[path] = [
        {"name": p.name, "kind": "file", "size_bytes": p.stat().st_size}
        for p in fixtures.values()
    ]
    state["table"] = table
    state["path_parts"] = [drive] + parts[1:]

    def result(route):
        if state.get("op") == "fetch":
            name = state.get("fetch_name", "")
            if name in state.get("missing", []):
                _fulfil(route, {"ok": False, "error": {"code": "pc_file_not_found"}}, status=404)
                return
            if name in state.get("too_large", []):
                _fulfil(route, {"ok": False, "error": {"code": "pc_file_too_large"}}, status=413)
                return
            _fulfil(route, {"ok": True, "state": "ready", "content_kind": "file",
                            "file_id": "file_" + hashlib.sha1(name.encode()).hexdigest()[:12],
                            "size_bytes": 32})
            return
        items = table.get(state.get("browse", "."), [])
        _fulfil(route, {"ok": True, "state": "ready", "items": items,
                        "total": len(items), "has_more": False})

    def browse(route):
        state["op"] = "browse"
        state["browse"] = json.loads(route.request.post_data or "{}").get("path", ".")
        _fulfil(route, {"ok": True, "dispatch_id": "dsp-1", "run_id": "run-1"})

    def fetch(route):
        state["op"] = "fetch"
        state["fetch_name"] = json.loads(route.request.post_data or "{}").get("path", "").split("/")[-1]
        _fulfil(route, {"ok": True, "dispatch_id": "dsp-1", "run_id": "run-1"})

    def pc_file(route):
        name = state.get("fetch_name", "")
        if name in state.get("missing", []):
            _fulfil(route, {"ok": False, "error": {"code": "pc_file_not_found"}}, status=404)
            return
        _fulfil(route, fixtures[name].read_bytes(), "application/octet-stream")

    def chat_send(route):
        state.setdefault("sends", []).append({
            "url": route.request.url,
            "content_type": route.request.headers.get("content-type", ""),
            "body": route.request.post_data_buffer or b"",
        })
        _fulfil(route, {"ok": True, "answer": "확인했습니다.", "conversation_id": "c1"})

    page.route(re.compile(r".*/api/.*$"), lambda route: _fulfil(route, {}))
    page.route(re.compile(r".*/api/auth/status$"), lambda route: _fulfil(route, SIGNED_IN))
    page.route(re.compile(r".*/api/pc/pairings$"), lambda route: _fulfil(route, state["pairings"]))
    page.route(re.compile(r".*/api/files/capabilities$"), lambda route: _fulfil(
        route, {"ok": True, "ready": True, "max_per_message": state.get("max_per_message", 5)}))
    page.route(re.compile(r".*/health$"), lambda route: _fulfil(route, {
        "ok": True, "projects": True, "history": True,
        "binary_document_attachment_ready": True, "file_lane_ready": False}))
    page.route(re.compile(r".*/api/admin/session$"), lambda route: _fulfil(route, {
        "ok": True, "authenticated": True, "role": None, "site_feedback_sites": [], "capabilities": {}}))
    page.route(re.compile(r".*/api/account/model-selection$"), lambda route: _fulfil(route, {
        "ok": True, "selection": {"tier": "free"}, "restorable_tier": "free"}))
    page.route(re.compile(r".*/api/b66/admin/me$"), lambda route: _fulfil(route, {"ok": True, "state": "not_admin"}))
    page.route(re.compile(r".*/api/chat/custom/credential$"), lambda route: _fulfil(route, {
        "ok": True, "providers": [], "credentials": []}))
    page.route(re.compile(r".*/api/pc/browse$"), browse)
    page.route(re.compile(r".*/api/pc/fetch$"), fetch)
    page.route(re.compile(r".*/api/pc/result.*$"), result)
    page.route(re.compile(r".*/api/pc/file.*$"), pc_file)
    def tus(route):
        request = route.request
        path = request.url.split("?", 1)[0]
        if request.method == "OPTIONS":
            route.fulfill(status=204, headers={
                "Tus-Resumable": "1.0.0", "Tus-Version": "1.0.0",
                "Tus-Extension": "creation", "Tus-Max-Size": "104857600"})
            return
        if request.method == "POST":
            route.fulfill(status=201, headers={
                "Location": "/api/chat/attachments/tus/up1", "Upload-Offset": "0",
                "Tus-Resumable": "1.0.0"}, body="")
            return
        if request.method == "PATCH":
            start = int(request.headers.get("upload-offset", "0"))
            body = request.post_data_buffer or b""
            state["tus_size"] = start + len(body)
            route.fulfill(status=204, headers={
                "Upload-Offset": str(start + len(body)), "Tus-Resumable": "1.0.0"}, body="")
            return
        if request.method == "HEAD":
            size = state.get("tus_size", 0)
            route.fulfill(status=200, headers={
                "Upload-Offset": str(size), "Tus-Resumable": "1.0.0"}, body="")
            return
        size = state.get("tus_size", 0)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "ok": True, "file": {"file_id": "file_" + "b" * 32, "size_bytes": size}}))

    def files_ticket(route):
        if route.request.method == "POST":
            _fulfil(route, {"ok": True, "upload_url": "https://files.example.invalid/files",
                            "headers": {"X-Padiem-File-Ticket": "t1"}})
            return
        _fulfil(route, {"ok": True})

    def files_store(route):
        body = route.request.post_data_buffer or b""
        _fulfil(route, {"ok": True, "file_id": "file_" + "c" * 32, "size_bytes": len(body)})

    page.route(re.compile(r".*/api/chat/attachments/tus.*$"), tus)
    page.route(re.compile(r".*/api/files/ticket$"), files_ticket)
    page.route(re.compile(r"https://files\.example\.invalid/files.*$"), files_store)
    page.route(re.compile(r".*/api/chat/stream$"), chat_send)
    page.route(re.compile(r".*/api/chat(/[a-z-]+)?$"), chat_send)
    page.route(re.compile(r".*/api/document-conversions.*$"), lambda route: _fulfil(route, {
        "ok": True, "job": {"id": "job-1", "status": "working", "items": []}}))


def _open_page(browser, base, pairings, fixtures, width=1280, height=900):
    state = {"pairings": pairings, "table": {}}
    page = browser.new_page(viewport={"width": width, "height": height})
    _wire(page, state, fixtures)
    page.goto(base, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_function("() => window.PadiemAuthGate?.authenticated?.() === true", timeout=20000)
    page.wait_for_timeout(1500)
    return page, state


def _walk_to_folder(page, state):
    parts = state.get("path_parts", [])
    page.wait_for_selector(".pc-exchange-name", timeout=15000)
    for part in parts:
        names = [part]
        if re.fullmatch(r"[A-Za-z]:", part):
            names += [part + "\\", part.replace(":", "")]
        clicked = False
        for name in names:
            choices = page.locator(".pc-exchange-choice")
            for index in range(choices.count()):
                if choices.nth(index).is_visible() and choices.nth(index).inner_text().strip() == name:
                    choices.nth(index).click()
                    page.wait_for_timeout(250)
                    clicked = True
                    break
            if clicked:
                break
            labels = page.locator(".pc-exchange-name")
            for index in range(labels.count()):
                if labels.nth(index).is_visible() and labels.nth(index).inner_text().strip() == name:
                    labels.nth(index).click()
                    page.wait_for_timeout(250)
                    clicked = True
                    break
            if clicked:
                break
        if not clicked:
            page.wait_for_timeout(800)
            for name in names:
                labels = page.locator(".pc-exchange-name")
                for index in range(labels.count()):
                    if labels.nth(index).is_visible() and labels.nth(index).inner_text().strip() == name:
                        labels.nth(index).click()
                        page.wait_for_timeout(300)
                        clicked = True
                        break
                if clicked:
                    break
        if not clicked:
            raise RuntimeError("folder step missing: " + part)
        page.wait_for_timeout(400)


def _pick_from_pc(page, state, filename):
    """Press the composer button, the PC menu line, then the file in the dialog."""
    page.locator("#attachmentButton").click()
    page.locator("#composerPcMenu [role='menuitem']", has_text="내 PC에서 가져오기").click()
    page.locator(".pc-exchange-dialog").wait_for(state="visible", timeout=15000)
    _walk_to_folder(page, state)
    names = page.locator(".pc-exchange-name")
    for index in range(names.count()):
        if names.nth(index).is_visible() and names.nth(index).inner_text().strip() == filename:
            names.nth(index).click()
            page.wait_for_timeout(200)
            break
    page.locator(".pc-exchange-pick").first.click()


def _normalize_body(content_type: str, body: bytes) -> str:
    text = body.decode("utf-8", errors="replace")
    match = re.search(r"boundary=([^\s;]+)", content_type or "")
    if match:
        text = text.replace(match.group(1).strip('"'), "BOUNDARY")
    return text


def _attachments_of(content_type: str, body: bytes) -> str:
    text = _normalize_body(content_type, body)
    match = re.search(r'"attachments":\s*(\[.*?\])(,|\})', text, re.S)
    return match.group(0) if match else ""


def _send_and_capture(page, state, text="이 파일을 확인해 줘"):
    before = len(state.get("sends", []))
    page.locator("#messageInput").fill(text)
    page.locator("#sendButton").click()
    for _ in range(120):
        if len(state.get("sends", [])) > before:
            break
        page.wait_for_timeout(250)
    if len(state.get("sends", [])) <= before:
        raise RuntimeError("no send request captured")
    return state["sends"][-1]


def _clear_chips(page):
    for _ in range(10):
        removes = page.locator(".attachment-remove")
        if not removes.count():
            break
        removes.first.click()
        page.wait_for_timeout(150)


def _close_dialog(page):
    dialog = page.locator(".pc-exchange-dialog")
    if dialog.count() and dialog.first.is_visible():
        cancel = dialog.locator(".pc-exchange-cancel")
        if cancel.count():
            cancel.first.click()
        else:
            page.keyboard.press("Escape")
        page.wait_for_timeout(400)
    if page.locator(".pc-exchange-dialog").count():
        page.locator(".pc-exchange-cancel").first.click()
        page.wait_for_timeout(400)


def _chip_texts(page) -> list[str]:
    chips = page.locator(".attachment-chip")
    return [chips.nth(i).inner_text().strip() for i in range(chips.count())]


def main() -> int:
    if sync_playwright is None:
        print("SKIP playwright is not installed")
        return 0
    SHOTS.mkdir(parents=True, exist_ok=True)
    fixtures_dir = ROOT / "_composer-pc-fixtures"
    fixtures = _make_fixtures(fixtures_dir)
    failures: list[str] = []
    notes: list[str] = []
    server = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                # 1) no linked PC -> the device chooser opens, no menu
                page, state = _open_page(browser, base, NO_PC, fixtures)
                page.wait_for_timeout(600)
                chooser = []
                page.on("filechooser", lambda fc: chooser.append(fc))
                page.locator("#attachmentButton").click()
                page.wait_for_timeout(600)
                if page.locator("#composerPcMenu").count():
                    failures.append("NO_PC_MENU_SHOWN")
                if not chooser:
                    failures.append("NO_PC_FILE_CHOOSER_NOT_OPENED")
                notes.append("PC 없음: 메뉴 " + ("없음" if not page.locator("#composerPcMenu").count() else "있음"))
                page.close()

                # 1b) PC state unknown (pairings still checking) -> chooser at once
                page, state = _open_page(browser, base, NO_PC, fixtures)
                chooser = []
                page.on("filechooser", lambda fc: chooser.append(fc))
                page.evaluate("() => { const f = window.PadiemPcConnectFlow; f.current = () => ({ read: 'checking', links: [] }); }")
                page.locator("#attachmentButton").click()
                page.wait_for_timeout(600)
                if page.locator("#composerPcMenu").count():
                    failures.append("UNKNOWN_PC_MENU_SHOWN")
                if not chooser:
                    failures.append("UNKNOWN_PC_FILE_CHOOSER_NOT_OPENED")
                page.close()

                # 2) linked PC -> two-line menu, keyboard, Esc, outside press
                page, state = _open_page(browser, base, LINK, fixtures)
                page.locator("#attachmentButton").click()
                page.locator("#composerPcMenu").wait_for(state="visible", timeout=5000)
                items = page.locator("#composerPcMenu [role='menuitem']")
                labels = [items.nth(i).inner_text().strip() for i in range(items.count())]
                if labels != ["이 기기에서 고르기", "내 PC에서 가져오기"]:
                    failures.append("MENU_LABELS " + json.dumps(labels, ensure_ascii=False))
                page.screenshot(path=str(SHOTS / "1280-menu.png"))
                heights = [items.nth(i).bounding_box()["height"] for i in range(items.count())]
                if min(heights) < 44:
                    failures.append("MENU_ITEM_HEIGHT_1280 " + json.dumps(heights))
                focused = page.evaluate("() => document.activeElement?.textContent?.trim()")
                if focused != "이 기기에서 고르기":
                    failures.append("MENU_FIRST_ITEM_NOT_FOCUSED " + str(focused))
                page.keyboard.press("ArrowDown")
                if page.evaluate("() => document.activeElement?.textContent?.trim()") != "내 PC에서 가져오기":
                    failures.append("MENU_ARROW_DOWN")
                page.keyboard.press("Escape")
                page.wait_for_timeout(200)
                if page.locator("#composerPcMenu").count():
                    failures.append("MENU_ESCAPE_DID_NOT_CLOSE")
                page.locator("#attachmentButton").click()
                page.locator("#composerPcMenu").wait_for(state="visible", timeout=5000)
                page.locator("#advancedMenuButton, body").first.click(position={"x": 5, "y": 5})
                page.wait_for_timeout(200)
                if page.locator("#composerPcMenu").count():
                    failures.append("MENU_OUTSIDE_DID_NOT_CLOSE")
                page.close()

                # 2b) 390 px menu and capture
                page, state = _open_page(browser, base, LINK, fixtures, width=390, height=844)
                page.locator("#attachmentButton").click()
                page.locator("#composerPcMenu").wait_for(state="visible", timeout=5000)
                page.screenshot(path=str(SHOTS / "390-menu.png"))
                mobile_items = page.locator("#composerPcMenu [role='menuitem']")
                mobile_heights = [mobile_items.nth(i).bounding_box()["height"]
                                  for i in range(mobile_items.count())]
                if min(mobile_heights) < 44:
                    failures.append("MENU_ITEM_HEIGHT_390 " + json.dumps(mobile_heights))
                labels_mobile = [page.locator("#composerPcMenu [role='menuitem']").nth(i).inner_text().strip()
                                 for i in range(page.locator("#composerPcMenu [role='menuitem']").count())]
                if labels_mobile != ["이 기기에서 고르기", "내 PC에서 가져오기"]:
                    failures.append("MOBILE_MENU_LABELS " + json.dumps(labels_mobile, ensure_ascii=False))
                page.close()

                # 3) six formats: PC attach chip + same send request as a local attach
                page, state = _open_page(browser, base, LINK, fixtures)
                by_name = {}
                for filename in ["note.docx", "sheet.xlsx", "paper.pdf", "form.hwpx", "plain.txt", "photo.jpg"]:
                    # local reference first
                    page.locator("#attachmentFileInput").set_input_files(str(fixtures[filename]))
                    page.wait_for_timeout(700)
                    local_chips = _chip_texts(page)
                    if not local_chips:
                        failures.append("LOCAL_NO_CHIP " + filename)
                        continue
                    local_send = _send_and_capture(page, state)
                    page.wait_for_timeout(500)
                    _clear_chips(page)
                    page.wait_for_timeout(200)
                    # then from the PC
                    _pick_from_pc(page, state, filename)
                    page.wait_for_timeout(1200)
                    pc_chips = _chip_texts(page)
                    if not pc_chips:
                        failures.append("PC_NO_CHIP " + filename)
                        continue
                    pc_send = _send_and_capture(page, state)
                    page.wait_for_timeout(500)
                    _clear_chips(page)
                    page.wait_for_timeout(200)
                    local_body = _attachments_of(local_send["content_type"], local_send["body"])
                    pc_body = _attachments_of(pc_send["content_type"], pc_send["body"])
                    same = bool(local_body) and local_body == pc_body and local_send["url"] == pc_send["url"]
                    by_name.setdefault(filename, {})["attachments"] = pc_body[:200]
                    by_name[filename] = {
                        "chip": pc_chips[0],
                        "local_chip": local_chips[0],
                        "same_request": same,
                        "url": pc_send["url"],
                    }
                    if not same:
                        failures.append("REQUEST_DIFFERS " + filename)
                        if filename == "plain.txt":
                            notes.append("local body: " + local_body[:600])
                            notes.append("pc body: " + pc_body[:600])
                notes.append("formats: " + json.dumps(by_name, ensure_ascii=False))
                page.close()
                page, state = _open_page(browser, base, LINK, fixtures)

                # 4a) over 20 MB refusal comes from the PC dialog
                state["too_large"] = ["note.docx"]
                page.locator("#attachmentButton").click()
                page.locator("#composerPcMenu [role='menuitem']", has_text="내 PC에서 가져오기").click()
                page.locator(".pc-exchange-dialog").wait_for(state="visible", timeout=15000)
                _walk_to_folder(page, state)
                names = page.locator(".pc-exchange-name")
                for index in range(names.count()):
                    if names.nth(index).is_visible() and names.nth(index).inner_text().strip() == "note.docx":
                        names.nth(index).click()
                        page.wait_for_timeout(200)
                        break
                page.locator(".pc-exchange-pick").first.click()
                page.wait_for_timeout(1200)
                dialog_text = page.locator(".pc-exchange-dialog").inner_text() if page.locator(".pc-exchange-dialog").count() else page.locator("body").inner_text()
                if "20MB" not in dialog_text:
                    failures.append("TOO_LARGE_SENTENCE_MISSING")
                if _chip_texts(page):
                    failures.append("TOO_LARGE_ATTACHED_CHIP")
                _close_dialog(page)
                state["too_large"] = []

                # 4b) a file that disappeared -> the #10679 sentence on the composer
                state["missing"] = ["plain.txt"]
                page.locator("#attachmentButton").click()
                page.locator("#composerPcMenu [role='menuitem']", has_text="내 PC에서 가져오기").click()
                page.locator(".pc-exchange-dialog").wait_for(state="visible", timeout=15000)
                _walk_to_folder(page, state)
                names = page.locator(".pc-exchange-name")
                for index in range(names.count()):
                    if names.nth(index).is_visible() and names.nth(index).inner_text().strip() == "plain.txt":
                        names.nth(index).click()
                        page.wait_for_timeout(200)
                        break
                page.locator(".pc-exchange-pick").first.click()
                page.wait_for_timeout(1500)
                shown = page.locator("body").inner_text()
                if "파일을 찾지 못했어요" not in shown:
                    failures.append("MISSING_FILE_SENTENCE_MISSING")
                if _chip_texts(page):
                    failures.append("MISSING_FILE_ATTACHED_CHIP")
                _close_dialog(page)
                state["missing"] = []

                # 4c) count limit already reached
                page.close()
                page, state = _open_page(browser, base, LINK, fixtures)
                state["max_per_message"] = 1
                page.close()
                page, state = _open_page(browser, base, LINK, fixtures)
                state["max_per_message"] = 1
                page.locator("#attachmentFileInput").set_input_files(str(fixtures["plain.txt"]))
                page.wait_for_timeout(700)
                _pick_from_pc(page, state, "note.docx")
                page.wait_for_timeout(1200)
                chips = page.locator(".attachment-chip")
                logs = [chips.nth(i).inner_text().strip() for i in range(chips.count())]
                if not any("최대 1개" in entry for entry in logs):
                    failures.append("COUNT_LIMIT_SENTENCE_MISSING " + json.dumps(logs, ensure_ascii=False))
                page.close()

                # 5) cancel the PC dialog -> nothing attached
                page, state = _open_page(browser, base, LINK, fixtures)
                page.locator("#attachmentButton").click()
                page.locator("#composerPcMenu [role='menuitem']", has_text="내 PC에서 가져오기").click()
                page.locator(".pc-exchange-dialog").wait_for(state="visible", timeout=15000)
                page.keyboard.press("Escape")
                page.wait_for_timeout(600)
                if _chip_texts(page):
                    failures.append("CANCEL_ATTACHED_CHIP")
                if page.locator("#composerPcMenu").count():
                    failures.append("CANCEL_MENU_STILL_OPEN")
                page.close()
            finally:
                browser.close()
    finally:
        server.shutdown()

    report = {"failures": failures, "notes": notes}
    (ROOT / "composer-pc-results.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failures:
        print("FAIL")
        return 1
    print("PASS composer PC pick: menu, six formats, refusals, cancel")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
