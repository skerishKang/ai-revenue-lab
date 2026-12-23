/**
 * padiem-chat-front — the #5573 stage-4 front door for chat.padiem.net.
 *
 * Pure proxy: the request body, response body, streaming (SSE) and WebSocket
 * upgrade pass through untouched, JSON/HTML rewriting never happens, and
 * there is no crypto here — the 10 ms free-plan CPU budget is spent on
 * URL/header assembly and one fetch. The one bounded exception is the
 * refused-connection replay below, which buffers only an eligible small
 * write body (at most 64KiB) so it can be re-sent byte-identical. A response
 * is returned as the exact object fetch produced, which is what keeps
 * Set-Cookie (multiple) and 101 upgrades intact.
 *
 * Fallback (stage 4, request-scoped with a SHORT health cache):
 *   read (GET/HEAD/OPTIONS)  com2 health failure/connection refusal → FALLBACK_MODE:
 *                              service → env.CHAT_WORKER.fetch(request)
 *                              static  → 503 maintenance page
 *   write                    com2 health failure/connection refusal →
 *                              COM2_CANONICAL != "writes": same fallback rules
 *                              COM2_CANONICAL  == "writes": 503 maintenance,
 *                              NEVER the Python Worker (data must not split).
 *
 * Refused-connection retry (#9705 stage 3, owner decision 2026-12-11):
 *   a connection-refused failure means the request never reached COM2, so an
 *   eligible request is re-sent after 0.5s, 1s, then 2s waits inside one 35s
 *   budget measured from the first attempt. Eligible means GET/HEAD, or a
 *   small-bodied POST/PUT/PATCH outside the excluded classes (answer
 *   generation, app AI, book-AI records, account deletion, uploads, MCP,
 *   auth and voice writes, OAuth writes, DELETE/OPTIONS, streaming). A
 *   response of any status, a timeout and any other transport failure are
 *   never re-sent. Inside the budget the origin is not marked unhealthy;
 *   when the budget runs out the fallback rules above apply unchanged.
 *
 * Redirects are forwarded with redirect:"manual" so a Google/OAuth 302 reaches
 * the browser instead of being followed inside the Worker.
 */

import { newRequestId, signedRequestHeaders } from "./edge-proof.mjs";
import { errorPageHtml, wantsHtml } from "./error-copy.mjs";

// Security response headers, attached to every front answer (proxied upstream,
// static asset, maintenance page and front-generated error alike). The values
// mirror the reviewed Worker configuration (apps/padiem-chat/app/worker_config.py):
// the microphone stays same-origin because the voice composer's getUserMedia
// runs on this origin (static/voice-stt-wiring.js, static/voice-live-session.js),
// and every script/style origin in the report-only policy is one the static
// files actually load (same-origin assets, cdn.jsdelivr.net + Google Fonts
// stylesheets imported by static/padiem-foundation.css, www.googleapis.com for
// the meeting Drive resumable upload). The body policy rides Report-Only so a
// real page breakage is observed, never caused; frame-ancestors alone is
// enforced because it cannot affect how a top-level page renders.
const PERMISSIONS_POLICY = "camera=(), microphone=(self), geolocation=()";
const FRAME_ANCESTORS_CSP = "frame-ancestors 'none'";
// Kept as one literal string: the python contract test pins this exact text
// back onto worker.mjs so the front and the legacy entry cannot drift apart.
const CSP_REPORT_ONLY = `default-src 'self'; base-uri 'none'; object-src 'none'; frame-src blob:; frame-ancestors 'none'; script-src 'self'; connect-src 'self' https://www.googleapis.com; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com; form-action 'self'`;
const SECURITY_RESPONSE_HEADERS = {
  "x-content-type-options": "nosniff",
  "referrer-policy": "strict-origin-when-cross-origin",
  "permissions-policy": PERMISSIONS_POLICY,
  "x-frame-options": "DENY",
  "content-security-policy": FRAME_ANCESTORS_CSP,
  "content-security-policy-report-only": CSP_REPORT_ONLY,
};

