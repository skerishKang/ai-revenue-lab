// BookAI AI ask transport: one signed COM2 Chat request, path-bound.
// The caller selects the subject (verified member, verified AI-customer key
// session, or the fixed guest subject). No model or provider is chosen here;
// Chat resolves the account grade and B14 registry route.
import {com2SignedHeaders} from './com2-hmac.mjs';

export const BOOKAI_ASK_URL = 'https://chat.padiem.net/api/bookai/ask';
export const BOOKAI_ASK_PATH = '/api/bookai/ask';
export const BOOKAI_ASK_GUEST_SUBJECT = 'sub_bookai_ask_guest';
const TRANSPORT = 'com2_p01';
const MAX_STREAM_PROBE_BYTES = 64 * 1024; // tier-limit-keep: 3 bounded JSON probe when a stream refusal arrives

function failed(code, status) {
  return {status, transport: TRANSPORT, payload: {ok: false, error: {code, retryable: status >= 500}}};
}

async function signedRequest(env, subject, body, accept, signal) {
  const secret = env?.BOOKAI_COM2_SYNC_SECRET;
  if (typeof secret !== 'string' || !secret) return null;
  const signed = await com2SignedHeaders({
    method: 'POST', path: BOOKAI_ASK_PATH, timestamp: Math.floor(Date.now() / 1000),
    subject, body, secret
  });
  return new Request(BOOKAI_ASK_URL, {
    method: 'POST', redirect: 'manual', signal, body,
    headers: {...signed, 'content-type': 'application/json', accept}
  });
}

function timeoutController(timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  return {controller, clear: () => clearTimeout(timer)};
}

export async function askBookAI({env, subject, body, timeoutMs = 60000}) { // tier-limit-keep: 3 bounded Chat wait, same as old AI hop
  let text;
  try { text = JSON.stringify(body); }
  catch { return failed('invalid_request', 400); }
  const {controller, clear} = timeoutController(timeoutMs);
  try {
    const request = await signedRequest(env, subject, text, 'application/json', controller.signal);
    if (!request) return failed('com2_ai_credential_unavailable', 503);
    const response = await fetch(request);
    const timing = response.headers.get('server-timing') || '';
    if (response.status >= 300 && response.status < 400) return failed('upstream_redirect_rejected', 502);
    let payload;
    try { payload = await response.json(); }
    catch {
      return failed(response.ok ? 'com2_ai_invalid_response' : 'com2_ai_execution_failed',
        response.status >= 400 && response.status <= 599 ? response.status : 502);
    }
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      return failed(response.ok ? 'com2_ai_invalid_response' : 'com2_ai_execution_failed', response.status);
    }
    if (response.status >= 200 && response.status < 300 && (payload.ok !== true || typeof payload.answer !== 'string')) {
      return failed('com2_ai_invalid_response', 502);
    }
    return {status: response.status, transport: TRANSPORT, payload, timing};
  } catch (error) {
    if (error?.name === 'AbortError' || controller.signal.aborted) return failed('com2_ai_timeout', 504);
    return failed('com2_ai_request_failed', 502);
  } finally { clear(); }
}

// Optional streaming probe. Chat answers either NDJSON frames or an ordinary
// JSON envelope; the caller keeps the same one-shot fallback as before.
export async function askBookAIStream({env, subject, body, timeoutMs = 60000}) { // tier-limit-keep: 3 bounded Chat stream wait
  let text;
  try { text = JSON.stringify(body); }
  catch { return {...failed('invalid_request', 400), stream: false, transportFailure: true}; }
  const {controller, clear} = timeoutController(timeoutMs);
  let response;
  try {
    const request = await signedRequest(env, subject, text, 'application/x-ndjson', controller.signal);
    if (!request) {
      clear();
      return {...failed('com2_ai_credential_unavailable', 503), stream: false, transportFailure: true};
    }
    response = await fetch(request);
  } catch {
    const aborted = controller.signal.aborted;
    clear();
    return {...failed(aborted ? 'com2_ai_timeout' : 'com2_ai_request_failed', aborted ? 504 : 502),
      stream: false, transportFailure: true};
  }
  if (response.status >= 300 && response.status < 400) {
    clear();
    return {...failed('upstream_redirect_rejected', 502), stream: false, transportFailure: true};
  }
  const timing = response.headers.get('server-timing') || '';
  const contentType = String(response.headers.get('content-type') || '').split(';', 1)[0].trim().toLowerCase();
  if (response.status === 200 && contentType === 'application/x-ndjson') {
    return {
      stream: true, status: response.status, transport: TRANSPORT, response, timing,
      cleanup() { clear(); }
    };
  }
  let parsed = null;
  try {
    const raw = await response.text();
    if (raw.length <= MAX_STREAM_PROBE_BYTES) { try { parsed = JSON.parse(raw); } catch { parsed = null; } }
  } catch { parsed = null; }
  clear();
  return {
    stream: false, status: response.status, transport: TRANSPORT, timing,
    payload: parsed || {ok: false, error: {code: response.ok ? 'com2_ai_invalid_response' : 'com2_ai_execution_failed', retryable: false}},
    transportFailure: false
  };
}
export function upstreamErrorCode(payload, fallback = 'com2_ai_execution_failed') {
  const value = typeof payload?.error === 'string' ? payload.error : payload?.error?.code;
  return typeof value === 'string' && /^[A-Za-z0-9_.:-]{1,96}$/.test(value) ? value : fallback;
}
