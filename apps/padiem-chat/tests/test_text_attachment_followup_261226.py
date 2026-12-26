"""Small text files upload through the file lane so a later question can still read them."""
from __future__ import annotations

import base64
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest

from _r5_streaming_harness import SCENARIOS, run_streaming_scenario
from _support.attachment_followup import CHAT, ask, first, upload, world
from _support.turn_save import ANSWER, QUESTION

STATIC = Path(__file__).resolve().parents[1] / "static"
FILE_ID = "file_" + "b" * 32

_NODE = r"""
const fs = require("fs");
const vm = require("vm");
const path = require("path");
const STATIC = process.argv[2];
const FILES = JSON.parse(process.argv[3]);
const MODE = process.argv[4];

function makeElement(tag) {
  const attrs = {};
  return {
    tagName: String(tag || "div").toUpperCase(), className: "", textContent: "", value: "",
    hidden: false, disabled: false, dataset: {}, children: [],
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] === undefined ? null : attrs[k]; },
    append(...xs) { xs.forEach((x) => this.children.push(x)); },
    appendChild(x) { this.children.push(x); return x; },
    replaceChildren(...xs) { this.children = xs; },
    addEventListener() {},
    remove() {},
    closest() { return null; },
  };
}
const nodes = {};
for (const id of ["attachmentTray", "attachmentChipList", "attachmentFileInput"]) {
  nodes[id] = makeElement(id === "attachmentFileInput" ? "input" : "div");
}
const document = {
  documentElement: { lang: "ko" },
  createElement: (t) => makeElement(t),
  getElementById: (id) => nodes[id] || null,
  querySelectorAll: () => [],
  addEventListener() {},
};
const window = {
  addEventListener() {},
  clearTimeout,
  setTimeout,
  PadiemAttachmentCapabilities: {
    fileLaneSupported: true, maxPerMessage: 10, countLimitKnown: true, setMaxPerMessage() {},
  },
};
window.window = window;

let uploadedSize = 0;
async function fakeFetch(url, options) {
  const target = String(url);
  if (target === "/api/files/capabilities") {
    if (MODE === "unauthorized") return {ok: false, status: 401, json: async () => ({})};
    return {ok: true, json: async () => ({ready: MODE === "ready", max_per_message: 10})};
  }
  if (target === "/api/files/ticket") {
    return {ok: true, json: async () => ({ok: true, upload_url: "https://files.example.test/files", headers: {}})};
  }
  uploadedSize = options.body.size;
  return {ok: true, json: async () => ({ok: true, file_id: "file_" + "b".repeat(32), size_bytes: uploadedSize})};
}

const ctx = {
  window, document, console, fetch: fakeFetch, TextDecoder, TextEncoder, Uint8Array,
  AbortController, Promise, Map, Set, WeakMap, Array, JSON, Date, Error, TypeError,
  Number, String, Boolean, Object, RegExp, Math, Buffer, setTimeout, clearTimeout, URL,
};
vm.createContext(ctx);
for (const file of ["file-lane.js", "chat-core-module.js", "chat-conversation-module.js"]) {
  vm.runInContext(fs.readFileSync(path.join(STATIC, file), "utf8"), ctx, {filename: file});
}

const core = window.PadiemChatCoreModule.create({
  ALLOWED_DOCUMENT_TYPES: new Set(["text/plain", "text/markdown", "text/csv", "application/json"]),
  DOCUMENT_EXTENSION_TYPES: new Map([[".txt", "text/plain"], [".md", "text/markdown"], [".csv", "text/csv"], [".json", "application/json"]]),
  uiT: (k) => k,
  attachmentCopy: () => ({unsupportedFormat: "unsupported"}),
});
const input = nodes.attachmentFileInput;
let selected = [];
const deps = {
  get selectedAttachments() { return selected; },
  set selectedAttachments(v) { selected = v; },
  inFlight: false,
  ALLOWED_IMAGE_TYPES: new Set(["image/png", "image/jpeg"]),
  uiT: (k) => k,
  extensionOf: core.extensionOf,
  formatBytes: core.formatBytes,
  readDocumentFile: core.readDocumentFile,
  selectImage: async (f) => ({type: "image", name: f.name, mediaType: f.type, byteSize: f.size, file: f}),
  binaryDocuments: null,
  attachmentFileInput: input,
  attachmentButton: null,
  setNote() {}, updateComposer() {}, idleNote: () => "idle",
};
const conversation = window.PadiemChatConversationModule.create(deps);
deps.attachmentCountLimit = conversation.attachmentCountLimit;
deps.renderAttachmentChips = conversation.renderAttachmentChips;
deps.removeAttachmentItem = conversation.removeAttachmentItem;

(async () => {
  const files = FILES.map((spec) => {
    const raw = Buffer.from(spec.content_b64, "base64");
    return {
      name: spec.name, type: spec.type || "", size: raw.length,
      async arrayBuffer() {
        return raw.buffer.slice(raw.byteOffset, raw.byteOffset + raw.byteLength);
      },
    };
  });
  await conversation.addAttachmentFiles(files);
  const uploads = [];
  for (const item of selected) {
    if (item.fileLane && !item.fileId) {
      try {
        const ref = await window.PadiemFileLane.upload(item.file, new AbortController().signal);
        Object.assign(item, ref);
        uploads.push({name: item.name, fileId: item.fileId});
      } catch (error) {
        uploads.push({name: item.name, error: String(error && error.message || error)});
      }
    }
  }
  const chips = selected.map((item) => ({
    type: item.type, name: item.name, mediaType: item.mediaType, byteSize: item.byteSize,
    invalid: Boolean(item.invalid), error: item.error || null, fileLane: Boolean(item.fileLane),
    hasFile: Boolean(item.file), text: item.text === undefined ? null : item.text,
    fileId: item.fileId || null,
  }));
  process.stdout.write(JSON.stringify({chips, uploads, payload: conversation.attachmentPayload(selected), note: conversation.attachmentTrayNote()}));
})().catch((error) => { console.error(error && error.stack || error); process.exit(1); });
"""


