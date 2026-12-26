from __future__ import annotations

import asyncio
import base64
from io import BytesIO
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zipfile import ZIP_DEFLATED, ZipFile

from playwright.async_api import Page, async_playwright


BASE_URL = os.environ.get("B62_DOCUMENT_QA_BASE_URL", "http://127.0.0.1:8767")
OUT_DIR = Path(os.environ.get("B62_DOCUMENT_QA_OUT_DIR", ".tmp/b62-document-browser-qa"))
OUT_DIR.mkdir(parents=True, exist_ok=True)

DOC_NAME = "browser-notes.md"
DOC_MIME = "text/markdown"
DOC_MARKER = "B62_DOCUMENT_PRIVATE_MARKER_1021"
DOC_TEXT = f"# 브라우저 QA 메모\n{DOC_MARKER}\n핵심 일정은 금요일입니다."
QUESTION = "첨부한 메모의 핵심만 짧게 정리해줘"

BINARY_NAME = "browser-notes.docx"
BINARY_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BINARY_MARKER = "B62_BINARY_DOCX_PRIVATE_MARKER_1077"
BINARY_QUESTION = "첨부한 DOCX를 참고해서 한 문장으로 답해줘"
BINARY_PICKER_CASES = (
    ("picker.pdf", "application/pdf", "PDF"),
    ("picker.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "DOCX"),
    ("picker.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", "PPTX"),
    ("picker.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "XLSX"),
)


def _docx_bytes(text: str) -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>' + text + '</w:t></w:r></w:p></w:body></w:document>'
    ).encode()
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    return output.getvalue()


async def _assert_no_horizontal_overflow(page: Page, name: str) -> None:
    scroll_width = await page.evaluate("document.documentElement.scrollWidth")
    inner_width = await page.evaluate("window.innerWidth")
    if scroll_width > inner_width + 1:
        raise AssertionError(
            f"horizontal overflow at {name}: scrollWidth={scroll_width}, innerWidth={inner_width}"
        )


async def _wait_for_answer(page: Page):
    assistant = page.locator("#messageList .assistant-message").last
    await assistant.wait_for(state="visible", timeout=10_000)
    await page.wait_for_function(
        "() => { const items = document.querySelectorAll('#messageList .assistant-message'); if (!items.length) return false; const last = items[items.length - 1]; return !last.querySelector('.typing') && Boolean(last.querySelector('.assistant-content p')); }",
        timeout=10_000,
    )
    return assistant


async def _assert_mock_answer(assistant) -> str:
    answer_text = (await assistant.locator(".assistant-content").inner_text()).strip()
    runtime_label = (await assistant.locator("[data-runtime-label]").inner_text()).strip()
    if not answer_text:
        raise AssertionError("mock document answer must be visible")
    if "모의 답" not in runtime_label or "실제 모델 호출 없음" not in runtime_label:
        raise AssertionError(f"mock truth label missing: {runtime_label!r}")
    return answer_text


async def _verify_binary_picker_states(page: Page, file_input, tray) -> list[str]:
    verified: list[str] = []
    for filename, media_type, expected_kind in BINARY_PICKER_CASES:
        marker = f"picker-only:{expected_kind}".encode("ascii")
        await file_input.set_input_files(
            {"name": filename, "mimeType": media_type, "buffer": marker}
        )
        await tray.wait_for(state="visible", timeout=5_000)
        # #261102: picker state lives on the per-file chip now. The shared input
        # value is cleared after each pick, so the old pendingMeta() hook (which
        # reads input.files[0]) is empty by design; the chip carries the name,
        # kind and byte size that the old preview element used to show.
        chip = page.locator("#attachmentChipList .attachment-chip").last
        shown_name = (await chip.locator(".attachment-chip-copy strong").inner_text()).strip()
        shown_kind = (await chip.locator(".attachment-chip-icon").inner_text()).strip()
        if shown_name != filename or shown_kind != expected_kind:
            raise AssertionError(
                f"binary picker display mismatch for {expected_kind}: name={shown_name!r}, kind={shown_kind!r}"
            )
        if "attachment-chip-invalid" in (await chip.get_attribute("class") or ""):
            raise AssertionError(f"binary picker refused a supported {expected_kind} file")
        shown_size = (await chip.locator(".attachment-chip-copy small").inner_text()).strip()
        if shown_size != f"{len(marker)} B":
            raise AssertionError(
                f"binary picker size mismatch for {expected_kind}: {shown_size!r} != {len(marker)} B"
            )
        chip_text = (await chip.inner_text()).strip()
        if marker.decode("ascii") in chip_text:
            raise AssertionError(f"binary picker chip exposed content for {expected_kind}")
        verified.append(expected_kind)
        await page.locator("#attachmentChipList .attachment-chip .attachment-remove").last.evaluate("(el) => el.click()")
        await page.wait_for_function(
            "() => document.getElementById('attachmentTray')?.hidden === true && document.querySelectorAll('#attachmentChipList .attachment-chip').length === 0",
            timeout=5_000,
        )
    return verified


async def _run_view(
    page: Page,
    *,
    name: str,
    width: int,
    height: int,
    mobile: bool,
) -> dict[str, Any]:
    await page.set_viewport_size({"width": width, "height": height})

    # The QA server has no COM2 configuration. Verify it fails closed before
    # simulating the browser-facing file lane; real owner isolation and the
    # reference resolver are exercised by the offline ASGI integration suite.
    native_health = await page.request.get(BASE_URL + "/health")
    if (await native_health.json()).get("binary_document_attachment_ready") is not False:
        raise AssertionError("unconfigured file lane must not advertise binary readiness")

    fixture_id = "file_" + "a" * 32
    uploads: list[bytes] = []
    tus_upload = {"offset": 0, "length": 0, "chunks": bytearray()}
    tus_path = "/api/chat/attachments/tus"

    async def fixture_route(route):
        request = route.request
        path = urlparse(request.url).path
        # #6579 step 3: the chat lane stores .docx through the tus protocol on
        # this same server. The QA answers the protocol here so the real browser
        # client runs, and hands the finished original to the chat bridge below.
        if path == tus_path and request.method == "OPTIONS":
            await route.fulfill(status=204, headers={
                "Tus-Version": "1.0.0",
                "Tus-Max-Size": str(1024 * 1024 * 1024),
                "X-Padiem-Tus-Chunk-Max": str(90 * 1024 * 1024),
            })
        elif path == tus_path and request.method == "POST":
            tus_upload["length"] = int(request.headers.get("upload-length") or 0)
            tus_upload["offset"] = 0
            tus_upload["chunks"] = bytearray()
            await route.fulfill(status=201, headers={
                "Location": f"{tus_path}/qa-upload",
                "Tus-Resumable": "1.0.0",
            }, json={"upload_id": "qa-upload"})
        elif path == f"{tus_path}/qa-upload" and request.method == "HEAD":
            await route.fulfill(status=200, headers={
                "Upload-Offset": str(tus_upload["offset"]),
                "Upload-Length": str(tus_upload["length"]),
            })
        elif path == f"{tus_path}/qa-upload" and request.method == "PATCH":
            chunk = request.post_data_buffer or b""
            tus_upload["chunks"] += chunk
            tus_upload["offset"] = len(tus_upload["chunks"])
            await route.fulfill(status=204, headers={"Upload-Offset": str(tus_upload["offset"])})
        elif path == f"{tus_path}/qa-upload" and request.method == "GET":
            stored = bytes(tus_upload["chunks"])
            uploads.append(stored)
            await route.fulfill(status=201, json={
                "ok": True,
                "file": {"file_id": fixture_id, "size_bytes": len(stored)},
            })
        elif path == "/health":
            response = await route.fetch()
            payload = await response.json()
            payload["binary_document_attachment_ready"] = True
            await route.fulfill(response=response, json=payload)
        elif path == "/api/files/capabilities":
            await route.fulfill(json={"ready": True, "formats": ["pdf","docx","pptx","xlsx"]})
        elif path == "/api/files/ticket":
            await route.fulfill(json={"ok":True, "upload_url":"https://files.qa.example/files", "headers":{}})
        elif urlparse(request.url).hostname == "files.qa.example" and path == "/files":
            data = request.post_data_buffer or b""
            uploads.append(data)
            await route.fulfill(status=201, json={"ok":True, "file_id":fixture_id, "size_bytes":len(data)})
        elif path == "/api/chat" and request.method == "POST":
            payload = request.post_data_json
            attachments = payload.get("attachments") or []
            if attachments and attachments[0].get("type") == "file":
                if attachments != [{"type":"file","file_id":fixture_id}]:
                    raise AssertionError("binary turn did not contain only its file reference")
                if not uploads:
                    raise AssertionError("binary turn arrived before the file upload")
                if uploads[-1] == DOC_TEXT.encode("utf-8"):
                    payload["attachments"] = [{"type":"document", "name":DOC_NAME,
                        "media_type":DOC_MIME, "text":DOC_TEXT}]
                else:
                    # Keep the existing real mock Chat DOCX extraction check: the
                    # harness bridges the synthetic file-lane fixture into its
                    # already-supported inline parser. Product traffic is not altered.
                    payload["attachments"] = [{"type":"document", "name":BINARY_NAME,
                        "media_type":BINARY_MIME, "base64":base64.b64encode(uploads[-1]).decode()}]
                headers = {**request.headers, "content-type":"application/json"}
                response = await route.fetch(post_data=json.dumps(payload), headers=headers)
                await route.fulfill(response=response)
            else:
                await route.continue_()
        else:
            await route.continue_()
    await page.route("**/*", fixture_route)

    chat_posts: list[dict[str, Any]] = []

    def record_request(request) -> None:
        parsed = urlparse(request.url)
        if request.method == "POST" and parsed.path in {"/api/chat", "/api/chat/stream"}:
            payload: Any = None
            raw_body = request.post_data_buffer
            if raw_body and request.headers.get("content-type", "").startswith("application/octet-stream"):
                if len(raw_body) < 5:
                    raise AssertionError("binary chat frame too short")
                header_size = int.from_bytes(raw_body[:4], "big")
                if not 0 < header_size <= 65536 or len(raw_body) <= header_size + 4:
                    raise AssertionError("invalid binary chat frame")
                payload = json.loads(raw_body[4:4 + header_size].decode("utf-8"))
                chat_posts.append({"path": parsed.path, "payload": payload, "binary": raw_body[4 + header_size:]})
                return
            if request.post_data:
                try:
                    payload = json.loads(request.post_data)
                except json.JSONDecodeError:
                    payload = request.post_data
            chat_posts.append({"path": parsed.path, "payload": payload})

    page.on("request", record_request)
    # Capture outbound Blob bytes in page: Playwright may omit Blob POST post_data.
    await page.add_init_script("""
    (() => {
      const originalFetch = window.fetch;
      window.__b62RawUploads = [];
      window.fetch = function(input, init) {
        if (input === '/api/chat' && init && init.body instanceof Blob) {
          init.body.arrayBuffer().then(buffer => {
            const bytes = new Uint8Array(buffer);
            const size = new DataView(buffer).getUint32(0, false);
            const metadata = JSON.parse(new TextDecoder().decode(bytes.slice(4, 4 + size)));
            window.__b62RawUploads.push({payload: metadata, binary: Array.from(bytes.slice(4 + size))});
          });
        }
        return originalFetch.apply(this, arguments);
      };
    })();
    """)

    await page.goto(BASE_URL, wait_until="domcontentloaded", timeout=30_000)
    await page.locator("#messageInput").wait_for(state="visible")

    health = await page.evaluate(
        "async () => { const r = await fetch('/health'); return await r.json(); }"
    )
    if health.get("runtime") != "mock":
        raise AssertionError(f"document browser QA must run in mock runtime: {health}")
    if health.get("live_enabled") is not False:
        raise AssertionError(f"live model execution must remain disabled: {health}")
    if health.get("web_tools_ready") is not False:
        raise AssertionError(f"web tools must stay off in document-only QA: {health}")

    if mobile and not await page.locator("#mobileMenu").is_visible():
        raise AssertionError("mobile menu must remain visible on mobile viewport")

    file_input = page.locator("#attachmentFileInput")
    tray = page.locator("#attachmentTray")
    accept = await file_input.get_attribute("accept") or ""
    for extension in (".pdf", ".docx", ".pptx", ".xlsx"):
        if extension not in accept:
            raise AssertionError(f"binary document picker extension missing: {extension} from {accept!r}")

    binary_picker_verified = await _verify_binary_picker_states(page, file_input, tray)

    # Existing text-document path must remain byte-for-byte payload compatible.
    await file_input.set_input_files(
        {"name": DOC_NAME, "mimeType": DOC_MIME, "buffer": DOC_TEXT.encode("utf-8")}
    )

    await tray.wait_for(state="visible", timeout=5_000)
    chip = page.locator("#attachmentChipList .attachment-chip").last
    attachment_name = (await chip.locator(".attachment-chip-copy strong").inner_text()).strip()
    attachment_kind = (await chip.locator(".attachment-chip-icon").inner_text()).strip()
    attachment_size = (await chip.locator(".attachment-chip-copy small").inner_text()).strip()
    note = (await page.locator("#runtimeNote").inner_text()).strip()

    if attachment_name != DOC_NAME:
        raise AssertionError(f"wrong attachment filename shown: {attachment_name!r}")
    if attachment_kind != "MD":
        raise AssertionError(f"wrong document kind shown: {attachment_kind!r}")
    if not attachment_size:
        raise AssertionError("document byte size must be visible")
    if "다음 질문에도 이 파일을 읽을 수 있습니다" not in note:
        raise AssertionError(f"document storage note is unclear: {note!r}")

    await _assert_no_horizontal_overflow(page, f"{name}-attachment")
    await page.screenshot(path=str(OUT_DIR / f"{name}-document-ready.png"), full_page=True)

    await page.locator("#messageInput").fill(QUESTION)
    if await page.locator("#sendButton").is_disabled():
        raise AssertionError("send button stayed disabled after document question input")
    await page.locator("#sendButton").click()

    assistant = await _wait_for_answer(page)
    answer_text = await _assert_mock_answer(assistant)

    user_message = page.locator("#messageList .user-message").last
    user_text = (await user_message.inner_text()).strip()
    if QUESTION not in user_text:
        raise AssertionError("visible user message lost the question")
    if f"문서 · {DOC_NAME}" not in user_text:
        raise AssertionError(f"visible document metadata missing: {user_text!r}")
    if DOC_MARKER in user_text or DOC_MARKER in answer_text:
        raise AssertionError("raw document marker leaked into visible chat text")

    await page.wait_for_function(
        "() => document.getElementById('attachmentTray')?.hidden === true && document.querySelectorAll('#attachmentChipList .attachment-chip').length === 0",
        timeout=5_000,
    )

    if len(chat_posts) != 1:
        raise AssertionError(f"expected exactly one chat POST after text document, saw {chat_posts!r}")
    text_post = chat_posts[0]
    if text_post["path"] != "/api/chat":
        raise AssertionError(f"text document attachment must use completed /api/chat once: {text_post!r}")
    text_payload = text_post["payload"]
    text_attachments = text_payload.get("attachments") if isinstance(text_payload, dict) else None
    expected = [{"type": "file", "file_id": fixture_id}]
    if text_attachments != expected:
        raise AssertionError(f"text document payload mismatch: {text_attachments!r}")

    # Reset conversation state without coupling document QA to the mobile sidebar viewport.
    await page.locator("#newChatButton").evaluate("(el) => el.click()")

    # Binary DOCX path: browser uploads to the file lane and submits a reference.
    binary_payload = _docx_bytes(BINARY_MARKER)
    await file_input.set_input_files(
        {"name": BINARY_NAME, "mimeType": BINARY_MIME, "buffer": binary_payload}
    )
    await tray.wait_for(state="visible", timeout=5_000)
    binary_chip = page.locator("#attachmentChipList .attachment-chip").last
    if (await binary_chip.locator(".attachment-chip-copy strong").inner_text()).strip() != BINARY_NAME:
        raise AssertionError("binary attachment filename not shown")
    if (await binary_chip.locator(".attachment-chip-icon").inner_text()).strip() != "DOCX":
        raise AssertionError("binary attachment kind must show DOCX")
    binary_note = (await page.locator("#runtimeNote").inner_text()).strip()
    if "다음 질문에도 이 파일을 읽을 수 있습니다" not in binary_note:
        raise AssertionError(f"binary document storage note missing: {binary_note!r}")

    # #261102: the chip carries the same bounded metadata the pendingMeta() QA
    # hook used to expose — name, kind and byte size — without the file value.
    binary_size = (await binary_chip.locator(".attachment-chip-copy small").inner_text()).strip()
    if binary_size != f"{len(binary_payload)} B":
        raise AssertionError(f"binary attachment size mismatch: {binary_size!r} != {len(binary_payload)} B")
    binary_chip_text = (await binary_chip.inner_text()).strip()
    if BINARY_MARKER in binary_chip_text:
        raise AssertionError("binary chip exposed document content")

    await page.locator("#messageInput").fill(BINARY_QUESTION)
    await page.locator("#sendButton").click()
    binary_assistant = await _wait_for_answer(page)
    binary_answer = await _assert_mock_answer(binary_assistant)

    binary_user = (await page.locator("#messageList .user-message").last.inner_text()).strip()
    if BINARY_QUESTION not in binary_user or f"문서 · {BINARY_NAME}" not in binary_user:
        raise AssertionError(f"binary visible attachment metadata missing: {binary_user!r}")
    if BINARY_MARKER in binary_user or BINARY_MARKER in binary_answer:
        raise AssertionError("extracted binary document marker leaked into visible chat text")

    await page.wait_for_function(
        "() => document.getElementById('attachmentTray')?.hidden === true && document.querySelectorAll('#attachmentChipList .attachment-chip').length === 0",
        timeout=5_000,
    )

    if len(chat_posts) != 2:
        raise AssertionError(f"expected two total chat POSTs, saw {chat_posts!r}")
    binary_post = chat_posts[1]
    if binary_post["path"] != "/api/chat":
        raise AssertionError(f"binary bridge must dispatch one completed /api/chat: {binary_post!r}")
    binary_request = binary_post["payload"]
    if not isinstance(binary_request, dict):
        raise AssertionError("binary reference request missing")
    if binary_request.get("attachments") != [{"type": "file", "file_id": fixture_id}]:
        raise AssertionError("binary request must carry only the file reference")
    if uploads != [DOC_TEXT.encode("utf-8"), binary_payload]:
        raise AssertionError("file lane must receive each original document once")
    for payload in (text_payload, binary_request):
        if any(key in payload for key in ("model", "provider", "route", "business14")):
            raise AssertionError(f"browser payload must not select model/provider routing: {payload!r}")

    body_text = await page.locator("body").inner_text()
    if DOC_MARKER in body_text or BINARY_MARKER in body_text:
        raise AssertionError("raw/extracted document body marker leaked into visible page text")
    forbidden_identity = (
        "google/gemini",
        "Gemini",
        "Agnes",
        "Poolside",
        "OpenRouter",
        "selected_provider",
        "selected_model",
    )
    leaked = [value for value in forbidden_identity if value in body_text]
    if leaked:
        raise AssertionError(f"concrete model/provider identity leaked into product UI: {leaked}")

    await _assert_no_horizontal_overflow(page, f"{name}-result")
    await page.screenshot(path=str(OUT_DIR / f"{name}-document-result.png"), full_page=True)

    return {
        "viewport": {"width": width, "height": height},
        "health": {
            "runtime": health.get("runtime"),
            "web_tools_ready": health.get("web_tools_ready"),
            "live_enabled": health.get("live_enabled"),
        },
        "binary_picker_formats": binary_picker_verified,
        "text_document": "PASS",
        "binary_docx": "PASS",
        "binary_pending_metadata_only": "PASS",
        "chat_post_count": len(chat_posts),
        "chat_post_paths": [item["path"] for item in chat_posts],
        "mock_truth_label": "PASS",
        "document_body_visible_leak": False,
        "attachment_cleared_after_success": True,
        "concrete_model_provider_leak": [],
        "horizontal_overflow": False,
    }


async def main() -> None:
    report: dict[str, Any] = {
        "base_url": BASE_URL,
        "runtime_expectation": "mock",
        "web_provider_expectation": "off",
        "real_web_provider_calls_expected": 0,
        "real_model_provider_calls_expected": 0,
        "text_document_name": DOC_NAME,
        "binary_document_name": BINARY_NAME,
        "views": {},
    }

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            desktop = await browser.new_page()
            report["views"]["desktop"] = await _run_view(
                desktop, name="desktop", width=1440, height=1000, mobile=False
            )
            await desktop.close()

            mobile = await browser.new_page()
            report["views"]["mobile"] = await _run_view(
                mobile, name="mobile", width=390, height=844, mobile=True
            )
            await mobile.close()
        finally:
            await browser.close()

    report["status"] = "PASS"
    (OUT_DIR / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
