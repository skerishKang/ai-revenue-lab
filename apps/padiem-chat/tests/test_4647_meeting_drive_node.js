"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const drive = require("../static/meeting-drive-upload.js");
const goodSession = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id=sessionexampleABC";
function started(blob) {
  return { ok: true, byte_size: blob.size, mime_type: blob.type, session_uri: goodSession };
}
function jsonResponse(payload, status = 200, extra = {}) {
  return { ok: status < 400, status, headers: { get: (key) => extra[key] ?? null },
    json: async () => payload };
}
test("authorized 1-chunk flow keeps content off PADIEM, receives actual Drive file ID", async () => {
  const blob = new Blob(["hello"], { type: "text/plain" });
  const requests = [];
  const fetch = async (url, options) => {
    requests.push({ url, options });
    if (url === drive.SESSION_PATH) return jsonResponse(started(blob));
    return jsonResponse({ id: "1B2C3D4E5F6G7H8I", name: "fromDrive.txt" }, 200);
  };
  const result = await drive.upload(blob, { fetch });
  assert.equal(result.fileId, "1B2C3D4E5F6G7H8I");
  assert.equal(requests.length, 2);
  assert.equal(requests[0].url, drive.SESSION_PATH);
  assert.deepEqual(JSON.parse(requests[0].options.body), { mime_type: "text/plain", byte_size: 5 });
  assert.equal(requests[1].url, goodSession);
  assert.equal(requests[1].options.method, "PUT");
  assert.equal(requests[1].options.headers["Content-Range"], "bytes 0-4/5");
  assert.equal(requests[1].options.body.size, 5);
  assert.equal(requests[0].options.body.includes("hello"), false);
  assert.equal(JSON.stringify(requests.map(x => x.options.headers || {})).includes("Bearer"), false);
});
test("real resumable chunk status 308 advances by verified Range", async () => {
  const blob = new Blob([new Uint8Array(4 * 1024 * 1024 + 19)], { type: "audio/webm" });
  const puts = [];
  const fetch = async (url, options) => {
    if (url === drive.SESSION_PATH) return jsonResponse(started(blob));
    puts.push(options);
    return puts.length === 1
      ? jsonResponse({}, 308, { Range: "bytes=0-4194303" })
      : jsonResponse({ id: "1a2b3c4d5e6f7g8h" }, 201);
  };
  const result = await drive.upload(blob, { fetch });
  assert.equal(result.fileId, "1a2b3c4d5e6f7g8h");
  assert.equal(puts.length, 2);
  assert.equal(puts[0].headers["Content-Range"], "bytes 0-4194303/4194323");
  assert.equal(puts[1].headers["Content-Range"], "bytes 4194304-4194322/4194323");
});
test("unsupported or missing canonical permission fails closed without provider bytes", async () => {
  const blob = new Blob(["file"], { type: "text/plain" });
  let called = 0;
  const fetch = async () => { called++; return jsonResponse({ error: { code: "no_drive_write" } }, 503); };
  await assert.rejects(drive.upload(blob, { fetch }), error => error.code === "drive_write_unavailable");
  assert.equal(called, 1);
  assert.equal(drive.isSessionUri("https://evil.example/upload/drive/v3/files?uploadType=resumable&upload_id=x"), false);
  assert.equal(drive.isSessionUri("https://www.googleapis.com.evil.example/upload/drive/v3/files?uploadType=resumable&upload_id=x"), false);
  await assert.rejects(drive.upload(new Blob(["hi"], { type: "application/json" }), { fetch }),
    error => error.code === "invalid_upload_file");
  assert.equal(called, 1);
});
test("invalid resumable session or fake Google completion never reports success", async () => {
  const blob = new Blob(["hello"], { type: "text/plain" });
  const invalid = async () => jsonResponse({ ...started(blob), session_uri: "https://evil.example/path" });
  await assert.rejects(drive.upload(blob, { fetch: invalid }), error => error.code === "invalid_upload_session");
  const fake = async (url) => url === drive.SESSION_PATH
    ? jsonResponse(started(blob)) : jsonResponse({ ok: true });
  await assert.rejects(drive.upload(blob, { fetch: fake }), error => error.code === "invalid_drive_receipt");
});