function withSecurityHeaders(response) {
  // WebSocket upgrades pass through untouched: rebuilding the response would
  // break the 101 protocol pairing, and a socket exchange is not a document
  // the header set addresses.
  if (response.status === 101 || response.webSocket) return response;
  const headers = new Headers(response.headers);
  for (const [name, value] of Object.entries(SECURITY_RESPONSE_HEADERS)) {
    headers.set(name, value);
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

const READ_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const DEFAULT_HEALTH_TTL_MS = 10000;
const DEFAULT_TIMEOUT_MS = 8000;
// A tool call can wait while a common Claw background command is running. The
// MCP response ceiling is separate from the PC process lifetime.
const DEFAULT_MCP_TIMEOUT_MS = 180000;
// #6735: the orchestration answer is one buffered JSON document, so its deadline
// covers the whole model pipeline. The generic 8s write window is far too short
// for it; 60s is the CTO's fixed ceiling, and a configured ORCHESTRATION_TIMEOUT_MS
// still takes precedence.
const DEFAULT_ORCHESTRATION_TIMEOUT_MS = 60000;
// #6460: every path whose answer is produced by a model call behind COM2 needs the
// same first-byte deadline as /api/orchestration — what is slow is the answer, not
// the write (guest /api/chat/stream measured 504 at 9.9s against the 8s window while
// the same answer completes in ~10-11s). Ordinary writes — saves, settings, files,
// account, connectors — deliberately stay on the 8s window.
const ANSWER_GENERATION_PATHS = new Set([
  "/api/orchestration",
  "/api/orchestration/resume",
  "/api/chat",
  "/api/chat/stream",
  "/api/claw/general",
  "/api/claw/manual-intake/execute",
  "/api/claw/manual-intake/preview",
  "/api/b66/ai/chat",
  "/api/bookai/ask",
  "/api/chat/continue",
]);
const DEFAULT_API_READ_TIMEOUT_MS = 30000;
// The host→Chat-Worker voice RPC (#7228) has exactly one edge route. It goes
// straight to the CHAT_WORKER service binding so that lane needs no public
// hostname of its own; the Worker still verifies the host's service proof.
const VOICE_RPC_PATH = "/internal/rpc/voice_stt";
// #10112: the three Android enrollment paths belong to the Chat Worker, which
// already holds the canonical Identity and Broker bindings. Default OFF: only
// the exact switch value sends them there; otherwise routing stays unchanged.
const ENROLLMENT_WORKER_SWITCH = "PADIEM_FRONT_ENROLLMENT_TO_WORKER";
const ENROLLMENT_WORKER_PATHS = new Set([
  "/api/claw/connector/android-enrollment/challenge",
  "/api/claw/connector/enrollments/redeem",
  "/api/claw/connector/android-enrollment/disconnect",
]);
// File uploads hold the request open while the file (or one ≤90MB tus chunk) drains
// to COM2 — a healthy upload must not die on the plain write deadline. PATCH/POST on
// every upload lane below gets its own allowance (TUS_UPLOAD_TIMEOUT_MS); the HEAD
// offset check keeps the API read deadline. A new upload lane is added to this list.
const DEFAULT_TUS_TIMEOUT_MS = 180000;
const FILE_UPLOAD_PATHS = [
  /^\/api\/projects\/[^/]+\/files\/tus(?:\/|$)/,
  /^\/api\/chat\/attachments\/tus(?:\/|$)/,
  /^\/api\/claw\/office\/web-sources\/tus(?:\/|$)/,
  /^\/api\/document-conversions\/[^/]+\/files$/,
];
// The common-login callback is a redirect, but COM2 only answers it after an OAuth
// exchange, a JWKS verification and an identity RPC. Under the plain read deadline
// the browser saw upstream_timeout while the host was still finishing the login, so
// this one path gets its own allowance; every other /auth/* keeps the short one.
const DEFAULT_AUTH_CALLBACK_TIMEOUT_MS = 30000;
// The login write (/api/auth/*) waits on the same host work as the callback: an
// OAuth exchange, a JWKS-verified token and the canonical identity RPC. Measured
// on the host: 52 events over 3 days where resolve_or_create_product_link alone
// ran past the 5s window and the front answered a cookie-less 504 while the
// session was created right after it. #6957 lightened that RPC; until its effect
// is measured, the login write keeps its own window so the cookie the host
// already made reaches the browser. Every other write keeps the generic window.
const DEFAULT_AUTH_WRITE_TIMEOUT_MS = 30000;
// #7293: a voice STT write waits on the STT Worker's own bounded upstream
// budget (the token mint and the file transcription each allow the upstream
// 8s/25s inside apps/padiem-voice-stt/voice_stt_contract.py), and the mint
// rides the host→Chat-Worker RPC on top (measured on the host: 5.7s, 7.1s and
// 7.6s total on 2026-11-08/09 — the 7.6s one was a 200 the front still cut at
// the generic 8s window, and the browser lost the same race). Like the login
// write, these two writes get their own allowance; every other write keeps
// the generic window.
const DEFAULT_VOICE_STT_WRITE_TIMEOUT_MS = 30000;
// #9705 refused-connection retry budget: 35s from the first attempt covers the
// worst restart stop (28.6s) plus start-ready time; the waits between attempts
// are 0.5s, 1s, then 2s. A small write is buffered (and so replayable) only up
// to 64KiB; larger bodies stream once and are never re-sent.
const REFUSED_RETRY_BUDGET_MS = 35000; // tier-limit-keep: 3 restart-gap wait budget fixed by owner decision #9705
const REFUSED_RETRY_DELAYS_MS = [500, 1000, 2000];
const REFUSED_RETRY_SMALL_BODY_BYTES = 65536; // tier-limit-keep: 3 replay buffer bound for refused-connection retries
const TIMED_OUT = Symbol("timed_out");
const CONNECTION_REFUSED = Symbol("connection_refused");
const TRANSPORT_FAILED = Symbol("transport_failed");
const SIGNING_FAILED = Symbol("signing_failed");
// 답변 시간 예산: one request id crosses the front door in both directions. Chat's
// telemetry accepts a bounded client-supplied id and echoes it as X-Request-Id,
// so the same value on a front-generated timeout ties the two logs together.
const REQUEST_ID_RE = /^[A-Za-z0-9._:-]{8,64}$/;

function requestIdFor(request) {
  const incoming = request.headers.get("x-request-id");
  if (incoming && REQUEST_ID_RE.test(incoming)) return incoming;
  return newRequestId();
}

export const MAINTENANCE_HTML = `<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>잠시 점검 중</title>
<style>body{font-family:system-ui,sans-serif;margin:0;display:grid;place-items:center;min-height:100vh;background:#0f1115;color:#e8eaf0}main{text-align:center;padding:24px}h1{font-size:1.25rem;font-weight:600}p{color:#9aa3b2}</style>
</head><body><main><h1>잠시 점검 중입니다</h1><p>곧 다시 이용할 수 있습니다. 잠시 후 새로고침해 주세요.</p></main></body></html>`;

function maintenanceResponse(reason, requestId) {
  return new Response(MAINTENANCE_HTML, {
    status: 503,
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "no-store, max-age=0",
      "retry-after": "120",
      "x-padiem-front": reason,
      ...(requestId ? { "x-request-id": requestId } : {}),
    },
  });
}

function numeric(value, fallback) {
  const parsed = Number.parseInt(String(value ?? ""), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

function connectionRefused(error) {
  const cause = error?.cause;
  return error?.code === "ECONNREFUSED" || cause?.code === "ECONNREFUSED" ||
    /\b(?:ECONNREFUSED|connect(?:ion)? (?:failed|refused))\b/i.test(String(error?.message || ""));
}

async function readSmallBody(request) {
  // Buffer a clone of the body for an identical replay after a refused
  // connection. Returns null when the body is larger than the replay bound
  // or cannot be cloned/read, meaning: stream it once, never re-send it.
  // The original body is left untouched either way.
  try {
    if (!request.body) return new Uint8Array(0);

    const declared = Number.parseInt(request.headers.get("content-length") || "", 10);
    if (Number.isFinite(declared) && declared > REFUSED_RETRY_SMALL_BODY_BYTES) return null;

    const reader = request.clone().body.getReader();
    const chunks = [];
    let total = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;

      total += value.length;
      if (total > REFUSED_RETRY_SMALL_BODY_BYTES) {
        // Too large to replay: drain the clone, discarding, so the original
        // stream stays readable for the single forward below. The clone
        // reader is deliberately not cancelled here: with the other tee
        // branch unread, that cancel may never settle.
        chunks.length = 0;
        for (;;) {
          const rest = await reader.read();
          if (rest.done) break;
        }
        return null;
      }
      chunks.push(value);
    }

    const buffered = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
      buffered.set(chunk, offset);
      offset += chunk.length;
    }
    return buffered;
  } catch {
    return null;
  }
}

function requestFailure(request, status, code, requestId) {
  // A browser that navigated here must not be shown the JSON body it cannot
  // read as a page; a machine call keeps the JSON it parses.
  if (wantsHtml(request)) {
    return new Response(errorPageHtml(code, new URL(request.url).pathname), {
      status,
      headers: {
        "content-type": "text/html; charset=utf-8",
        "cache-control": "no-store, max-age=0",
        "retry-after": "30",
        "x-padiem-front": code,
        ...(requestId ? { "x-request-id": requestId } : {}),
      },
    });
  }
  return new Response(JSON.stringify({ error: { code, message: "요청을 처리하지 못했습니다. 다시 시도해 주세요." } }), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      ...(requestId ? { "x-request-id": requestId } : {}),
    },
  });
}