def browser_intake(files, mode="ready"):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    specs = []
    for spec in files:
        specs.append({"name": spec["name"], "type": spec.get("type", ""),
                      "content_b64": base64.b64encode(spec["content"]).decode("ascii")})
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "intake.js"
        script.write_text(_NODE, encoding="utf-8", newline="\n")
        completed = subprocess.run(
            [node, str(script), str(STATIC), json.dumps(specs), mode],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_small_text_files_send_file_id():
    for name, media in (("note.txt", "text/plain"), ("note.md", "text/markdown"),
                        ("note.csv", "text/csv")):
        result = browser_intake([{"name": name, "type": media, "content": f"본문 {name}".encode()}])
        assert result["chips"][0]["fileLane"] is True
        assert result["chips"][0]["hasFile"] is True
        assert result["payload"] == [{"type": "file", "file_id": FILE_ID}]


def test_upload_failure_falls_back_to_text_and_abort_sends_nothing():
    SCENARIOS["text_fallback_failure_261226"] = r"""
  const attWindow = {};
  const attCtx = {
    window: attWindow, console, JSON, Object, Array, Math, Date,
    document: {documentElement: {lang: "ko"}, getElementById: () => null,
      querySelectorAll: () => [], createElement: () => ({})},
    Error, TypeError, Number, String, Boolean, RegExp, Promise, Map, Set, WeakMap,
  };
  vm.createContext(attCtx);
  vm.runInContext(fs.readFileSync(path.join(STATIC, "chat-conversation-module.js"), "utf8"),
    attCtx, {filename: "chat-conversation-module.js"});
  deps.attachmentPayload = attWindow.PadiemChatConversationModule.create({}).attachmentPayload;
  let uploads = 0;
  window.PadiemFileLane = {
    upload() { uploads += 1; return Promise.reject(new Error("upload failed")); },
  };
  const ok = await api.requestAnswer(
    [{role: "user", content: "질문"}], "auto",
    [{type: "document", name: "note.txt", mediaType: "text/plain", byteSize: 5, text: "hello",
      file: {name: "note.txt"}, fileLane: true}],
    {product: "chat", project: null}, false, false,
  );
  results.ok = ok;
  results.uploads = uploads;
  results.request = lastRequest();
"""
    failed = run_streaming_scenario("text_fallback_failure_261226")
    assert failed["ok"] is True and failed["uploads"] == 1
    assert failed["request"]["path"] == "/api/chat"
    assert failed["request"]["body"]["attachments"] == [
        {"type": "document", "name": "note.txt", "media_type": "text/plain", "text": "hello"}
    ]

    SCENARIOS["text_fallback_abort_261226"] = r"""
  const attWindow = {};
  const attCtx = {
    window: attWindow, console, JSON, Object, Array, Math, Date,
    document: {documentElement: {lang: "ko"}, getElementById: () => null,
      querySelectorAll: () => [], createElement: () => ({})},
    Error, TypeError, Number, String, Boolean, RegExp, Promise, Map, Set, WeakMap,
  };
  vm.createContext(attCtx);
  vm.runInContext(fs.readFileSync(path.join(STATIC, "chat-conversation-module.js"), "utf8"),
    attCtx, {filename: "chat-conversation-module.js"});
  deps.attachmentPayload = attWindow.PadiemChatConversationModule.create({}).attachmentPayload;
  let startedResolve;
  const started = new Promise((resolve) => { startedResolve = resolve; });
  window.PadiemFileLane = {
    upload(_file, signal) {
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => {
          const error = new Error("upload aborted"); error.name = "AbortError"; reject(error);
        });
        startedResolve();
      });
    },
  };
  const pending = api.requestAnswer(
    [{role: "user", content: "질문"}], "auto",
    [{type: "document", name: "note.txt", mediaType: "text/plain", byteSize: 5, text: "hello",
      file: {name: "note.txt"}, fileLane: true}],
    {product: "chat", project: null}, false, false,
  );
  await started;
  api.cancelActiveStream();
  results.ok = await pending;
  results.request = lastRequest();
"""
    aborted = run_streaming_scenario("text_fallback_abort_261226")
    assert aborted["ok"] is False
    assert aborted["request"] is None or aborted["request"]["path"] != "/api/chat"


def test_unavailable_or_signed_out_lane_sends_text():
    for mode in ("not_ready", "unauthorized"):
        result = browser_intake([{"name": "note.txt", "type": "text/plain", "content": b"plain body"}], mode)
        assert result["chips"][0]["fileLane"] is False
        assert result["payload"] == [
            {"type": "document", "name": "note.txt", "media_type": "text/plain", "text": "plain body"}
        ]


def test_replacement_character_and_empty_file_keep_text_path():
    bad = browser_intake([{"name": "broken.txt", "type": "text/plain",
                           "content": "before\ufffdafter".encode("utf-8")}])
    assert bad["chips"][0]["fileLane"] is False
    assert bad["payload"][0]["text"] == "before\ufffdafter"

    empty = browser_intake([{"name": "empty.txt", "type": "text/plain", "content": b""}])
    assert empty["chips"][0]["invalid"] is True
    assert empty["chips"][0]["error"] == "empty-document"


def test_two_text_files_and_pdf_attach_together():
    pdf = b"%PDF-1.4\n"
    result = browser_intake([
        {"name": "one.txt", "type": "text/plain", "content": "하나".encode()},
        {"name": "two.md", "type": "text/markdown", "content": "둘".encode()},
        {"name": "three.pdf", "type": "application/pdf", "content": pdf},
    ])
    assert [chip["invalid"] for chip in result["chips"]] == [False, False, False]
    assert [chip["fileLane"] for chip in result["chips"]] == [True, True, True]
    assert result["payload"] == [{"type": "file", "file_id": FILE_ID}] * 3


async def test_uploaded_small_text_is_read_on_next_question(world):
    marker = uuid4().hex
    intake = browser_intake([{"name": "note.txt", "type": "text/plain", "content": marker.encode()}])
    chip = intake["chips"][0]
    if chip["fileLane"]:
        ref = await upload(world, marker.encode(), "note.txt")
        attachments = [ref]
    else:
        attachments = [{"type": "document", "name": "note.txt", "media_type": "text/plain", "text": marker}]
    result = await ask(world, CHAT, text=QUESTION, attachments=attachments)
    cid = result["conversation_id"]
    await ask(world, CHAT, cid)
    assert world.model.calls == 2
    assert marker in world.model.contexts[-1]


async def test_uploaded_bom_csv_is_read_on_next_question(world):
    marker = uuid4().hex
    raw = b"\xef\xbb\xbfname,value\n" + marker.encode() + b",1\n"
    intake = browser_intake([{"name": "table.csv", "type": "text/csv", "content": raw}])
    chip = intake["chips"][0]
    assert chip["fileLane"] is True
    ref = await upload(world, raw, "table.csv", "text/csv")
    result = await ask(world, CHAT, text=QUESTION, attachments=[ref])
    cid = result["conversation_id"]
    await ask(world, CHAT, cid)
    assert world.model.calls == 2
    assert marker in world.model.contexts[-1]


def test_attachment_note_matches_storage():
    txt = browser_intake([{"name": "note.txt", "type": "text/plain", "content": b"text"}])
    assert txt["note"] == "attachment-stored-note"
    pdf = browser_intake([{"name": "doc.pdf", "type": "application/pdf", "content": b"%PDF-1.4"}])
    assert pdf["note"] == "attachment-stored-note"
    data = browser_intake([{"name": "data.json", "type": "application/json", "content": b"{}"}])
    assert data["note"] == "attachment-document-note"
    image = browser_intake([{"name": "photo.png", "type": "image/png", "content": b"png"}])
    assert image["note"] == "attachment-image-note"