test("over-180MiB authorized upload proceeds to final Drive receipt, never through Chat", async () => {
  // Virtual file accurately exposes all chunk byte counts; the authorized
  // Google endpoint is simulated, not claimed to be a live Drive write.
  const total = 181 * 1024 * 1024;
  const blob = { size: total, type: "audio/webm",
    slice: (start, end) => ({ size: end - start }) };
  let offset = 0;
  let sessionCalls = 0;
  let chunkCalls = 0;
  const fetch = async (url, opts) => {
    if (url === drive.SESSION_PATH) {
      sessionCalls++;
      assert.deepEqual(JSON.parse(opts.body), { mime_type: "audio/webm", byte_size: total });
      return jsonResponse(started(blob));
    }
    assert.equal(url, goodSession);
    const parsed = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(opts.headers["Content-Range"]);
    assert.ok(parsed);
    const start = Number(parsed[1]), end = Number(parsed[2]) + 1;
    assert.equal(start, offset);
    assert.equal(Number(parsed[3]), total);
    assert.equal(opts.body.size, end - start);
    chunkCalls++;
    offset = end;
    return offset < total
      ? jsonResponse({}, 308, { Range: "bytes=0-" + (offset - 1) })
      : jsonResponse({ id: "1B2C3D4E5F6G7H8I" }, 201);
  };
  const result = await drive.upload(blob, { fetch });
  assert.equal(result.fileId, "1B2C3D4E5F6G7H8I");
  assert.equal(offset, total);
  assert.equal(sessionCalls, 1);
  assert.ok(chunkCalls > 45);
});

test("member size rejection returns real server cap without any provider PUT", async () => {
  const blob = { size: 181 * 1024 * 1024, type: "audio/webm",
    slice: (start, end) => ({ size: end - start }) };
  let calls = 0;
  const fetch = async (url) => {
    calls++;
    assert.equal(url, drive.SESSION_PATH);
    return jsonResponse({ ok: false, error: {
      code: "meeting_upload_invalid_media", max_bytes: 180 * 1024 * 1024 } }, 400);
  };
  await assert.rejects(drive.upload(blob, { fetch }), error =>
    error.code === "upload_too_large" && error.maxBytes === 180 * 1024 * 1024);
  assert.equal(calls, 1);
});

test("181 MiB file-backed upload reaches persisted final byte and matches SHA-256", async () => {
  const fs = require("node:fs");
  const os = require("node:os");
  const path = require("node:path");
  const crypto = require("node:crypto");
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "padiem-9099-upload-"));
  const source = path.join(folder, "original.webm");
  const destination = path.join(folder, "provider-stored.webm");
  const total = 181 * 1024 * 1024 + 13;
  let writer;
  try {
    const fd = fs.openSync(source, "w");
    try {
      fs.ftruncateSync(fd, total);
      fs.writeSync(fd, Buffer.from("begin"), 0, 5, 0);
      fs.writeSync(fd, Buffer.from("middle"), 0, 6, 90 * 1024 * 1024);
      fs.writeSync(fd, Buffer.from("END!"), 0, 4, total - 4);
    } finally { fs.closeSync(fd); }
    const blob = await fs.openAsBlob(source, { type: "audio/webm" });
    writer = fs.openSync(destination, "w");
    let offset = 0;
    const fetch = async (url, options) => {
      if (url === drive.SESSION_PATH) {
        assert.deepEqual(JSON.parse(options.body),
          { mime_type: "audio/webm", byte_size: total });
        return jsonResponse(started(blob));
      }
      assert.equal(url, goodSession);
      const bytes = Buffer.from(await options.body.arrayBuffer());
      assert.ok(bytes.length <= 4 * 1024 * 1024);
      const match = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(options.headers["Content-Range"]);
      assert.ok(match);
      assert.equal(Number(match[1]), offset);
      assert.equal(Number(match[3]), total);
      assert.equal(bytes.length, Number(match[2]) - offset + 1);
      fs.writeSync(writer, bytes, 0, bytes.length, offset);
      offset += bytes.length;
      return offset < total
        ? jsonResponse({}, 308, { Range: "bytes=0-" + (offset - 1) })
        : jsonResponse({ id: "1B2C3D4E5F6G7H8I" }, 201);
    };
    const receipt = await drive.upload(blob, { fetch });
    assert.equal(receipt.fileId, "1B2C3D4E5F6G7H8I");
    fs.closeSync(writer); writer = null;
    assert.equal(fs.statSync(destination).size, total);
    const digest = async (file) => {
      const hash = crypto.createHash("sha256");
      for await (const block of fs.createReadStream(file)) hash.update(block);
      return hash.digest("hex");
    };
    assert.equal(await digest(destination), await digest(source));
  } finally {
    if (writer !== null && writer !== undefined) fs.closeSync(writer);
    fs.rmSync(folder, { recursive: true, force: true, maxRetries: 6, retryDelay: 100 });
  }
});
