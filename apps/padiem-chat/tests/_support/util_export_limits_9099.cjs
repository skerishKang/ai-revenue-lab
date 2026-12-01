"use strict";
const fs = require("fs");
const vm = require("vm");
const quote = fs.readFileSync(process.argv[2], "utf8");
const manifest = fs.readFileSync(process.argv[3], "utf8");
const conversation = fs.readFileSync(process.argv[4], "utf8");
const outputs = fs.readFileSync(process.argv[5], "utf8");

function between(source, from, to) {
  const start = source.indexOf(from);
  if (start < 0) throw new Error("Missing source function: " + from);
  const end = source.indexOf(to, start + from.length);
  if (end < 0) throw new Error("Missing source function boundary: " + to);
  return source.slice(start, end);
}

async function quoteScenario(admin) {
  const sender = { value: "", maxLength: 120 };
  const content = { value: "", setAttribute() {} };
  const form = { querySelector: () => null };
  const requests = [];
  const window = {
    fetch: async (_url, config) => {
      requests.push(config);
      return { ok: true, json: async () => ({ sender_hint_chars: admin ? null : 120 }) };
    },
  };
  const ctx = vm.createContext({ sender, content, form, window });
  const functions = [
    "let senderCap = 120;",
    between(quote, "    async function refreshSenderCap() {", '    sender.addEventListener("focus"'),
    between(quote, "    function writeValues(incoming) {", "    async function runPreview("),
  ].join("\n");
  vm.runInContext(functions, ctx, {filename:"util-quote.js"});
  await vm.runInContext("refreshSenderCap()", ctx);
  vm.runInContext('writeValues({sender_hint:"x".repeat(600)})', ctx);
  return {
    maxLength: sender.maxLength,
    valueLength: sender.value.length,
    requestCount: requests.length,
    requestAuthorized: requests[0]?.credentials === "include",
    cap: vm.runInContext("senderCap", ctx),
  };
}

function downloadSandbox() {
  const state = { blobs: [], downloaded: [], revoked: 0 };
  const URL = {
    createObjectURL(blob) { state.blobs.push(blob); return "blob:test"; },
    revokeObjectURL() { state.revoked++; },
  };
  const document = {
    createElement(tag) {
      if (tag !== "a") throw new Error("unexpected element " + tag);
      return {
        href: "", download: "", hidden: false,
        click() { state.downloaded.push(this.download); },
        remove() {},
      };
    },
    body: { appendChild() {} },
  };
  return { state, URL, document };
}

async function answerDownload() {
  const sandbox = downloadSandbox();
  const ctx = vm.createContext({ ...sandbox, Blob });
  const functions = [
    between(outputs, "  function safeFilename(title) {", "  function answerCopyApi()"),
    between(outputs, "  function downloadText(text, title) {", "  function lifecycleApi()"),
  ].join("\n");
  vm.runInContext(functions, ctx, {filename:"outputs.js"});
  const longText = "아주 긴 답변\n".repeat(25000);
  ctx.longText = longText;
  vm.runInContext('downloadText(longText, "답변 다운로드 테스트")', ctx);
  return {
    preserved: await sandbox.state.blobs[0].text() === longText,
    downloads: sandbox.state.downloaded.length,
    revoked: sandbox.state.revoked,
    filename: sandbox.state.downloaded[0],
  };
}

async function conversationDownload() {
  const sandbox = downloadSandbox();
  const entries = Array.from({length:1500}, (_,i) => ({
    label: i % 2 === 0 ? "나" : "Padiem Chat",
    text: "turn:" + i + " " + "기록".repeat(100),
  }));
  const ctx = vm.createContext({
    ...sandbox, Blob, entries,
    hasIncompleteAssistant: () => false,
    collectConversation: () => entries,
    exportButton: { disabled: false },
    Date,
  });
  const functions = [
    between(conversation, "  function exportFilename() {", "  function updateExportState()"),
    between(conversation, "  function downloadConversation() {", '  exportButton.addEventListener("click"'),
  ].join("\n");
  vm.runInContext(functions, ctx, {filename:"conversation-export.js"});
  vm.runInContext("downloadConversation()", ctx);
  const text = await sandbox.state.blobs[0].text();
  return {
    allEntries: text.includes(entries[0].text) && text.includes(entries.at(-1).text)
       && text.split("turn:").length - 1 === entries.length,
    downloads: sandbox.state.downloaded.length,
    revoked: sandbox.state.revoked,
  };
}

function manifestValues() {
  const sandbox = vm.createContext({ window: {} });
  vm.runInContext(manifest, sandbox, {filename:"util-manifest.js"});
  const lookup = sandbox.window.PadiemUtilManifest;
  const tools = ["speech","sns","meeting","quote"].map((id) => lookup.getTool(id));
  return {
    idsPresent: tools.every(Boolean),
    quoteContentMax: tools[3].fields.find((field)=>field.key==="content").maxLength,
    quoteSenderMax: tools[3].fields.find((field)=>field.key==="sender_hint").maxLength,
  };
}

(async () => {
  const member = await quoteScenario(false);
  const admin = await quoteScenario(true);
  const answer = await answerDownload();
  const conversationResult = await conversationDownload();
  const fields = manifestValues();
  console.log(JSON.stringify({member,admin,answer,conversation:conversationResult,fields}));
})().catch((err) => { console.error(err.stack||err.message);process.exitCode=1; });