function originEnv(env) {
  const raw = String(env.FRONT_ORIGIN || "").trim();
  if (!raw) throw new Error("FRONT_ORIGIN is required");
  const origin = new URL(raw);
  if (origin.protocol !== "https:") throw new Error("FRONT_ORIGIN must be https");
  return origin;
}

export function createFront({ fetchImpl = (...args) => fetch(...args), now = () => Date.now(), sign = signedRequestHeaders, sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)) } = {}) {
  // origin -> timestamp of the last upstream failure (short, request-scoped use)
  const unhealthySince = new Map();

  function healthy(origin, ttlMs) {
    const since = unhealthySince.get(origin);
    if (since === undefined) return true;
    return now() - since > ttlMs;
  }

  function markFailure(origin) {
    unhealthySince.set(origin, now());
  }

  function withOrchestrationTotal(response, started, status, path = "/api/orchestration") {
    // The total covers exactly the upstream answer: the log line prints when
    // the upstream body has fully streamed through. The bytes pass through
    // untouched — lengths only, never the body, never cookies, never identity.
    const ttfb = Math.round(now() - started);
    const { readable, writable } = new TransformStream();
    response.body.pipeTo(writable).then(() => {
      console.log(`orchestration_timing path=${path} status=${status} ttfb_ms=${ttfb} total_ms=${Math.round(now() - started)}`);
    }).catch(() => {
      console.log(`orchestration_timing path=${path} status=${status} ttfb_ms=${ttfb} total_ms=stream_aborted`);
    });
    return new Response(readable, {
      status: response.status, statusText: response.statusText, headers: response.headers,
    });
  }

  async function forward(request, target, env, timeoutMs, { requestId = null, answerBudgetMs = null, retryable = false } = {}) {
    // A refused connection never delivered the request, so an eligible small
    // write can be replayed byte-identical from the buffered clone. Buffering
    // happens here, before the first attempt, because a body stream can be
    // consumed only once. GET/HEAD carry no body to buffer. When buffering
    // declines, the write streams once exactly as before and is not retried.
    const startedAt = now();
    let replayBody = null;
    let canRetry = retryable;
    if (canRetry && request.method !== "GET" && request.method !== "HEAD") {
      replayBody = await readSmallBody(request);
      if (replayBody === null) canRetry = false;
    }

    let retryIndex = 0;
    for (;;) {
      let headers;
      try {
        headers = await sign(request, env.PADIEM_COM2_EDGE_SECRET);
      } catch {
        // A local signing/configuration error is not evidence that COM2 is down.
        return SIGNING_FAILED;
      }
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        headers.delete("host");
        headers.set("x-forwarded-host", new URL(request.url).host);
        headers.set("x-forwarded-proto", "https");
        if (requestId) headers.set("x-request-id", requestId);
        if (answerBudgetMs) headers.set("x-padiem-answer-budget-ms", String(answerBudgetMs));
        const ip = request.headers.get("cf-connecting-ip");
        if (ip) {
          const prior = request.headers.get("x-forwarded-for");
          headers.set("x-forwarded-for", prior ? `${prior}, ${ip}` : ip);
          headers.set("x-real-ip", ip);
        }
        const init = { method: request.method, headers, redirect: "manual", signal: controller.signal };
        if (request.method !== "GET" && request.method !== "HEAD") {
          if (replayBody !== null) {
            init.body = replayBody;
          } else {
            init.body = request.body;
          }
          init.duplex = "half";
        }
        const response = await fetchImpl(new Request(target.toString(), init));
        // Headers are in: the stream may outlive any deadline (SSE); never abort it.
        clearTimeout(timer);
        return response;
      } catch (error) {
        clearTimeout(timer);
        if (controller.signal.aborted) return TIMED_OUT;
        if (!connectionRefused(error)) return TRANSPORT_FAILED;
        if (!canRetry) return CONNECTION_REFUSED;

        // A refused attempt waits out the restart inside the fixed budget.
        // No attempt is scheduled past 35s from the first attempt, and no
        // failure is recorded here: the caller marks the origin only when
        // this final refusal comes back.
        const delay = REFUSED_RETRY_DELAYS_MS[Math.min(retryIndex, REFUSED_RETRY_DELAYS_MS.length - 1)];
        if (now() - startedAt + delay > REFUSED_RETRY_BUDGET_MS) return CONNECTION_REFUSED;
        retryIndex += 1;
        await sleep(delay);
        if (now() - startedAt > REFUSED_RETRY_BUDGET_MS) return CONNECTION_REFUSED;
      }
    }
  }

  async function fallback(request, env, isWrite, requestId = null) {
    const mode = String(env.FALLBACK_MODE || "static").trim().toLowerCase();
    if (mode === "service" && env.CHAT_WORKER && typeof env.CHAT_WORKER.fetch === "function") {
      try {
        const response = await env.CHAT_WORKER.fetch(request);
        if (response) return response;
      } catch {
        // The fallback itself failing falls through to the honest static answer.
      }
    }
    return maintenanceResponse(isWrite ? "write_refused" : "read_fallback_static", requestId);
  }

  // Static answers carry a short fresh window plus background revalidation.
  // The static URLs are not content-versioned, so a long immutable lifetime
  // would pin a stale UI after a deploy; 300s keeps a session's repeat
  // navigations off the network (the ~150-request first-load spike) while
  // (no stale-while-revalidate: static URLs carry no version yet, so an old script must not outlive a deploy by more than the 5-minute window) refreshes
  // it in the background. HTML is never cached: it must pick up a new deploy.
  const STATIC_CACHE_CONTROL = "private, max-age=300";
  function withStaticCache(response) {
    const type = response.headers.get("content-type") || "";
    if (!response.ok) return response;
    const headers = new Headers(response.headers);
    if (type.includes("text/html")) {
      // Say no-cache explicitly: the assets default (max-age=0, must-revalidate)
      // is close, but a few mobile browsers round it down to heuristic caching,
      // and index.html is the file that pins which asset version a tab runs.
      // no-cache keeps storing + ETag revalidation, it just removes the guess.
      headers.set("cache-control", "no-cache");
    } else {
      headers.set("cache-control", STATIC_CACHE_CONTROL);
    }
    return new Response(response.body, {
      status: response.status, statusText: response.statusText, headers,
    });
  }

  async function route(request, env) {
    const url = new URL(request.url);
    const requestId = requestIdFor(request);
    // Transport only: the single voice-RPC path, POST, and only when the host
    // already attached its service proof. Authorization stays with the Worker,
    // which checks that signature against its own secret.
    if (request.method === "POST" && url.pathname === VOICE_RPC_PATH &&
        request.headers.has("x-padiem-service-proof")) {
      if (!env.CHAT_WORKER || typeof env.CHAT_WORKER.fetch !== "function") {
        return requestFailure(request, 503, "voice_rpc_unbound", requestId);
      }
      try {
        return await env.CHAT_WORKER.fetch(request);
      } catch {
        return requestFailure(request, 502, "voice_rpc_transport_failed", requestId);
      }
    }
    // #10112: when the server-owned front switch is enabled, only these three
    // enrollment paths go straight to the Chat Worker; every other path keeps
    // the existing origin proxy. The Worker applies its own session and
    // enrollment checks unchanged.
    if (String(env[ENROLLMENT_WORKER_SWITCH] || "").trim() === "enabled" &&
        ENROLLMENT_WORKER_PATHS.has(url.pathname)) {
      if (!env.CHAT_WORKER || typeof env.CHAT_WORKER.fetch !== "function") {
        return requestFailure(request, 503, "enrollment_worker_unbound", requestId);
      }
      try {
        return await env.CHAT_WORKER.fetch(request);
      } catch {
        return requestFailure(request, 502, "enrollment_worker_transport_failed", requestId);
      }
    }
    // MCP OAuth endpoints and metadata are dynamic, no-store responses. Keep
    // them out of the static asset/cache branch and give them the API-read
    // budget (DB + redirect work) instead of the generic proxy deadline.
    const oauthRequest = url.pathname.startsWith("/oauth/") ||
      url.pathname.startsWith("/.well-known/oauth-");
    const staticPath = (request.method === "GET" || request.method === "HEAD") && !oauthRequest;
    if (staticPath && env.ASSETS && (url.pathname === "/" || /^\/[^/]+\.(?:js|css|png|jpg|jpeg|svg|ico|webp|woff2?)$/i.test(url.pathname) || url.pathname.startsWith("/static/"))) {
      const asset = await env.ASSETS.fetch(request);
      if (asset.status !== 404) return withStaticCache(asset);
    }
    const origin = originEnv(env);
    const target = new URL(url.pathname + url.search, origin);
    const isWrite = !READ_METHODS.has(request.method);
    const canonicalWrites = String(env.COM2_CANONICAL || "off").trim().toLowerCase() === "writes";
    // App AI needs time for a completed model response; records stay on COM2.
    const appsAI = request.method === "POST" && url.pathname === "/api/apps/ai";
    // #9374: the BookAI key-login checks carry a persona key, so they stay on COM2 exactly like
    // records: a refused connection answers 503 and never reaches the old Cloudflare backup.
    const bookAIRecords = url.pathname === "/api/bookai/records" || url.pathname.startsWith("/api/bookai/persona-key/");
    const accountDelete = request.method === "POST" && new Set([
      "/api/account/delete", "/api/account/shared-delete", "/api/bookai/account/shared-delete",
    ]).has(url.pathname);
    const authCallback = READ_METHODS.has(request.method) && url.pathname === "/auth/shared/callback";
    // The login renewal does the same host work, and its answer carries a one-time cookie.
    const authWrite = !READ_METHODS.has(request.method) && (
      url.pathname.startsWith("/api/auth/") || url.pathname === "/auth/shared/refresh");
    const voiceSttWrite = !READ_METHODS.has(request.method) &&
      (url.pathname === "/api/voice/live-token" || url.pathname === "/api/voice/transcribe");
    const fileUpload = (request.method === "PATCH" || request.method === "POST") &&
      FILE_UPLOAD_PATHS.some((path) => path.test(url.pathname));
    const uploadWrite = fileUpload ||
      /multipart\/form-data/i.test(request.headers.get("content-type") || "");
    const upstreamTimeout = numeric(env.UPSTREAM_TIMEOUT_MS, DEFAULT_TIMEOUT_MS);
    const healthProbe = url.pathname === "/health" && (request.method === "GET" || request.method === "HEAD");
    const streaming = /text\/event-stream/i.test(request.headers.get("accept") || "") ||
      (request.headers.get("upgrade") || "").toLowerCase() === "websocket";
    const apiRead = !isWrite && url.pathname.startsWith("/api/") && !streaming;
    // #6460 4-2 / #6735: the orchestration answer is one buffered JSON document,
    // so this deadline is the WHOLE request — the model pipeline behind it can
    // legitimately run past the generic write window (measured 504 at ~13.5s and
    // 11.2s worst case on 2026-11-03). The default is the CTO's 60s ceiling; a
    // configured ORCHESTRATION_TIMEOUT_MS still wins.
    const answerRequest = request.method === "POST" && ANSWER_GENERATION_PATHS.has(url.pathname);
    // An alias address (/api/mcp/<alias>, one lowercase word) is the same MCP
    // endpoint and keeps the same MCP budget, not the generic proxy deadline.
    const mcpRequest = request.method === "POST" &&
      (url.pathname === "/api/mcp" || /^\/api\/mcp\/[a-z0-9-]{1,32}$/.test(url.pathname));
    const timeoutMs = oauthRequest
      ? numeric(env.API_READ_TIMEOUT_MS, DEFAULT_API_READ_TIMEOUT_MS)
      : answerRequest
      ? numeric(env.ORCHESTRATION_TIMEOUT_MS, DEFAULT_ORCHESTRATION_TIMEOUT_MS)
      : mcpRequest
      ? numeric(env.MCP_TIMEOUT_MS, DEFAULT_MCP_TIMEOUT_MS)
      : appsAI
      ? numeric(env.APPS_AI_TIMEOUT_MS, 65000)
      // Deletion includes bounded cleanup and shared-login preparation/finalization.
      : accountDelete ? 60000
      : apiRead ? numeric(env.API_READ_TIMEOUT_MS, DEFAULT_API_READ_TIMEOUT_MS)
      : authCallback ? numeric(env.AUTH_CALLBACK_TIMEOUT_MS, DEFAULT_AUTH_CALLBACK_TIMEOUT_MS)
      : fileUpload ? numeric(env.TUS_UPLOAD_TIMEOUT_MS, DEFAULT_TUS_TIMEOUT_MS)
      : authWrite ? numeric(env.AUTH_WRITE_TIMEOUT_MS, DEFAULT_AUTH_WRITE_TIMEOUT_MS)
      : voiceSttWrite ? numeric(env.VOICE_STT_WRITE_TIMEOUT_MS, DEFAULT_VOICE_STT_WRITE_TIMEOUT_MS)
        : upstreamTimeout;
    // 답변 시간 예산: Chat derives the remaining Engine budget from this value. Only an
    // answer request carries it; ordinary writes keep their existing wire shape.
    const answerBudgetMs = answerRequest ? timeoutMs : null;
    // #9705 stage 3: only a refused connection (the request never reached
    // COM2) may be re-sent, and only for the classes below. Answer
    // generation, app AI, book-AI records, account deletion, uploads (tus
    // and multipart), MCP tool calls, auth/voice/OAuth writes, DELETE,
    // OPTIONS and streaming stay single-shot; GET/HEAD and small-bodied
    // POST/PUT/PATCH outside those classes may wait out a restart.
    const refusedRetryable = !streaming && !answerRequest && !appsAI && !bookAIRecords &&
      !accountDelete && !uploadWrite && !authWrite && !voiceSttWrite && !mcpRequest &&
      !(oauthRequest && isWrite) &&
      (request.method === "GET" || request.method === "HEAD" ||
        request.method === "POST" || request.method === "PUT" || request.method === "PATCH");

    if (isWrite) {
      const started = now();
      const response = await forward(request, target, env, timeoutMs, { requestId, answerBudgetMs, retryable: refusedRetryable });
      if (answerRequest) {
        // One line per answer request: path, status, time to first byte, total time.
        // Never the body, never cookies, never identity.
        if (response instanceof Response) {
          const ttfb = Math.round(now() - started);
          const headers = new Headers(response.headers);
          headers.set("x-padiem-orchestration-ttfb-ms", String(ttfb));
          // 답변 시간 예산: an edge-generated error page carries no request id; keep the
          // one the front sent upstream so the browser can report the turn.
          if (!headers.has("x-request-id")) headers.set("x-request-id", requestId);
          // #6742: an NDJSON answer streams through untouched. The deadline above
          // covered the first byte only — it was cleared when the headers arrived.
          if ((response.headers.get("content-type") || "").toLowerCase().includes("application/x-ndjson")) {
            headers.set("cache-control", "no-store");
          }
          const timed = new Response(response.body, {
            status: response.status, statusText: response.statusText, headers,
          });
          return withOrchestrationTotal(timed, started, response.status, url.pathname);
        }
        console.log(`orchestration_timing path=${url.pathname} status=upstream_${response.description ?? String(response)} ttfb_ms=${Math.round(now() - started)} total_ms=${Math.round(now() - started)}`);
      }
      if (response === SIGNING_FAILED) return maintenanceResponse("write_refused", requestId);
      if (response === TIMED_OUT) return requestFailure(request, 504, "upstream_timeout", requestId);
      if (response === TRANSPORT_FAILED) return requestFailure(request, 502, "upstream_transport_failed", requestId);
      if (response !== CONNECTION_REFUSED) return response;
      markFailure(origin.toString());
      // An answer is never handed to a second upstream: a refused connection could
      // have arrived after the model already started, and re-sending would run the
      // same question twice. Report it instead; the client decides.
      if (answerRequest) return requestFailure(request, 503, "upstream_refused", requestId);
      if (canonicalWrites || appsAI || bookAIRecords || accountDelete) return maintenanceResponse("write_com2_canonical_refused", requestId);
      return fallback(request, env, true, requestId);
    }

    const healthTtlMs = numeric(env.HEALTH_TTL_MS, DEFAULT_HEALTH_TTL_MS);
    if (healthy(origin.toString(), healthTtlMs)) {
      const response = await forward(request, target, env, timeoutMs, { requestId, retryable: refusedRetryable });
      if (response === SIGNING_FAILED) return maintenanceResponse("read_fallback_static", requestId);
      if (healthProbe) {
        if (response !== TIMED_OUT && response !== CONNECTION_REFUSED &&
            response !== TRANSPORT_FAILED && response.status >= 200 && response.status < 300) return response;
        markFailure(origin.toString());
      } else {
        if (response === TIMED_OUT) return requestFailure(request, 504, "upstream_timeout", requestId);
        if (response === TRANSPORT_FAILED) return requestFailure(request, 502, "upstream_transport_failed", requestId);
        if (response !== CONNECTION_REFUSED) return response;
        markFailure(origin.toString());
      }
    }
    if (bookAIRecords) return maintenanceResponse("bookai_records_com2_unavailable", requestId);
    return fallback(request, env, false, requestId);
  };

  // One exit: every front answer — proxied, static, maintenance or error —
  // carries the same security header set (see withSecurityHeaders).
  return async function handle(request, env) {
    return withSecurityHeaders(await route(request, env));
  };
}

const handler = createFront();

export default {
  fetch(request, env) {
    return handler(request, env);
  },
};
