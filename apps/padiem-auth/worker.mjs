import { AuthState } from './state.mjs';
import { signStateRpc } from './state-rpc.mjs';
import { verifyGoogleIdToken } from './google-id-token.mjs';
import { issueAccessToken } from './access-token.mjs';
import { emailAssertionField } from './email-assertion.mjs';
import { verifyClientAssertion } from './client-assertion.mjs';
import { profileClaimAllowlist, verifiedProfile, verifiedIssuedProfile } from './profile-claims.mjs';
import { AUTH_SKIN_ASSET_PREFIX, authSkinAsset, brandLoginPage, brandSignupCompletePage, brandSignupPage, brandUnderagePage, brandAgeConfirmPage, brandAgeNoticePage, AGE_CONFIRM_TEXT, AGE_CONFIRM_PLAIN_CSS, CHAT_GLASS_TOKENS, padiemAccountLine, resolveBrand, resolveLang, resolveTheme, AUTH_LANGS, displayLang, normalizeLang, resolveRequestLang } from './skin.mjs';
import { privacyPage, termsPage } from './shared-docs.mjs';
import { PLAIN_SIGNUP_COMPLETE_CSS, SIGNUP_RESEND_CSS, signupCompleteBody, signupCompleteRefresh, signupCompleteText } from './signup-complete.mjs';
import { addRecoveryLink, emailRecoveryEnabled as recoverySwitch, recoveryBody, recoveryPage, recoveryStrings, validRecoveryEmail, validRecoveryToken } from './email-recovery.mjs';
import { EMAIL_CONFIRMATION_TTL_SECONDS, confirmationPage, confirmationStrings, confirmationTokenDigest, emailConfirmationRedirectFor, validConfirmationDigest, validConfirmationToken } from './email-confirmation.mjs';
import { accountProposal, accountProvisioningMode, logProvisioningShadow, plainRpc, registerAccountProposal } from './account-provisioning.mjs';
import { currentPitrBookmark, restoreConfirmationAdoption, schedulePitrRestore, validConfirmationRunId, validPitrBookmark } from './pitr-backup.mjs';

const ORIGIN = 'https://auth.padiem.net';
const CALLBACK = `${ORIGIN}/oauth/google/callback`;
const encoder = new TextEncoder();
const opaque = /^[A-Za-z0-9_-]{43}$/;
const validClient = /^[A-Za-z0-9_-]+$/;
const cookie = '__Host-padiem-auth-state';
const langCookie = '__Host-padiem-auth-lang';
const LANG_COOKIE_LIFETIME = 31536000;
const langCookieHeader = (lang) => `${langCookie}=${lang}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=${LANG_COOKIE_LIFETIME}`;
const b64 = (a) => btoa(String.fromCharCode(...a)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
const un64 = (s) => Uint8Array.from(atob(s.replaceAll('-', '+').replaceAll('_', '/').padEnd(Math.ceil(s.length / 4) * 4, '=')), c => c.charCodeAt(0));
const random = () => b64(crypto.getRandomValues(new Uint8Array(32)));
const digest = async (s) => b64(new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(s))));
const digestHex = async (s) => [...new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(s)))].map(x => x.toString(16).padStart(2, '0')).join('');
// The address text exactly as cf-connecting-ip carries it: dotted IPv4 or
// a colon-hex IPv6. Anything else is refused before it reaches storage.
export function isAddressText(value) {
  if (typeof value !== 'string' || value.length < 2 || value.length > 45) return false;
  const v4 = value.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (v4) return v4.slice(1).every(part => (part === '0' || !part.startsWith('0')) && Number(part) <= 255);
  return value.includes(':') && /^[0-9a-f:]+$/.test(value) && !value.includes(':::') && (value.match(/::/g) || []).length <= 1 &&
    value.split(':').every(group => group.length <= 4);
}
export async function identityFingerprint(key, subject) {
  if (!key || key.algorithm?.name !== 'HMAC') throw new Error('identity key unavailable');
  return b64(new Uint8Array(await crypto.subtle.sign('HMAC', key, encoder.encode(`padiem-auth:google:v1\0${subject}`))));
}
export async function googleProductUserId(subject) {
  if (typeof subject !== 'string' || !/^[\x21-\x7e]{1,255}$/.test(subject)) throw new Error('invalid google subject');
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(`google:${subject}`)));
  return 'usr_' + [...hash].map(x => x.toString(16).padStart(2, '0')).join('').slice(0, 32);
}
// Separate HMAC domain so a password-account fingerprint can never collide
// with a Google-account fingerprint under the same identity key.
export async function passwordIdentityFingerprint(key, subject) {
  if (!key || key.algorithm?.name !== 'HMAC') throw new Error('identity key unavailable');
  const normalized = String(subject ?? '').trim().toLowerCase();
  return b64(new Uint8Array(await crypto.subtle.sign('HMAC', key, encoder.encode(`padiem-auth:password:v1\0${normalized}`))));
}
const epoch = () => Math.floor(Date.now() / 1000);
const headers = { 'cache-control': 'no-store', 'x-content-type-options': 'nosniff' };
const json = (status, value) => new Response(JSON.stringify(value), { status, headers: { ...headers, 'content-type': 'application/json' } });

const SAFE_REQUEST_ID = /^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$/;
// #7551: the Chat password credential's creation time (ISO 8601).
const CREDENTIAL_EPOCH = /^[0-9][0-9T:.+\-Z]{9,39}$/;

function finishTokenTiming(response, timing, clientId) {
  if (!timing || clientId !== 'b62') return response;
  const values = {
    auth_client: timing.clientAuthMs || 0,
    auth_code: timing.codeExchangeMs || 0,
    auth_sign: timing.tokenSignMs || 0,
    auth_total: performance.now() - timing.started,
  };
  const serverTiming = Object.entries(values)
    .map(([name, duration]) => `${name};dur=${Math.max(0, duration).toFixed(2)}`)
    .join(', ');
  response.headers.set('server-timing', serverTiming);
  if (timing.requestId) {
    console.log(JSON.stringify({
      auth_stage: 'token_timing',
      request_id: timing.requestId,
      body_parse_ms: Number(timing.bodyParseMs.toFixed(2)),
      client_auth_ms: Number(values.auth_client.toFixed(2)),
      code_exchange_ms: Number(values.auth_code.toFixed(2)),
      token_sign_ms: Number(values.auth_sign.toFixed(2)),
      total_ms: Number(values.auth_total.toFixed(2)),
    }));
  }
  return response;
}

const redirect = (location, extra = {}) => new Response(null, { status: 302, headers: { ...headers, location, ...extra } });
const split = (token) => {
  if (typeof token !== 'string') return null;
  const parts = token.split('.');
  return parts.length === 2 && parts.every(x => opaque.test(x)) ? parts : null;
};
const cookieNamed = (request, name) => {
  const prefix = `${name}=`;
  const matches = (request.headers.get('cookie') || '').split(';').map(x => x.trim()).filter(x => x.startsWith(prefix));
  return matches.length === 1 ? matches[0].slice(prefix.length) : '';
};
const cookieValue = (request) => cookieNamed(request, cookie);
const cookieHeader = (value, maxAge) => `${cookie}=${value}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=${maxAge}`;
function one(params, name) {
  const values = params.getAll(name);
  return values.length === 1 ? values[0] : '';
}

// Selected language for one request. `text` is the language actually painted
// (only ko/en translations exist in stage 1; other allowed locales paint en).
// `carry` marks a language already chosen or persisted by the flow, so links
// and forms keep it; legacy Accept-Language ko/en responses stay byte-identical.
function requestLanguage(request, url) {
  const selected = resolveRequestLang({
    query: url.searchParams.get('lang') ?? '',
    cookie: cookieNamed(request, langCookie),
    acceptLanguage: request.headers.get('accept-language'),
  });
  const modern = selected.source !== 'header' || (selected.locale !== 'ko' && selected.locale !== 'en');
  return {
    locale: selected.locale,
    text: displayLang(selected.locale),
    source: selected.source,
    carry: selected.source === 'query' || selected.source === 'cookie',
    saveCookie: selected.source === 'query',
    modern,
  };
}
function storedLanguage(language, stored) {
  // A valid ?lang or language cookie for this request already wins over a
  // language saved earlier in the flow.
  if (language.source === 'query' || language.source === 'cookie') return language;
  const locale = normalizeLang(stored);
  if (!locale) return language;
  return { ...language, locale, text: displayLang(locale), source: 'flow', carry: true, modern: true };
}
function carryLang(href, language) {
  if (!language?.carry) return href;
  const hashIndex = href.indexOf('#');
  const base = hashIndex >= 0 ? href.slice(0, hashIndex) : href;
  const hash = hashIndex >= 0 ? href.slice(hashIndex) : '';
  if (/[?&]lang=/.test(base)) return href;
  return `${base}${base.includes('?') ? '&' : '?'}lang=${encodeURIComponent(language.locale)}${hash}`;
}
function langSuffix(language) {
  return language?.carry ? `?lang=${encodeURIComponent(language.locale)}` : '';
}
function withLanguageCookie(response, language) {
  if (!language?.saveCookie) return response;
  const headers = new Headers(response.headers);
  headers.append('set-cookie', langCookieHeader(language.locale));
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}
const defaultLanguage = Object.freeze({ locale: 'ko', text: 'ko', source: 'header', carry: false, saveCookie: false, modern: false });
function asLanguage(value) {
  if (value && typeof value === 'object') return value;
  const locale = normalizeLang(value) || 'ko';
  return { locale, text: displayLang(locale), source: 'header', carry: false, saveCookie: false, modern: true };
}

async function diagnosed(stage, operation) {
    try { return await operation(); }
    catch (error) {
      // Keep only the stage and status; exception text may contain sensitive data.
      console.error(JSON.stringify({ auth_stage: stage, status: 503 }));
      throw error;
    }
}

// #9455: bound the identity-authority RPC so a call that never answers cannot
// hold the gate open, and name its failure class without a message or value.
const IDENTITY_RPC_TIMEOUT_MS = 5000; // tier-limit-keep: 3 the identity call must answer inside the login budget
function identityRpcTimeoutMs(env) {
  const configured = Number(env?.PADIEM_AUTH_IDENTITY_RPC_TIMEOUT_MS);
  return Number.isFinite(configured) && configured >= 10 ? configured : IDENTITY_RPC_TIMEOUT_MS;
}
export function withIdentityRpcTimeout(promise, ms = IDENTITY_RPC_TIMEOUT_MS) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(Object.assign(new Error('identity_rpc_timeout'), { name: 'IdentityRpcTimeout' })), ms);
  });
  // The losing branch must never surface as an unhandled rejection.
  promise.catch(() => {});
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

// #7542: one countable line per account check — whether the identity authority
// was asked for this sign-in, and how it answered. Only the client id, the
// sign-in method and closed words travel; never a fingerprint, subject, user id
// or account id. It changes nothing about the sign-in itself.
//   skipped_known  the person was already known here and the authority was not asked
//   called         the authority was asked and its answer was accepted
//   rejected       the authority was asked and refused, or answered in another shape
//   failed         the authority could not be reached
function logAccountCheck(productId, provider, known, outcome) {
  const product = typeof productId === 'string' && /^[a-z0-9-]{1,40}$/.test(productId) ? productId : 'other';
  const method = provider === 'password' ? 'password' : 'google';
  console.log(JSON.stringify({ auth_stage: 'identity_account_check', product, method, known: Boolean(known), outcome }));
}

async function verifyAccountDeletionRpc(request, secret, current) {
  if (typeof secret !== 'string' || secret.length < 32) return null;
  const path = new URL(request.url).pathname;
  const atText = request.headers.get('x-padiem-service-at') || '';
  const serviceId = request.headers.get('x-padiem-service-id') || '';
  const presented = request.headers.get('x-padiem-service-proof') || '';
  if (!new Set(['/internal/account-delete/prepare', '/internal/account-delete/complete', '/internal/account-delete/abort', '/internal/account-sessions/revoke', '/internal/email-confirmation/persona-key']).has(path) ||
      request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json' ||
      !/^(0|[1-9][0-9]{0,10})$/.test(atText) ||
      !/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(serviceId) ||
      !/^v2=[a-f0-9]{64}$/.test(presented)) return null;
  const at = Number(atText);
  if (!Number.isSafeInteger(at) || Math.abs(current - at) > 300) return null;
  const length = Number(request.headers.get('content-length') || '0');
  if (length > 512) return null;
  const body = new Uint8Array(await request.arrayBuffer());
  if (!body.length || body.length > 512 || (length && length !== body.length)) return null;
  const signed = new Uint8Array([
    ...encoder.encode('v2\nPOST\n'),
    ...encoder.encode(path),
    10,
    ...encoder.encode(atText),
    10,
    ...encoder.encode(serviceId),
    10,
    ...body,
  ]);
  const key = await crypto.subtle.importKey('raw', encoder.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const mac = [...new Uint8Array(await crypto.subtle.sign('HMAC', key, signed))].map(x => x.toString(16).padStart(2, '0')).join('');
  const expected = 'v2=' + mac;
  if (presented.length !== expected.length) return null;
  let mismatch = 0;
  for (let i = 0; i < expected.length; i++) mismatch |= expected.charCodeAt(i) ^ presented.charCodeAt(i);
  if (mismatch) return null;
  let payload;
  try { payload = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(body)); } catch { return null; }
  return { serviceId, payload, at };
}

// padiem-auth is the CALLER here: the email signup/login forms prove the
// credential against Chat's internal password routes with the same v2 service
// proof envelope the account-delete receiver verifies (fresh UUID bound into
// the signature, ±300s clock window, ≤512-byte body).
async function passwordRpcHeaders(secret, path, body, current = epoch()) {
  const at = String(current);
  const serviceId = crypto.randomUUID();
  const key = await crypto.subtle.importKey('raw', encoder.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const signed = new Uint8Array([
    ...encoder.encode('v2\nPOST\n'),
    ...encoder.encode(path),
    10,
    ...encoder.encode(at),
    10,
    ...encoder.encode(serviceId),
    10,
    ...body,
  ]);
  const mac = [...new Uint8Array(await crypto.subtle.sign('HMAC', key, signed))].map(x => x.toString(16).padStart(2, '0')).join('');
  return { 'content-type': 'application/json', 'x-padiem-service-at': at, 'x-padiem-service-id': serviceId, 'x-padiem-service-proof': `v2=${mac}` };
}

async function recoveryRpc({ secret, origin, fetcher = fetch, now = epoch() }, action, payload) {
  if (typeof secret !== 'string' || secret.length < 32 || typeof origin !== 'string' || !/^https:\/\/[^/]+\/?$/.test(origin)) throw new Error('recovery_rpc_unavailable');
  const path = `/internal/password-recovery/${action}`;
  const body = encoder.encode(JSON.stringify(payload));
  if (body.length > 4096) throw new Error('recovery_rpc_body_too_large');
  return fetcher(origin.replace(/\/+$/, '') + path, {
    method: 'POST', redirect: 'manual', body,
    headers: await passwordRpcHeaders(secret, path, body, now),
  });
}

const esc = (value) => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
// #9504: the brandless screens (unknown client, notices, errors) paint the
// same Chat glass surface as the b62 skin, from the same shared tokens. The
// class names and the HTML structure are unchanged; only the paint moved.
const pageStyle = `:root{${CHAT_GLASS_TOKENS}}
*{box-sizing:border-box}html,body{min-height:100%}body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;background-color:var(--bg);background-image:var(--stage);background-attachment:fixed;color:var(--text);font-family:var(--ui);-webkit-font-smoothing:antialiased}button,input{font:inherit}button,a,input{-webkit-tap-highlight-color:transparent}:focus-visible{outline:2px solid var(--primary-focus);outline-offset:3px}main{width:100%;max-width:400px;margin:24px;padding:24px;border:1px solid var(--panel-border);border-radius:18px;background:var(--panel-bg);color:var(--text);box-shadow:var(--panel-shadow);backdrop-filter:var(--panel-blur);-webkit-backdrop-filter:var(--panel-blur)}h1{font-size:25px;margin:0 0 20px;text-align:center;letter-spacing:-.02em;font-weight:700;font-family:var(--ui)}.btn{display:flex;align-items:center;justify-content:center;gap:9px;min-height:44px;width:100%;padding:0 16px;border-radius:12px;border:1px solid transparent;background:var(--google-fill);font-family:var(--ui);font-size:15px;font-weight:650;text-align:center;text-decoration:none;color:var(--text);cursor:pointer}.btn .g-logo{flex:0 0 auto;width:18px;height:18px}.btn+.btn{margin-top:10px}.btn-primary{background:var(--primary-bg);border-color:var(--primary-border);color:var(--primary-ink)}.btn-primary:hover{background:var(--primary-hover-bg)}.divider{display:flex;align-items:center;gap:12px;margin:20px 0 4px;color:var(--muted);font-size:12px}.divider::before,.divider::after{content:'';flex:1;height:1px;background:var(--veil-line)}form{margin:0}form .btn-primary{margin-top:14px}label{display:block;font-size:12px;font-weight:600;letter-spacing:0;margin:12px 0 4px;color:var(--muted)}input{width:100%;padding:11px;border:1px solid var(--input-border);border-radius:12px;font-size:15px;color:var(--text);background:var(--input-fill)}input::placeholder{color:var(--placeholder-ink);opacity:1}input:focus{outline:none;border-color:var(--primary-focus);box-shadow:0 0 0 3px var(--focus-ring)}.message{margin:0 0 12px;padding:10px 12px;border:1px solid var(--error-edge);border-radius:12px;background:var(--error-canvas);color:var(--error-ink);font-size:14px}.link{display:block;margin-top:16px;text-align:center;font-size:13px;color:var(--primary-bg);text-decoration:none}.padiem-account-line{margin:18px 0 0;text-align:center;font-size:11px;letter-spacing:.04em;line-height:1.6;color:var(--muted);word-break:keep-all}@media (max-width:680px){body{align-items:flex-start}main{margin:16px 12px;max-width:none}}.padiem-check{display:flex;gap:10px;align-items:flex-start;margin:14px 0 0;font-size:13px;line-height:1.5;cursor:pointer;color:var(--text)}.padiem-check input{flex:0 0 auto;width:18px;height:18px;margin:2px 0 0;padding:0;accent-color:var(--primary-bg)}.padiem-under14{display:block;width:100%;border:0;background:none;padding:0;margin:12px 0 0;min-height:44px;font-size:13px;color:var(--muted);text-decoration:underline;text-underline-offset:4px;cursor:pointer}.btn-primary:disabled{opacity:.55;cursor:not-allowed}.padiem-doc-links{display:flex;justify-content:center;gap:10px;margin:16px 0 0;font-size:12px;color:var(--muted)}.padiem-notice{margin:0 0 8px;font-size:15px;line-height:1.7}`;
// #7818: brandless-screen strings for the age gate and the shared-doc links.
const AGE_TEXT = {
  ko: { confirm: "만 14세 이상입니다", required: "(필수)", under14: "만 14세 미만이에요", needCheck: "만 14세 이상 확인에 체크해 주세요.", notice: "PADIEM은 만 14세 이상부터 가입할 수 있어요.", back: "가입 화면으로 돌아가기", privacy: "개인정보처리방침", terms: "이용약관" },
  en: { confirm: "I am 14 or older", required: "(required)", under14: "I am under 14", needCheck: "Please confirm you are 14 or older.", notice: "You must be 14 or older to sign up for PADIEM.", back: "Back to sign up", privacy: "Privacy Policy", terms: "Terms of Service" },
};
const ageText = (lang) => AGE_TEXT[displayLang(lang)] || AGE_TEXT.en;
const docLinksPlain = (language) => {
  const t = ageText(language.locale);
  const suffix = langSuffix(language);
  return `<nav class="padiem-doc-links" aria-label="legal"><a href="/privacy${esc(suffix)}">${esc(t.privacy)}</a><span aria-hidden="true">·</span><a href="/terms${esc(suffix)}">${esc(t.terms)}</a></nav>`;
};
const page = (title, body, language = defaultLanguage, head = '') => {
  const l = asLanguage(language);
  return `<!doctype html><html lang="${l.text}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(title)}</title><meta name="referrer" content="no-referrer"><style>${pageStyle}</style>${head}</head><body><main>${body}${docLinksPlain(l)}<p class="padiem-account-line">${esc(padiemAccountLine(l.locale))}</p></main></body></html>`;
};
const PLAIN_TEXT = {
  ko: { loginTitle: '로그인', loginHeading: '이메일로 로그인', loginSubmit: '로그인', signupLink: '이메일로 회원가입', signupTitle: '회원가입', signupHeading: '이메일로 회원가입', signupSubmit: '회원가입', nameLabel: '이름(선택)', loginLink: '이메일로 로그인', emailLabel: '이메일', passwordLabel: '비밀번호', noticeTitle: '안내', noticeHeading: '안내', choiceTitle: '로그인', choiceHeading: 'PADIEM 로그인', google: 'Google 계정으로 계속', divider: '또는 이메일로', choiceSubmit: '이메일로 로그인', choiceSignup: '이메일로 회원가입' },
  en: { loginTitle: 'Sign in', loginHeading: 'Sign in with email', loginSubmit: 'Sign in', signupLink: 'Create an account with email', signupTitle: 'Create your account', signupHeading: 'Create your account', signupSubmit: 'Create account', nameLabel: 'Name (optional)', loginLink: 'Sign in with email', emailLabel: 'Email', passwordLabel: 'Password', noticeTitle: 'Notice', noticeHeading: 'Notice', choiceTitle: 'Sign in', choiceHeading: 'Sign in to PADIEM', google: 'Continue with Google', divider: 'or with email', choiceSubmit: 'Sign in with email', choiceSignup: 'Create an account with email' },
};
// Legacy Accept-Language-only en requests keep their frozen plain-screen bytes.
const LEGACY_EN_PLAIN = { loginTitle: '로그인', loginHeading: '이메일로 로그인', loginSubmit: '로그인', signupLink: '이메일로 회원가입', signupTitle: '회원가입', signupHeading: '이메일로 회원가입', signupSubmit: '회원가입', nameLabel: '이름(선택)', loginLink: '이메일로 로그인', emailLabel: '이메일', passwordLabel: '비밀번호', noticeTitle: '안내', noticeHeading: '안내', choiceTitle: '로그인', choiceHeading: 'PADIEM 로그인', google: 'Google 계정으로 계속', divider: '또는 이메일로', choiceSubmit: '이메일로 로그인', choiceSignup: '이메일로 회원가입' };
const plainText = (language) => {
  const base = PLAIN_TEXT[language.text] || PLAIN_TEXT.en;
  return !language.modern && language.text === 'en' ? { ...base, ...LEGACY_EN_PLAIN } : base;
};
const WORKER_ERRORS = {
  ko: {
    tooManyAttempts: '로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요.',
    attemptsExceeded: '시도 횟수가 초과되었습니다. 처음부터 다시 로그인해 주세요.',
    emailPasswordFormat: '이메일과 비밀번호 형식을 확인해 주세요.',
    emailPasswordMissing: '이메일 주소와 비밀번호를 입력해 주세요.',
    signupAccountExists: '이미 PADIEM 계정이 있는 이메일입니다. 로그인해 주세요.',
    loginAccountUnknown: '이 이메일의 PADIEM 계정을 확인할 수 없습니다. 처음 가입한 방법으로 로그인하거나 문의해 주세요.',
    accountDeletedSignup: '탈퇴한 계정입니다. 같은 이메일로 새로 가입해 주세요.',
    unavailable: '지금은 처리할 수 없습니다. 잠시 후 다시 시도해 주세요.',
    connectFailed: '로그인 서비스에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.',
    invalidCredentials: '이메일 또는 비밀번호가 올바르지 않습니다.',
    emailInUse: '이미 사용 중인 이메일입니다.',
    invalidInput: '입력 정보를 확인해 주세요.',
    deletedStart: '탈퇴한 계정입니다. 다시 시작하려면 새 계정으로 가입해 주세요.',
  },
  en: {
    tooManyAttempts: 'Too many sign-in attempts. Please try again shortly.',
    attemptsExceeded: 'Too many attempts. Please sign in again from the start.',
    emailPasswordFormat: 'Check your email and password format.',
    emailPasswordMissing: 'Enter your email address and password.',
    signupAccountExists: 'An account with this email already exists. Please sign in.',
    loginAccountUnknown: 'We could not confirm the PADIEM account for this email. Sign in the way you first signed up, or contact us.',
    accountDeletedSignup: 'This account has been closed. Please sign up again with the same email.',
    unavailable: 'This cannot be completed right now. Please try again shortly.',
    connectFailed: 'Cannot connect to the sign-in service. Please try again shortly.',
    invalidCredentials: 'Incorrect email or password.',
    emailInUse: 'This email is already in use.',
    invalidInput: 'Check the information you entered.',
    deletedStart: 'This account has been closed. Please sign up with a new account to start again.',
  },
};
const workerErrors = (language) => WORKER_ERRORS[language.text] || WORKER_ERRORS.en;
const emailFields = (message, t) => `${message ? `<p class="message">${esc(message)}</p>` : ''}<label for="email">${esc(t.emailLabel)}</label><input id="email" name="email" type="email" required maxlength="255" autocomplete="username"><label for="password">${esc(t.passwordLabel)}</label><input id="password" name="password" type="password" required maxlength="128" autocomplete="current-password">`;
const loginFormPage = (action, message, language = defaultLanguage, signupHref = '') => {
  const l = asLanguage(language), t = plainText(l);
  return page(t.loginTitle, `<h1>${esc(t.loginHeading)}</h1><form method="post" action="${esc(action)}">${emailFields(message, t)}<button class="btn btn-primary" type="submit">${esc(t.loginSubmit)}</button></form>${signupHref ? `<a class="link" href="${esc(signupHref)}">${esc(t.signupLink)}</a>` : ''}`, l);
};
const signupFormPage = (action, message, language = defaultLanguage, loginHref = '', carry = '', notice = '', signupHref = '') => {
  const l = asLanguage(language), t = plainText(l), a = ageText(l.locale);
  if (notice) return page(t.signupTitle, `<h1>${esc(t.signupHeading)}</h1><p class="padiem-notice" role="alert">${esc(notice)}</p>${signupHref ? `<a class="link" href="${esc(signupHref)}">${esc(a.back)}</a>` : ''}`, l);
  return page(t.signupTitle, `<h1>${esc(t.signupHeading)}</h1><form method="post" action="${esc(action)}">${carry ? `<input type="hidden" name="carry" value="${esc(carry)}">` : ''}${message ? `<p class="message">${esc(message)}</p>` : ''}<label for="name">${esc(t.nameLabel)}</label><input id="name" name="name" type="text" maxlength="160" autocomplete="name">${emailFields('', t)}<label class="padiem-check" for="ageConfirm"><input id="ageConfirm" name="age_confirm" value="yes" type="checkbox"><span>${esc(a.confirm)} <small>${esc(a.required)}</small></span></label><button id="signupSubmit" class="btn btn-primary" type="submit">${esc(t.signupSubmit)}</button><button class="padiem-under14" type="submit" name="under14" value="1">${esc(a.under14)}</button></form>${loginHref ? `<a class="link" href="${esc(loginHref)}">${esc(t.loginLink)}</a>` : ''}<script>(function(){var c=document.getElementById("ageConfirm"),b=document.getElementById("signupSubmit");if(!c||!b)return;var f=function(){b.disabled=!c.checked};c.addEventListener("change",f);f()})();</scr'+'ipt>}`, l);
};
// #7818: the 14-or-older confirmation gates every email signup. The
// browser disables the submit until the box is checked; the server refuses
// without it before any RPC, budget or account row is touched. Returns a
// re-rendered same-skin screen, or null when the confirmation is present.
// The posted brand/carry fields only pick the re-rendered skin and its back
// links; the carry values were already on the signup screen.
function signupAgeGateResponse({ form, language, action, render, variant = '', returnHref = '' }) {
  const l = asLanguage(language);
  const postedBrand = resolveBrand(one(form, 'brand'), variant);
  const postedTheme = resolveTheme(postedBrand, one(form, 'lt_theme'));
  let postedCarry = '';
  try {
    const q = new URLSearchParams(one(form, 'carry'));
    if (q.get('client_id') && q.get('redirect_uri')) {
      if (l.carry && !q.get('lang')) q.set('lang', l.locale);
      postedCarry = q.toString();
    }
  } catch { /* a forged carry only affects the refuser's own links */ }
  const loginHref = postedCarry ? carryLang('/login?' + postedCarry, l) : '';
  const signupHref = postedCarry ? carryLang('/signup?' + postedCarry, l) : '';
  if (one(form, 'under14') === '1') {
    return render(postedBrand
      ? brandUnderagePage({ brand: postedBrand, theme: postedTheme, lang: l.locale, signupHref })
      : signupFormPage(action, '', l, '', postedCarry, ageText(l.locale).notice, signupHref));
  }
  if (one(form, 'age_confirm') !== 'yes') {
    const s = postedBrand ? (postedBrand.strings[displayLang(l.locale)] || postedBrand.strings.ko) : ageText(l.locale);
    return render(postedBrand
      ? brandSignupPage({ brand: postedBrand, theme: postedTheme, lang: l.locale, formAction: action, loginHref, message: s.needCheck, carry: postedCarry, returnHref })
      : signupFormPage(action, s.needCheck, l, loginHref, postedCarry));
  }
  return null;
};
// The first screen of the service this sign-in belongs to, for the brands that
// show a way back. Only a redirect that is registered for this client yields an
// address, and only its origin is used; no request value names a destination.
function serviceHomeHref(brand, client, redirectUri) {
  if (brand?.returnLink !== true || !client?.redirect_uris?.includes(redirectUri)) return '';
  return `${new URL(redirectUri).origin}/`;
}
const messagePage = (message, language = defaultLanguage) => {
  const l = asLanguage(language), t = plainText(l);
  return page(t.noticeTitle, `<h1>${esc(t.noticeHeading)}</h1><p class="message" role="status">${esc(message)}</p>`, l);
};
const htmlPage = (status, body, extra = {}) => new Response(body, { status, headers: { ...headers, 'content-type': 'text/html; charset=utf-8', 'referrer-policy': 'no-referrer', ...extra } });
// #7679: the one screen an email signup lands on before returning to the
// service. A registered brand renders it inside its own skin.
const signupCompletePage = ({ brand, theme, lang, language, email, continueHref, mailNotice = false, resend = '', resendStatus = '' }) => {
  const l = language ? asLanguage(language) : asLanguage(lang);
  const locale = language ? l.locale : (lang || l.locale);
  const resendAction = carryLang('/signup/confirmation/resend', l);
  if (brand) return brandSignupCompletePage({ brand, theme, lang: locale, email, continueHref, mailNotice, resend, resendStatus, resendAction });
  const text = signupCompleteText(locale);
  const completeCss = `${PLAIN_SIGNUP_COMPLETE_CSS}${resend ? SIGNUP_RESEND_CSS : ''}`;
  return page(text.title, signupCompleteBody({ text, action: text.action, email, href: continueHref, buttonClass: 'btn btn-primary', mailNotice, resend, resendStatus, resendAction }), l, `${mailNotice ? '' : signupCompleteRefresh(continueHref)}<style>${completeCss}</style>`);
};
const loginChoicePage = (googleHref, formAction, signupHref, language = defaultLanguage) => {
  const l = asLanguage(language), t = plainText(l);
  return page(t.choiceTitle, `<h1>${esc(t.choiceHeading)}</h1><a class="btn" href="${esc(googleHref)}"><img class="g-logo" src="/assets/auth-skin/googleg-standard-color.svg" alt="" width="18" height="18">${esc(t.google)}</a><div class="divider"><span>${esc(t.divider)}</span></div><form method="post" action="${esc(formAction)}">${emailFields('', t)}<button class="btn btn-primary" type="submit">${esc(t.choiceSubmit)}</button></form><a class="link" href="${esc(signupHref)}">${esc(t.choiceSignup)}</a>`, l);
};
// Per-IP fixed-minute window for the email form POST. The window uses the
// replay-memory DO (claimAssertion): N slots per (ip, minute), each claimed at
// most once, so the check is durable and serialized without a new primitive.
// #7789 reuses the same frame for the signup hourly and recovery daily
// budgets; only the key prefix, window length and slot count differ.
async function allowWindowAttempt(stateFor, prefix, ip, now, windowSeconds, limit) {
  if (!ip) return true;
  const windowIndex = Math.floor(now / windowSeconds);
  const gate = stateFor('password-login-gate');
  for (let i = 0; i < limit; i++) {
    if (await gate.claimAssertion({ key: `${prefix}:${ip}:${windowIndex}:${i}`, expires: (windowIndex + 1) * windowSeconds, now })) return true;
  }
  return false;
}

async function allowPasswordAttempt(stateFor, ip, now, limit = 10) {
  return allowWindowAttempt(stateFor, 'password-login', ip, now, 60, limit);
}

// #7789: the audit limits. Day and hour windows are UTC-based like the
// recovery source digest, so a blocked address is unlocked when its window
// rolls over, without operator action.
const LOGIN_FAILURE_DAILY = 50, SIGNUP_HOURLY = 5, RECOVERY_DAILY = 10;

// 대표 결정 2026-11-25: PADIEM_AUTH_TRUSTED_SOURCE_HASHES는 쉼표로 구분된
// SHA-256 해시 목록(소문자 hex)만 받는다. 해시는 cf-connecting-ip 헤더 원문의
// sha256이다. 실제 출발지 값은 코드·시험·로그에 쓰지 않는다.
function trustedSourceSet(value) {
  if (typeof value !== 'string' || !value.trim()) return new Set();
  return new Set(value.split(',').map(hash => hash.trim().toLowerCase()).filter(hash => /^[0-9a-f]{64}$/.test(hash)));
}
async function isTrustedSource(source, hashes) {
  if (!hashes.size || typeof source !== 'string' || !source) return false;
  return hashes.has(await digestHex(source));
}

// Shared by the signed prepare endpoint and recovery inside the registry DO.
// The caller owns the operation token; beginAccountDeletion returns a boolean.
async function prepareAccountDeletion(registry, stateFor, { accountId, now, lockToken = crypto.randomUUID() }) {
  const locked = await registry.beginAccountDeletion({ accountId, lockToken, now, leaseSeconds: 300 });
  if (locked !== true) return { ok: false, error: 'account_deletion_busy' };
  try {
    const sessions = await registry.indexedAccountSessions({ accountId });
    if (!Array.isArray(sessions)) throw new Error('session_index_unavailable');
    let revokedSessions = 0;
    for (const row of sessions) {
      if (!row || !opaque.test(row.object_id ?? '') || !opaque.test(row.session_id ?? '')) throw new Error('invalid_session_index');
      const revoked = await stateFor(row.object_id).forceRevokeForAccountDeletion({ id: row.session_id });
      if (revoked !== true) throw new Error('session_revoke_failed');
      revokedSessions++;
    }
    return { ok: true, lockToken, revokedSessions };
  } catch {
    try { await registry.releaseAccountDeletion({ accountId, lockToken }); } catch { /* the lease expires */ }
    return { ok: false, error: 'account_deletion_unavailable' };
  }
}

function chatDeletionFlusher({ passwordRpcSecret, passwordRpcOrigin, fetcher = fetch, now = epoch }) {
  const passwordRpcConfigured = typeof passwordRpcSecret === 'string' && passwordRpcSecret.length >= 32 &&
    typeof passwordRpcOrigin === 'string' && /^https:\/\/[^/]+\/?$/.test(passwordRpcOrigin);
  // Last-link deletion must also remove the Chat account that owns the
  // password credential, AFTER finalizeAccountDeletion commits the tombstone.
  async function deleteChatAccount(productUserId) {
    if (!passwordRpcConfigured) return;
    const path = '/internal/account-delete';
    const body = encoder.encode(JSON.stringify({ product_user_id: productUserId }));
    const headers = await passwordRpcHeaders(passwordRpcSecret, path, body, now());
    const response = await fetcher(passwordRpcOrigin.replace(/\/+$/, '') + path, { method: 'POST', redirect: 'manual', headers, body });
    if (response.status !== 200) throw new Error('chat account delete failed');
  }
  return async function flushPendingChatDeletions(registry, accountIdHash) {
    if (!passwordRpcConfigured) return;
    const pending = await registry.pendingChatAccountDeletions(accountIdHash ? { accountIdHash } : {});
    if (!Array.isArray(pending) || !pending.length) return;
    for (const productUserId of pending) {
      await deleteChatAccount(productUserId);
      await registry.completeChatAccountDeletion({ productUserId });
    }
  };
}

export async function identityDeletedWithPendingCleanup({ registry, fingerprint, flushPending }) {
  try { await flushPending(registry); } catch { console.error(JSON.stringify({ auth_stage: 'pending_chat_deletion_retry_failed' })); }
  return registry.identityIsDeleted({ fingerprint });
}

function durableStateBindingFor(env) {
  if (!env.AUTH_STATE?.get || !env.AUTH_STATE?.idFromName) throw new Error('auth state binding missing');
  return (name) => new Proxy({}, { get(_target, method) { return async (args) => {
    const stub = env.AUTH_STATE.get(env.AUTH_STATE.idFromName(name));
    // #9489: the DO side always parses a JSON body, so a missing args object
    // must still arrive as {} and never as an empty body.
    const response = await stub.fetch(`https://internal/${method}`, { method: 'POST', body: JSON.stringify(args ?? {}) });
    if (!response.ok) throw new Error('state failed');
    return (await response.json()).value;
  }; } });
}

function com2StateBindingFor(env, fetcher) {
  const origin = env.AUTH_STATE_URL;
  const secret = env.AUTH_STATE_SECRET;
  if (typeof origin !== 'string' || !/^https:\/\/[^/]+\/?$/.test(origin) ||
      typeof secret !== 'string' || encoder.encode(secret).length < 32) throw new Error('auth state com2 configuration missing');
  const base = origin.replace(/\/+$/, '');
  const request = async (name, method, args) => {
    const path = `/rpc/${method}`;
    // #9489: the state server requires exactly the keys args,name, so a
    // missing args object must still arrive as {} and never be dropped.
    const body = encoder.encode(JSON.stringify({ name, args: args ?? {} }));
    const headers = await signStateRpc({ secret, path, at: epoch(), nonce: crypto.randomUUID(), body });
    const response = await fetcher(base + path, { method: 'POST', redirect: 'manual', headers, body, signal: AbortSignal.timeout(10_000) });
    if (!response.ok) throw new Error('state failed');
    const data = await response.json();
    if (!data || !Object.hasOwn(data, 'value')) throw new Error('state failed');
    return data.value;
  };
  const stateFor = (name) => new Proxy({}, { get(_target, method) { return async (args) => {
    if (method === 'completeEmailRecovery') return completeEmailRecoveryWith({
      registry: stateFor('google-account-registry'), stateFor, env, recoveryFetcher: fetcher, ...args,
    });
    const value = await request(name, method, args);
    if (method === 'resolveAccount' && value?.state === 'deleted') {
      if (!/^[0-9a-f]{64}$/.test(value.accountIdHash ?? '')) throw new Error('state failed');
      await chatDeletionFlusher({ passwordRpcSecret: env.PADIEM_AUTH_PASSWORD_RPC_SECRET, passwordRpcOrigin: env.PADIEM_CHAT_PASSWORD_RPC_ORIGIN, fetcher, now: epoch })(stateFor('google-account-registry'), value.accountIdHash);
      console.log(JSON.stringify({ auth_stage: 'account_deletion_recovery_complete' }));
      return DELETED_ACCOUNT;
    }
    return value;
  }; } });
  return stateFor;
}

export function stateBindingFor(env, fetcher = fetch) {
  const configured = String(env.AUTH_STATE_BACKEND ?? '').trim().toLowerCase();
  if (!configured || configured === 'do') return durableStateBindingFor(env);
  if (configured === 'com2') return com2StateBindingFor(env, fetcher);
  throw new Error('invalid auth state backend');
}

async function adminAuthorized(request, adminSecret) {
  const presented = request.headers.get('authorization') || '';
  const expected = `Bearer ${adminSecret}`;
  if (presented.length !== expected.length) return false;
  let mismatch = 0;
  for (let index = 0; index < expected.length; index++) mismatch |= presented.charCodeAt(index) ^ expected.charCodeAt(index);
  return mismatch === 0;
}

const deletedGoogleAccountResponse = (language) => { const l = asLanguage(language); return htmlPage(403, messagePage(workerErrors(l).deletedStart, l)); };
const DELETED_ACCOUNT = Object.freeze({ state: 'deleted' });

// An adapter is injected in tests; the deployed entry point selects DO or the signed COM2 store.
export function createApp({ clients, googleClientId, googleClientSecret, identityKey, refreshKey, adminSecret, accountDeleteRpcSecret, passwordRpcSecret, passwordRpcOrigin, signingKey, signingKid, jwks, stateFor, fetcher = fetch, now = epoch, emailRecoveryEnabled = false, passwordFindEnabled = false, emailConfirmationEnabled = false, accountCreatedAtClaims = false, emailAssertionKey = null, trustedSourceHashes = '', defer }) {
  const trustedHashes = trustedSourceSet(trustedSourceHashes);
  const passwordRpcConfigured = typeof passwordRpcSecret === 'string' && passwordRpcSecret.length >= 32 &&
    typeof passwordRpcOrigin === 'string' && /^https:\/\/[^/]+\/?$/.test(passwordRpcOrigin);
  const passwordChoiceEnabled = (client) => client?.password_login === true && passwordRpcConfigured;
  const recoveryEnabled = recoverySwitch(emailRecoveryEnabled) && passwordRpcConfigured;
  // #7679 password find widens the same mailed proof to live accounts. It has
  // its own switch and does nothing unless the recovery surface is on too.
  const findEnabled = recoveryEnabled && recoverySwitch(passwordFindEnabled);
  const accountCreatedAtFor = async (accountId) => {
    if (!recoverySwitch(accountCreatedAtClaims)) return null;
    const record = await stateFor('google-account-registry').accountCreatedAt({ accountId });
    return record ? record.account_created_at : null;
  };
  const passwordPage = (status, body, lang, extra = {}) => {
    const l = asLanguage(lang);
    return htmlPage(status, recoveryEnabled ? addRecoveryLink(body, l.locale, findEnabled, langSuffix(l)) : body, extra);
  };
  // #7679: the optional confirmation mail after an email signup, on its own switch.
  const confirmEnabled = passwordRpcConfigured && recoverySwitch(emailConfirmationEnabled);
  // The registry admits a mail first (live account, not confirmed, budgets).
  // That local reservation is what the signup screen may promise; the network
  // send stays deferred so a slow or failing Chat never delays a signup.
  async function reserveEmailConfirmation({ registry, fingerprint, epoch, source, current }) {
    const sourceDigest = b64(new Uint8Array(await crypto.subtle.sign('HMAC', identityKey, encoder.encode(`padiem-auth:email-confirmation-source:v1\0${source || 'unknown'}`))));
    return await registry.reserveEmailConfirmation({ fingerprint, epoch, sourceDigest, now: current }) === true;
  }
  // Asks Chat to mail the link and keeps only the digest Chat reports for it.
  async function sendEmailConfirmation({ registry, fingerprint, epoch, email, userId, lang, current, redirectUri }) {
    const path = '/internal/email-confirmation/send';
    const body = encoder.encode(JSON.stringify({ email, lang: lang === 'ko' ? 'ko' : 'en', product_user_id: userId }));
    const response = await fetcher(passwordRpcOrigin.replace(/\/+$/, '') + path, { method: 'POST', redirect: 'manual', headers: await passwordRpcHeaders(passwordRpcSecret, path, body, current), body });
    const data = response.status === 200 ? await response.json() : null;
    if (data?.ok !== true || !validConfirmationDigest(data.token_digest)) return false;
    return await registry.recordEmailConfirmationToken({ fingerprint, epoch, tokenDigest: data.token_digest, expires: current + EMAIL_CONFIRMATION_TTL_SECONDS, now: current, redirectUri }) === true;
  }
  // The resend form carries one opaque value back: the address and the signup
  // facts travel encrypted, so the page source never holds the full address and
  // the form cannot name another account. It expires with the mail it offers.
  const RESEND_HANDLE_AAD = encoder.encode('padiem-auth:signup-confirmation-resend:v1');
  async function confirmationResendHandle({ fingerprint, epoch, email, userId, lang, langCarry, client, variant, theme, continueHref, redirectUri, current }) {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const cipher = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: RESEND_HANDLE_AAD }, refreshKey,
      encoder.encode(JSON.stringify({ v: 1, fingerprint, epoch, email, userId, lang, langCarry: langCarry === true, client, ...(variant ? { variant } : {}), theme, continueHref, redirectUri, exp: current + EMAIL_CONFIRMATION_TTL_SECONDS })));
    return `${b64(iv)}.${b64(new Uint8Array(cipher))}`;
  }
  async function readConfirmationResend(value, current) {
    if (typeof value !== 'string') return null;
    const parts = value.split('.');
    if (parts.length !== 2) return null;
    let data;
    try {
      const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: un64(parts[0]), additionalData: RESEND_HANDLE_AAD }, refreshKey, un64(parts[1]));
      data = JSON.parse(new TextDecoder().decode(plain));
    } catch { return null; }
    let secureHref = false;
    try { secureHref = new URL(data?.continueHref).protocol === 'https:'; } catch { /* malformed */ }
    if (!data || data.v !== 1 || !Number.isSafeInteger(data.exp) || data.exp <= current ||
        typeof data.fingerprint !== 'string' ||
        !CREDENTIAL_EPOCH.test(data.epoch ?? '') ||
        !validRecoveryEmail(data.email) ||
        !/^usr_[A-Za-z0-9_-]{1,79}$/.test(data.userId ?? '') ||
        !Object.hasOwn(clients, data.client ?? '') ||
        !AUTH_LANGS.includes(data.lang ?? '') ||
        (data.langCarry !== undefined && typeof data.langCarry !== 'boolean') ||
        typeof data.theme !== 'string' ||
        typeof data.continueHref !== 'string' || !secureHref ||
        !(data.redirectUri === null || (typeof data.redirectUri === 'string' && /^https:\/\//.test(data.redirectUri)))) return null;
    return data;
  }
  const flushPendingChatDeletions = chatDeletionFlusher({ passwordRpcSecret, passwordRpcOrigin, fetcher, now });
  async function verifyClient(params, client, current) {
    const assertion = one(params, 'client_assertion');
    if (one(params, 'client_assertion_type') !== 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer') throw new Error('bad client authentication');
    await verifyClientAssertion({ assertion, clientId: client.id, jwks: client.jwks, audience: `${ORIGIN}/token`, now: current,
      claim: (x) => stateFor('client-assertion-replay').claimAssertion(x) });
  }
  // #7818 PR 2: external-login age gate. All new processing lives here so the
  // large request router above it does not grow. The verified identity is kept
  // in the server-side DO; the browser only carries the opaque handle.
  const AGE_CONFIRM_TTL_SECONDS = 600;
  const ageConfirmFormPage = (action, handle, language = defaultLanguage, message = '') => {
    const l = asLanguage(language), text = l.text;
    const a = AGE_CONFIRM_TEXT[text] || AGE_CONFIRM_TEXT.en;
    const t = ageText(l.locale);
    const script = '<scr' + 'ipt>(function(){var c=document.getElementById("ageConfirm"),b=document.getElementById("signupSubmit");if(!c||!b)return;var f=function(){b.disabled=!c.checked};c.addEventListener("change",f);f()})();(function(){var b=document.getElementById("signupSubmit");if(!b||!b.form)return;var s=false;b.form.addEventListener("submit",function(e){if(s){e.preventDefault();return}s=true;setTimeout(function(){b.disabled=true},0)})})();</scr' + 'ipt>';
    return page(a.title, `<h1 id="age-confirm-title">${esc(a.title)}</h1><p class="padiem-notice">${esc(a.lead)}</p><form method="post" action="${esc(action)}"><input type="hidden" name="handle" value="${esc(handle)}">${message ? `<p class="message">${esc(message)}</p>` : ''}<label class="padiem-check age-screen" for="ageConfirm"><input id="ageConfirm" name="age_confirm" value="yes" type="checkbox"><span>${esc(t.confirm)} <small>${esc(t.required)}</small></span></label><button id="signupSubmit" class="btn btn-primary" type="submit">${esc(a.submit)}</button><button class="padiem-under14" type="submit" name="under14" value="1">${esc(t.under14)}</button></form>${script}`, l, `<style>${AGE_CONFIRM_PLAIN_CSS}</style>`);
  };
  const ageConfirmNoticePage = (language) => {
    const l = asLanguage(language);
    const a = AGE_CONFIRM_TEXT[l.text] || AGE_CONFIRM_TEXT.en;
    return page(a.notice, `<h1>${esc(a.notice)}</h1><p class="padiem-notice" role="alert">${esc(ageText(l.locale).notice)}</p>`, l);
  };
  const ageConfirmRender = ({ brand, theme, lang, language, handle, message = '', action = '/age-confirm/google' }) => {
    const l = language ? asLanguage(language) : asLanguage(lang || 'ko');
    return brand
      ? brandAgeConfirmPage({ brand, theme, lang: l.locale, formAction: action, handle, message })
      : ageConfirmFormPage(action, handle, l, message);
  };
  const ageConfirmAction = (data) => data.provider === 'password' ? '/age-confirm/password' : '/age-confirm/google';

  // Shared tail of a Google login: resolve the account, record the confirmation
  // when one was just given, issue the short code and return to the service.
  async function finishGoogleLogin({ request, current, pending, subject, userId, fingerprint, profile, stateKey, confirm = false, language }) {
    const registry = stateFor('google-account-registry');
    const account = await diagnosed('identity_lookup_failed', async () => {
      const result = await registry.resolveAccount({
        fingerprint, productId: pending.client, userId, subject, now: current,
        ...(confirm ? { ageConfirmedAt: current } : {}),
      });
      if (result?.state === 'deleted') return result;
      if (!result || result.state !== 'active' || !/^sub_[A-Za-z0-9_-]+$/.test(result.account_id ?? '')) throw new Error('identity authority failed');
      return result;
    });
    if (account.state === 'deleted') return deletedGoogleAccountResponse(language || requestLanguage(request, new URL(request.url)));
    // An existing account returns from resolveAccount before the confirmation
    // is written. putAccount is first-wins, so this never overwrites a record.
    if (confirm) await registry.putAccount({ fingerprint, accountId: account.account_id, ageConfirmedAt: current, now: current });
    const codeSecret = random(), codeDigest = await digest(codeSecret);
    const fields = profileClaimAllowlist(clients[pending.client]);
    let encryptedProfile;
    if (fields.length) {
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const aad = encoder.encode(`profile:${pending.client}:${codeDigest}`);
      const cipher = await crypto.subtle.encrypt({name:'AES-GCM',iv,additionalData:aad}, refreshKey, encoder.encode(JSON.stringify(verifiedProfile(profile || {}, fields))));
      encryptedProfile = `${b64(iv)}.${b64(new Uint8Array(cipher))}`;
    }
    await diagnosed('code_issue_failed', async () => stateFor(stateKey).createCode({ digest: codeDigest, client: pending.client, redirect: pending.redirect, challenge: pending.service_challenge, subject: account.account_id, accountId: account.account_id, expires: current + 60, encryptedProfile, amr: 'google' }));
    const target = new URL(pending.redirect);
    target.searchParams.set('code', `${stateKey}.${codeSecret}`);
    target.searchParams.set('state', pending.service_state);
    return redirect(target.href, { 'set-cookie': cookieHeader('', 0), 'referrer-policy': 'no-referrer' });
  }

  // Shared first step: park the verified identity in the server-side store and
  // show the PR 1 gate. The browser gets only an opaque, cookie-bound handle.
  async function parkAndShowAgeGate({ request, current, pending, stateKey, browser, payload, action, language }) {
    const l = storedLanguage(language || requestLanguage(request, new URL(request.url)), pending.lt_lang);
    const brand = resolveBrand(pending.client, pending.lt_variant);
    const theme = resolveTheme(brand, pending.lt_theme || brand?.defaultTheme);
    const handle = random();
    const record = {
      ...payload, stateKey,
      client: pending.client, redirect: pending.redirect,
      serviceState: pending.service_state, serviceChallenge: pending.service_challenge,
      ltTheme: pending.lt_theme || null, ltLang: l.carry ? l.locale : null,
      ...(brand?.variant ? { ltVariant: brand.variant } : {}),
    };
    await diagnosed('age_confirm_store_failed', async () => stateFor('google-age-confirmation').createAgeConfirmation({
      handleDigest: await digest(handle), browserDigest: await digest(browser),
      payload: JSON.stringify(record), expires: current + AGE_CONFIRM_TTL_SECONDS, now: current,
    }));
    const carriedAction = carryLang(action, l);
    return passwordPage(200, ageConfirmRender({ brand, theme, language: l, handle, action: carriedAction }), l,
      { 'set-cookie': cookieHeader(browser, AGE_CONFIRM_TTL_SECONDS) });
  }

  async function googleAgeConfirmStart({ request, current, pending, stateKey, browser, subject, fingerprint, userId, profile, language }) {
    const fields = profileClaimAllowlist(clients[pending.client]);
    return parkAndShowAgeGate({
      request, current, pending, stateKey, browser, action: '/age-confirm/google', language,
      payload: {
        provider: 'google', subject, fingerprint, userId,
        profile: fields.length ? (profile || {}) : null,
      },
    });
  }

  // A legacy email account has no confirmation row. Gate it at login, before
  // the code is issued, with the same screen and the same server-side store.
  function passwordAgeConfirmStart({ request, current, pending, stateKey, browser, fingerprint, userId, subject, credentialEpoch, language }) {
    return parkAndShowAgeGate({
      request, current, pending, stateKey, browser, action: '/age-confirm/password', language,
      payload: { provider: 'password', subject, fingerprint, userId, credentialEpoch },
    });
  }

  // Shared second step: the form posts back with only the opaque handle.
  async function ageConfirmSubmit(request, current, expectProvider, resume, language) {
    const contentLength = Number(request.headers.get('content-length') || '0');
    if (contentLength > 4096) return json(400, { error: 'invalid_request' });
    const form = new URLSearchParams(await request.text());
    const handle = one(form, 'handle'), browser = cookieValue(request);
    // Value-free reason line for each refusal, so an operator can tell a
    // missing cookie from an expired record without any identifier in logs.
    const refuse = (reason) => {
      console.error(JSON.stringify({ auth_stage: 'age_confirm_refused', provider: expectProvider, reason }));
      return json(400, { error: 'invalid_request' });
    };
    if (!handle || !opaque.test(handle)) return refuse(handle ? 'handle_malformed' : 'handle_missing');
    if (!opaque.test(browser)) return refuse(browser ? 'cookie_malformed' : ((request.headers.get('cookie') || '').includes(`${cookie}=`) ? 'cookie_duplicate' : 'cookie_missing'));
    const store = stateFor('google-age-confirmation');
    const handleDigest = await digest(handle), browserDigest = await digest(browser);
    // A repeat of an already confirmed form (double click, browser resend)
    // finds no open record. Send it where the first submit went instead of
    // showing an error; wait briefly when the first one is still finishing.
    const repeated = async () => {
      for (let i = 0; i < 12; i += 1) {
        const done = await store.readAgeConfirmationResult({ handleDigest, browserDigest, now: current });
        if (!done || !done.claimed) return null;
        if (done.result) return redirect(done.result, { 'set-cookie': cookieHeader('', 0), 'referrer-policy': 'no-referrer' });
        await new Promise((resolve) => setTimeout(resolve, 250));
      }
      return refuse('claimed_pending');
    };
    const raw = await diagnosed('age_confirm_store_failed', () => store.readAgeConfirmation({ handleDigest, browserDigest, now: current }));
    if (!raw) return (await repeated()) || refuse('record_not_found');
    let data;
    try { data = JSON.parse(raw); } catch { return refuse('record_unreadable'); }
    // Each endpoint only accepts the kind of record it was parked for. A
    // mismatch is refused without consuming the handle, so the rightful
    // endpoint can still answer it.
    if (data.provider !== expectProvider) return refuse('provider_mismatch');
    // The skin comes from the verified client stored with the pending login;
    // the form's cosmetic fields are never trusted for the rendered notice.
    const brand = resolveBrand(data.client, data.ltVariant);
    const theme = resolveTheme(brand, data.ltTheme || one(form, 'lt_theme'));
    const recordLanguage = storedLanguage(language || requestLanguage(request, new URL(request.url)), data.ltLang);
    const action = carryLang(ageConfirmAction(data), recordLanguage);
    if (one(form, 'under14') === '1') {
      await store.consumeAgeConfirmation({ handleDigest, browserDigest, now: current });
      return passwordPage(200, brand
        ? brandAgeNoticePage({ brand, theme, lang: recordLanguage.locale })
        : ageConfirmNoticePage(recordLanguage), recordLanguage);
    }
    if (one(form, 'age_confirm') !== 'yes') {
      const s = brand ? (brand.strings[displayLang(recordLanguage.locale)] || brand.strings.ko) : ageText(recordLanguage.locale);
      return passwordPage(200, ageConfirmRender({ brand, theme, language: recordLanguage, handle, message: s.needCheck, action }), recordLanguage);
    }
    // First-wins claim: a concurrent second submit that read the open record
    // too loses here and follows the first one's result instead.
    const claimed = await diagnosed('age_confirm_claim_failed', () => store.claimAgeConfirmation({ handleDigest, browserDigest, now: current }));
    if (!claimed) {
      return (await repeated()) || refuse('record_not_found');
    }
    let response;
    try {
      response = await diagnosed('age_confirm_resume_failed', () => resume({ data, brand, theme, lang: recordLanguage.locale, language: recordLanguage, handle }));
    } catch (error) {
      // #9455: a failed resume must not burn the form. Reopen the unrecorded
      // claim so the same browser can submit again; the pending account and
      // the single age row are reused, never duplicated.
      try { await store.releaseAgeConfirmation({ handleDigest, browserDigest }); }
      catch { console.error(JSON.stringify({ auth_stage: 'age_confirm_release_failed', provider: expectProvider })); }
      throw error;
    }
    const location = response.status >= 300 && response.status < 400 ? response.headers.get('location') : null;
    // Kept only for the issued code's lifetime (60 s), server-side.
    if (location) await store.recordAgeConfirmationResult({ handleDigest, browserDigest, result: location, expires: current + 60 });
    else await store.consumeAgeConfirmation({ handleDigest, browserDigest, now: current });
    return response;
  }

  async function googleAgeConfirmSubmit(request, current, language) {
    return ageConfirmSubmit(request, current, 'google', ({ data, brand, theme, lang, language: recordLanguage }) => {
      const pending = {
        client: data.client, redirect: data.redirect,
        service_state: data.serviceState, service_challenge: data.serviceChallenge,
      };
      return finishGoogleLogin({
        request, current, pending, subject: data.subject, userId: data.userId,
        fingerprint: data.fingerprint, profile: data.profile, stateKey: data.stateKey, confirm: true, language: recordLanguage,
      });
    }, language);
  }

  async function passwordAgeConfirmSubmit(request, current, language) {
    return ageConfirmSubmit(request, current, 'password', ({ data, brand, theme, lang, language: recordLanguage }) => {
      const pending = {
        client: data.client, redirect: data.redirect,
        service_state: data.serviceState, service_challenge: data.serviceChallenge,
      };
      return finishPasswordLogin({
        request, current, pending, stateKey: data.stateKey,
        fingerprint: data.fingerprint, userId: data.userId, subject: data.subject,
        credentialEpoch: data.credentialEpoch, register: false, email: data.subject,
        brand, theme, lang, language: recordLanguage, confirm: true,
      });
    }, language);
  }

  // Shared tail of an email login: resolve the account, record a confirmation
  // given at the gate, issue the code and return to the service.
  async function finishPasswordLogin({ request, current, pending, stateKey, fingerprint, userId, subject, credentialEpoch, register, email, brand, theme, lang, language, confirm = false }) {
    const flowLanguage = language ? asLanguage(language) : asLanguage(lang || 'ko');
    const locale = flowLanguage.locale;
    const registry = stateFor('google-account-registry');
    const account = await diagnosed('identity_lookup_failed', async () => {
      const result = await registry.resolveAccount({
        fingerprint, productId: pending.client, userId, subject, provider: 'password', now: current,
        allowRecreate: register, credentialEpoch, register,
        ...(register || confirm ? { ageConfirmedAt: current } : {}),
      });
      if (!result || result.state !== 'active' || !/^sub_[A-Za-z0-9_-]+$/.test(result.account_id ?? '')) throw new Error('identity authority failed');
      return result;
    });
    // A pre-#7818 account returns from resolveAccount before the confirmation
    // is written; putAccount is first-wins and never overwrites an older value.
    if (confirm) await registry.putAccount({ fingerprint, accountId: account.account_id, ageConfirmedAt: current, now: current });
    let confirmationReserved = false;
    if (register && confirmEnabled) {
      try {
        confirmationReserved = await reserveEmailConfirmation({ registry, fingerprint, epoch: credentialEpoch, source: request.headers.get('cf-connecting-ip'), current });
      } catch { console.error(JSON.stringify({ auth_stage: 'email_confirmation_unavailable' })); }
      if (confirmationReserved) {
        const mail = sendEmailConfirmation({ registry, fingerprint, epoch: credentialEpoch, email, userId, lang: locale, current, redirectUri: emailConfirmationRedirectFor(clients[pending.client]) })
          .catch(() => { console.error(JSON.stringify({ auth_stage: 'email_confirmation_unavailable' })); });
        if (typeof defer === 'function') defer(mail); else await mail;
      }
    }
    const codeSecret = random(), codeDigest = await digest(codeSecret);
    const fields = profileClaimAllowlist(clients[pending.client]);
    let encryptedProfile;
    if (fields.length) {
      // Recorded decisions remain authoritative in either mail-switch phase.
      // The switch controls the mail flow, not an already adopted credential.
      const emailConfirmed = !register && fields.includes('email_verified') &&
        await registry.passwordEmailConfirmed({ fingerprint, epoch: credentialEpoch }) === true;
      const claims = { email, email_verified: emailConfirmed, name: '', picture: '' };
      const profile = Object.fromEntries(fields.map((field) => [field, claims[field]]));
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const aad = encoder.encode(`profile:${pending.client}:${codeDigest}`);
      const cipher = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: aad }, refreshKey, encoder.encode(JSON.stringify(profile)));
      encryptedProfile = `${b64(iv)}.${b64(new Uint8Array(cipher))}`;
    }
    await diagnosed('code_issue_failed', async () => stateFor(stateKey).createCode({ digest: codeDigest, client: pending.client, redirect: pending.redirect, challenge: pending.service_challenge, subject: account.account_id, accountId: account.account_id, expires: current + 60, encryptedProfile, amr: 'pwd' }));
    const target = new URL(pending.redirect);
    target.searchParams.set('code', `${stateKey}.${codeSecret}`);
    target.searchParams.set('state', pending.service_state);
    const leave = { 'set-cookie': cookieHeader('', 0), 'referrer-policy': 'no-referrer' };
    if (register) {
      const resend = confirmationReserved ? await confirmationResendHandle({
        fingerprint, epoch: credentialEpoch, email, userId, lang: locale, langCarry: flowLanguage.carry, client: pending.client, variant: brand?.variant,
        theme, continueHref: target.href, redirectUri: emailConfirmationRedirectFor(clients[pending.client]), current,
      }) : '';
      return htmlPage(200, signupCompletePage({ brand, theme, lang: locale, language: flowLanguage, email, continueHref: target.href, mailNotice: confirmationReserved, resend }), leave);
    }
    return redirect(target.href, leave);
  }

  async function app(request, url, language) {
    const current = now();
    // #7818: the shared PADIEM account documents. htmlPage on purpose:
    // passwordPage would inject the optional recovery link into the docs.
    // #8897: ?theme=night|garden forwards into the document shell; unknown
    // values fall back to the default look inside shared-docs.mjs.
    if (request.method === 'GET' && (url.pathname === '/privacy' || url.pathname === '/terms')) {
      const docTheme = url.searchParams.get('theme');
      return htmlPage(200, url.pathname === '/privacy' ? privacyPage(docTheme) : termsPage(docTheme));
    }
    if (url.pathname === '/password/recovery' || url.pathname.startsWith('/password/recovery/')) {
      if (!recoveryEnabled) return json(404, { error: 'not_found' });
      const text = recoveryStrings(language.locale, findEnabled);
      const recoverySuffix = langSuffix(language);
      if (request.method === 'GET' && (url.pathname === '/password/recovery' || url.pathname === '/password/recovery/confirm')) {
        return htmlPage(200, recoveryPage(url.pathname.endsWith('/confirm') ? 'confirm' : 'request', language.locale, findEnabled, recoverySuffix));
      }
      if (request.method === 'POST' && url.pathname === '/password/recovery/request') {
        // #7789: the day budget of reset requests is charged per address
        // before any lookup, so the refusal says nothing about the address.
        if (!await allowWindowAttempt(stateFor, 'recovery-gate', request.headers.get('cf-connecting-ip') || 'unknown', current, 86400, RECOVERY_DAILY)) {
          return htmlPage(429, messagePage(workerErrors(language).tooManyAttempts, language));
        }
        const submitted = recoveryBody(request).then(body => new URLSearchParams(body));
        const work = async () => {
          try {
            const form = await submitted;
            const email = one(form, 'email').trim().toLowerCase();
            if (validRecoveryEmail(email)) {
              const source = request.headers.get('cf-connecting-ip') || 'unknown';
              const sourceDigest = b64(new Uint8Array(await crypto.subtle.sign('HMAC', identityKey, encoder.encode(`padiem-auth:email-recovery-source:v1\0${source}`))));
              const rpc = action => payload => recoveryRpc({ secret: passwordRpcSecret, origin: passwordRpcOrigin, fetcher, now: current }, action, payload);
              let candidate = null, mode = null;
              try {
                const status = await rpc('status')({ email });
                const data = status.status === 200 ? await status.json() : null;
                if (data?.ok === true && data.available === true) {
                  candidate = await stateFor('google-account-registry').emailRecoveryCandidate({ fingerprint: await passwordIdentityFingerprint(identityKey, email), now: current });
                } else if (findEnabled && data?.ok === true && data.present === true) {
                  // #7679: a live credential asks for a password change. The
                  // registry judges it in the same call as a restoration.
                  candidate = await stateFor('google-account-registry').emailRecoveryCandidate({ fingerprint: await passwordIdentityFingerprint(identityKey, email), now: current, mode: 'reset' });
                  if (candidate) mode = 'reset';
                }
              } catch { /* still charge the request budget without approval */ }
              await rpc('request')({ email, source_digest: sourceDigest, account_id: candidate?.account_id ?? null, credential_epoch: candidate?.credential_epoch ?? null, ...(mode ? { mode } : {}) });
            }
          } catch { console.error(JSON.stringify({ auth_stage: 'email_recovery_request_unavailable' })); }
        };
        // #7679: with password find on, the answer leaves before any lookup or
        // mail starts, so how long it takes says nothing about the address.
        if (findEnabled && typeof defer === 'function') { await submitted.catch(() => {}); defer(work()); }
        else await work();
        // Same bytes for an unknown address, throttling, RPC or mail failure.
        return htmlPage(202, recoveryPage('requested', language.locale, findEnabled, recoverySuffix));
      }
      if (request.method === 'POST' && url.pathname === '/password/recovery/confirm') {
        let data;
        try {
          if (request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') throw new Error('invalid');
          data = JSON.parse(await recoveryBody(request));
        } catch { return json(400, { ok: false, error: 'password_recovery_invalid', message: text.invalid }); }
        if (!data || Object.keys(data).sort().join(',') !== 'new_password,token' || !validRecoveryToken(data.token) || typeof data.new_password !== 'string' || data.new_password.length > 128) {
          return json(400, { ok: false, error: 'password_recovery_invalid', message: text.invalid });
        }
        let result;
        try { result = await stateFor('google-account-registry').completeEmailRecovery({ token: data.token, newPassword: data.new_password, now: current }); }
        catch { result = { status: 503 }; }
        if (result?.ok === true) return json(200, { ok: true, message: text.complete });
        if (result?.status === 503) return json(503, { ok: false, error: 'password_recovery_unavailable', message: text.unavailable });
        if (result?.error === 'password_recovery_password_invalid') return json(400, { ok: false, error: result.error, message: text.passwordInvalid });
        return json(400, { ok: false, error: 'password_recovery_invalid', message: text.invalid });
      }
      return json(404, { error: 'not_found' });
    }
    if (url.pathname === '/email/confirm') {
      if (!confirmEnabled) return json(404, { error: 'not_found' });
      const text = confirmationStrings(language.locale);
      if (request.method === 'GET') return htmlPage(200, confirmationPage(language.locale, langSuffix(language)));
      if (request.method !== 'POST') return json(404, { error: 'not_found' });
      // Expired, used, unknown and malformed links share this one answer.
      const refused = () => json(400, { ok: false, error: 'email_confirmation_invalid', message: text.invalid });
      let data;
      try {
        if (request.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') throw new Error('invalid');
        data = JSON.parse(await recoveryBody(request));
      } catch { return refused(); }
      if (!data || Object.keys(data).join(',') !== 'token' || !validConfirmationToken(data.token)) return refused();
      let confirmed;
      try { confirmed = await stateFor('google-account-registry').completeEmailConfirmation({ tokenDigest: await confirmationTokenDigest(data.token), now: current }); }
      catch { return json(503, { ok: false, error: 'email_confirmation_unavailable', message: text.unavailable }); }
      return confirmed?.confirmed === true ? json(200, { ok: true, message: text.complete, ...(confirmed.redirect_uri ? { redirect_uri: confirmed.redirect_uri } : {}) }) : refused();
    }
    if (url.pathname === '/signup/confirmation/resend') {
      if (!confirmEnabled) return json(404, { error: 'not_found' });
      if (request.method !== 'POST') return json(404, { error: 'not_found' });
      const contentLength = Number(request.headers.get('content-length') || '0');
      if (contentLength > 4096) return json(400, { error: 'invalid_request' });
      const form = new URLSearchParams(await request.text());
      const handle = one(form, 'resend');
      const context = await readConfirmationResend(handle, current);
      if (!context) return htmlPage(400, messagePage(signupCompleteText(language.locale).resendExpired, language));
      // The same account, source and budget as the signup mail: a resend only
      // repeats the reservation the signup already made, never bypasses it.
      const registry = stateFor('google-account-registry');
      let reserved = false;
      try {
        reserved = await reserveEmailConfirmation({ registry, fingerprint: context.fingerprint, epoch: context.epoch, source: request.headers.get('cf-connecting-ip'), current });
      } catch { console.error(JSON.stringify({ auth_stage: 'email_confirmation_unavailable' })); }
      let sent = false;
      if (reserved) {
        try {
          sent = await sendEmailConfirmation({ registry, fingerprint: context.fingerprint, epoch: context.epoch, email: context.email, userId: context.userId, lang: context.lang, current, redirectUri: context.redirectUri });
        } catch { console.error(JSON.stringify({ auth_stage: 'email_confirmation_unavailable' })); }
      }
      const contextLanguage = storedLanguage(language, context.langCarry === true ? context.lang : null);
      const brand = resolveBrand(context.client, context.variant);
      const theme = resolveTheme(brand, context.theme);
      const text = signupCompleteText(contextLanguage.locale);
      return htmlPage(200, signupCompletePage({
        brand, theme, lang: contextLanguage.locale, language: contextLanguage, email: context.email, continueHref: context.continueHref,
        mailNotice: true, resend: handle, resendStatus: sent ? text.resent : text.resendUnavailable,
      }));
    }
    const tokenTiming = url.pathname === '/token' && request.method === 'POST'
      ? { started: performance.now(), requestId: '', bodyParseMs: 0, clientAuthMs: 0, codeExchangeMs: 0, tokenSignMs: 0 }
      : null;
    const traceId = request.headers.get('x-request-id') || '';
    if (tokenTiming && SAFE_REQUEST_ID.test(traceId)) tokenTiming.requestId = traceId;
    if (['/internal/account-delete/prepare', '/internal/account-delete/complete', '/internal/account-delete/abort'].includes(url.pathname) && request.method === 'POST') {
      if (!accountDeleteRpcSecret) return json(404, { error: 'not_found' });
      const verified = await verifyAccountDeletionRpc(request, accountDeleteRpcSecret, current);
      if (!verified) return json(401, { error: 'unauthorized' });
      const payload = verified.payload;
      const operationId = payload?.operation_id;
      if (!payload || typeof payload !== 'object' || Array.isArray(payload) ||
          Object.keys(payload).length !== 2 ||
          !/^sub_[A-Za-z0-9_-]{1,128}$/.test(payload.account_id ?? '') ||
          !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(operationId ?? '')) {
        return json(400, { error: 'invalid_request' });
      }
      const registry = stateFor('google-account-registry');
      const claimed = await registry.claimAssertion({
        key: `account-delete-rpc:${verified.serviceId}`,
        expires: verified.at + 600,
        now: current,
      });
      if (claimed !== true) return json(409, { error: 'request_replayed' });
      const accountId = payload.account_id;
      const lockToken = operationId;
      if (url.pathname === '/internal/account-delete/abort') {
        const aborted = await registry.releaseAccountDeletion({ accountId, lockToken });
        return aborted === true
          ? json(200, { ok: true, aborted: true })
          : json(409, { error: 'account_deletion_lock_missing' });
      }
      if (url.pathname === '/internal/account-delete/complete') {
        const accountIdHash = await digestHex(accountId);
        const completed = await registry.finalizeAccountDeletion({ accountId, accountIdHash, lockToken, now: current });
        if (completed !== true) return json(409, { error: 'account_deletion_lock_missing' });
        try {
          await flushPendingChatDeletions(registry, accountIdHash);
        } catch {
          return json(503, { error: 'account_deletion_unavailable' });
        }
        return json(200, { ok: true, deleted: true });
      }
      const prepared = await prepareAccountDeletion(registry, stateFor, { accountId, lockToken, now: current });
      if (!prepared.ok) return json(prepared.error === 'account_deletion_busy' ? 409 : 503, { error: prepared.error });
      return json(200, { ok: true, prepared: true, revoked_sessions: prepared.revokedSessions });
    }
    // #7078: Chat password change/reset revokes this user's padiem-auth
    // sessions (refresh included) through the same signed internal envelope.
    // The mapping is Chat user id -> canonical account(s); an account with no
    // shared login simply resolves to zero rows and the call is a no-op.
    if (url.pathname === '/internal/account-sessions/revoke' && request.method === 'POST') {
      if (!accountDeleteRpcSecret) return json(404, { error: 'not_found' });
      const verified = await verifyAccountDeletionRpc(request, accountDeleteRpcSecret, current);
      if (!verified) return json(401, { error: 'unauthorized' });
      const payload = verified.payload;
      const keys = payload && typeof payload === 'object' && !Array.isArray(payload) ? Object.keys(payload) : [];
      const allowedKeys = keys.every(k => k === 'product_id' || k === 'product_user_id' || k === 'account_id');
      if (!allowedKeys ||
          payload.product_id !== 'b62' ||
          !/^usr_[A-Za-z0-9_-]{1,79}$/.test(payload.product_user_id ?? '') ||
          ('account_id' in payload && !/^sub_[A-Za-z0-9_-]+$/.test(payload.account_id ?? ''))) {
        return json(400, { error: 'invalid_request' });
      }
      const registry = stateFor('google-account-registry');
      const claimed = await registry.claimAssertion({
        key: `account-sessions-revoke:${verified.serviceId}`,
        expires: verified.at + 600,
        now: current,
      });
      if (claimed !== true) return json(409, { error: 'request_replayed' });
      try {
        const mappedIds = await registry.accountIdsForChatUser({ productUserId: payload.product_user_id });
        if (!Array.isArray(mappedIds)) throw new Error('account_index_unavailable');
        const accountIds = [...new Set([...mappedIds, ...(payload.account_id ? [payload.account_id] : [])])];
        let revokedSessions = 0;
        let accounts = 0;
        for (const accountId of accountIds) {
          if (!/^sub_[A-Za-z0-9_-]+$/.test(accountId ?? '')) continue;
          const account = await registry.accountById(accountId);
          if (!account || account.state !== 'active') continue;
          const sessions = await registry.indexedAccountSessions({ accountId });
          if (!Array.isArray(sessions)) throw new Error('session_index_unavailable');
          accounts++;
          for (const row of sessions) {
            if (!row || !opaque.test(row.object_id ?? '') || !opaque.test(row.session_id ?? '')) throw new Error('invalid_session_index');
            const revoked = await stateFor(row.object_id).forceRevokeForAccountDeletion({ id: row.session_id });
            if (revoked !== true) throw new Error('session_revoke_failed');
            revokedSessions++;
          }
        }
        return json(200, { ok: true, accounts, revoked_sessions: revokedSessions });
      } catch {
        return json(503, { error: 'session_revoke_unavailable' });
      }
    }
    if (url.pathname === '/internal/account-block' && request.method === 'POST') {
      if (!adminSecret) return json(404, { error: 'not_found' });
      const presented = request.headers.get('authorization') || '';
      const expected = `Bearer ${adminSecret}`;
      if (presented.length !== expected.length) return json(401, { error: 'unauthorized' });
      let mismatch = 0;
      for (let i = 0; i < expected.length; i++) mismatch |= presented.charCodeAt(i) ^ expected.charCodeAt(i);
      if (mismatch) return json(401, { error: 'unauthorized' });
      const body = await request.json();
      if (!body || Object.keys(body).length !== 1 || !/^sub_[A-Za-z0-9_-]+$/.test(body.account_id ?? '')) return json(400, { error: 'invalid_request' });
      const registry = stateFor('google-account-registry');
      await registry.setAccountStatus({ accountId: body.account_id, blocked: true });
      const sessions = await registry.indexedAccountSessions({ accountId: body.account_id });
      if (Array.isArray(sessions)) {
        for (const row of sessions) {
          if (row && opaque.test(row.object_id ?? '') && opaque.test(row.session_id ?? '')) {
            await stateFor(row.object_id).forceRevokeForAccountDeletion({ id: row.session_id });
          }
        }
      }
      return json(200, { ok: true });
    }
    if (url.pathname === '/internal/admin/pitr/bookmark' && request.method === 'POST') {
      if (!adminSecret) return json(404, { error: 'not_found' });
      if (!await adminAuthorized(request, adminSecret)) return json(401, { error: 'unauthorized' });
      const body = await request.json().catch(() => null);
      if (!body || typeof body !== 'object' || Array.isArray(body) || Object.keys(body).length) return json(400, { error: 'invalid_request' });
      try {
        const bookmark = await currentPitrBookmark(stateFor('google-account-registry'));
        return bookmark ? json(200, { ok: true, object: 'google-account-registry', bookmark }) : json(503, { error: 'pitr_unavailable' });
      } catch { return json(503, { error: 'pitr_unavailable' }); }
    }
    if (url.pathname === '/internal/admin/pitr/restore' && request.method === 'POST') {
      if (!adminSecret) return json(404, { error: 'not_found' });
      if (!await adminAuthorized(request, adminSecret)) return json(401, { error: 'unauthorized' });
      const payload = await request.json().catch(() => null);
      if (!payload || typeof payload !== 'object' || Array.isArray(payload) ||
          Object.keys(payload).sort().join(',') !== 'apply,bookmark' || payload.apply !== true || !validPitrBookmark(payload.bookmark)) return json(400, { error: 'invalid_request' });
      const registry = stateFor('google-account-registry');
      try {
        const scheduled = await schedulePitrRestore(registry, payload.bookmark);
        if (!scheduled) return json(503, { error: 'pitr_restore_unavailable' });
        if (typeof registry.abort !== 'function') return json(503, { error: 'pitr_restart_unavailable' });
        // ctx.abort will normally end this RPC with a reset response. A fresh DO
        // receives the next request and applies the reserved persistent bookmark.
        await registry.abort();
        return json(200, { ok: true, ...scheduled });
      } catch { return json(503, { error: 'pitr_restore_unavailable' }); }
    }
    if (url.pathname === '/internal/admin/confirmation-adoption/rollback' && request.method === 'POST') {
      if (!adminSecret) return json(404, { error: 'not_found' });
      if (!await adminAuthorized(request, adminSecret)) return json(401, { error: 'unauthorized' });
      const payload = await request.json().catch(() => null);
      if (!payload || typeof payload !== 'object' || Array.isArray(payload) ||
          Object.keys(payload).some(key => !['apply', 'run_id', 'confirmed_at'].includes(key)) ||
          payload.apply !== true && payload.apply !== false ||
          !validConfirmationRunId(payload.run_id) || !Number.isSafeInteger(payload.confirmed_at)) return json(400, { error: 'invalid_request' });
      const result = await stateFor('google-account-registry').rollbackConfirmationAdoption({ runId: payload.run_id, confirmedAt: payload.confirmed_at, apply: payload.apply === true });
      return result ? json(200, result) : json(400, { error: 'invalid_request' });
    }
    // A new Chat persona key adopts the password identity's existing address.
    // The operator credential admits this internal call; the second signed hop
    // makes Chat re-check the live key and non-admin identity at write time.
    // This adoption remains available while the public mail feature is off.
    if (url.pathname === '/internal/email-confirmation/persona-key' && request.method === 'POST') {
      if (!adminSecret || !passwordRpcConfigured) return json(404, { error: 'not_found' });
      const presented = request.headers.get('authorization') || '';
      const expected = `Bearer ${adminSecret}`;
      if (presented.length !== expected.length) return json(401, { error: 'unauthorized' });
      let mismatch = 0;
      for (let i = 0; i < expected.length; i++) mismatch |= presented.charCodeAt(i) ^ expected.charCodeAt(i);
      if (mismatch) return json(401, { error: 'unauthorized' });
      const verified = await verifyAccountDeletionRpc(request, passwordRpcSecret, current);
      if (!verified) return json(401, { error: 'unauthorized' });
      const claimed = await stateFor('client-assertion-replay').claimAssertion({
        key: `persona-email-confirmation:${verified.serviceId}`, expires: verified.at + 600, now: current,
      });
      if (claimed !== true) return json(409, { error: 'request_replayed' });
      const payload = verified.payload;
      if (!payload || typeof payload !== 'object' || Array.isArray(payload) ||
          Object.keys(payload).length !== 1 || !/^usr_[0-9a-f]{32}$/.test(payload.product_user_id ?? '')) {
        return json(400, { error: 'invalid_request' });
      }
      const path = '/internal/email-confirmation/persona-key-status';
      const body = encoder.encode(JSON.stringify({ product_user_id: payload.product_user_id }));
      const response = await fetcher(passwordRpcOrigin.replace(/\/+$/, '') + path, {
        method: 'POST', redirect: 'manual', body,
        headers: await passwordRpcHeaders(passwordRpcSecret, path, body, current),
      });
      const proof = response.status === 200 || response.status === 403 ? await response.json() : null;
      if (response.status === 403) return json(403, { error: 'persona_key_account_not_ai_customer' });
      if (response.status !== 200) return json(503, { error: 'persona_email_confirmation_unavailable' });
      if (!proof || Object.keys(proof).length !== 3 || proof.ok !== true ||
          !validRecoveryEmail(proof.email) || proof.email !== proof.email.trim().toLowerCase() ||
          !CREDENTIAL_EPOCH.test(proof.credential_epoch ?? '')) {
        return json(503, { error: 'persona_email_confirmation_unavailable' });
      }
      const fingerprint = await passwordIdentityFingerprint(identityKey, proof.email);
      const result = await stateFor('google-account-registry').confirmPersonaKeyEmail({
        productUserId: payload.product_user_id, fingerprint,
        credentialEpoch: proof.credential_epoch, now: current,
      });
      if (result?.ok !== true) return json(403, { error: 'persona_key_account_not_ai_customer' });
      return json(200, { ok: true, updated: result.updated });
    }
    // Existing-account confirmation adoption (#9378). The endpoint exists
    // while the customer feature is off: the operator script defaults to
    // dry-run, and only the exact {apply:true} payload mutates the registry.
    if (url.pathname === '/internal/email-confirmation/backfill' && request.method === 'POST') {
      if (!adminSecret) return json(404, { error: 'not_found' });
      const presented = request.headers.get('authorization') || '';
      const expected = `Bearer ${adminSecret}`;
      if (presented.length !== expected.length) return json(401, { error: 'unauthorized' });
      let mismatch = 0;
      for (let i = 0; i < expected.length; i++) mismatch |= presented.charCodeAt(i) ^ expected.charCodeAt(i);
      if (mismatch) return json(401, { error: 'unauthorized' });
      let body;
      try { body = await request.json(); } catch { return json(400, { error: 'invalid_request' }); }
      if (!body || typeof body !== 'object' || Array.isArray(body) || Object.keys(body).some(key => !['apply', 'pitrBookmark', 'confirmationRunId'].includes(key)) ||
          Object.hasOwn(body, 'apply') && body.apply !== true ||
          Object.hasOwn(body, 'pitrBookmark') && typeof body.pitrBookmark !== 'string' ||
          Object.hasOwn(body, 'confirmationRunId') && typeof body.confirmationRunId !== 'string' ||
          body.apply === true && (!validPitrBookmark(body.pitrBookmark) || !validConfirmationRunId(body.confirmationRunId))) return json(400, { error: 'invalid_request' });
      const result = await stateFor('google-account-registry').emailConfirmationBackfill({ apply: body.apply === true, now: current, pitrBookmark: body.pitrBookmark ?? null, confirmationRunId: body.confirmationRunId ?? null });
      if (!result?.ok) return json(503, { error: 'backfill_unavailable' });
      return json(200, result);
    }
    // Owner decision 2026-11-24: an operator can clear today's failed-login
    // count for one address (our own office address tripped the #7789 limit
    // while developing). Same admin bearer as account-block; the limit itself
    // is unchanged and only that address's current UTC day is cleared.
    if (url.pathname === '/internal/login-failure-budget/reset' && request.method === 'POST') {
      if (!adminSecret) return json(404, { error: 'not_found' });
      const presented = request.headers.get('authorization') || '';
      const expected = `Bearer ${adminSecret}`;
      if (presented.length !== expected.length) return json(401, { error: 'unauthorized' });
      let mismatch = 0;
      for (let i = 0; i < expected.length; i++) mismatch |= presented.charCodeAt(i) ^ expected.charCodeAt(i);
      if (mismatch) return json(401, { error: 'unauthorized' });
      let body;
      try { body = await request.json(); } catch { return json(400, { error: 'invalid_request' }); }
      const source = body && typeof body === 'object' && !Array.isArray(body) && Object.keys(body).length === 1 ? body.source : null;
      if (typeof source !== 'string' || !isAddressText(source)) return json(400, { error: 'invalid_request' });
      const day = Math.floor(current / 86400);
      const previous = await stateFor('password-login-gate').resetLoginFailureBudget({ source, day });
      if (!Number.isSafeInteger(previous)) return json(503, { error: 'reset_unavailable' });
      const sourceHash = (await digestHex(`padiem-auth:login-budget-reset:v1\0${source}`)).slice(0, 12);
      console.log(JSON.stringify({ auth_stage: 'login_failure_budget_reset', source_hash: sourceHash, day, previous }));
      return json(200, { ok: true, previous });
    }
    if (url.pathname === '/.well-known/jwks.json' && request.method === 'GET') {
      const keys = (jwks?.keys || []).map(({ kty, crv, x, y, kid, use, alg }) => ({ kty, crv, x, y, kid, use, alg }));
      return json(200, { keys });
    }
    // Login-skin fonts and images. They are part of this Worker (there is no
    // static-asset binding) and are served from the auth origin so the login
    // page never makes an external request.
    if (url.pathname.startsWith(AUTH_SKIN_ASSET_PREFIX) && request.method === 'GET') {
      const asset = authSkinAsset(url.pathname.slice(AUTH_SKIN_ASSET_PREFIX.length));
      if (!asset) return json(404, { error: 'not_found' });
      return new Response(asset.bytes, { headers: { 'cache-control': 'public, max-age=86400', 'content-type': asset.type, 'x-content-type-options': 'nosniff' } });
    }
    if ((url.pathname === '/login' || url.pathname === '/login/google' || url.pathname === '/signup') && request.method === 'GET') {
      const id = one(url.searchParams, 'client_id'), returnTo = one(url.searchParams, 'redirect_uri');
      const serviceState = one(url.searchParams, 'state'), challenge = one(url.searchParams, 'code_challenge');
      const client = clients[id];
      if (!validClient.test(id) || !client || client.id !== id || !client.redirect_uris.includes(returnTo) ||
          !opaque.test(serviceState) || !opaque.test(challenge) || one(url.searchParams, 'code_challenge_method') !== 'S256') return json(400, { error: 'invalid_request' });
      // The skin, if any, is fixed by the registered client_id. lt_theme only
      // picks a registered brand's light/dark variant; it never selects a brand
      // and an unknown value stays on the brand's default (night). variant only
      // renames a listed service inside that client's own brand.
      const brand = resolveBrand(id, one(url.searchParams, 'variant'));
      const theme = resolveTheme(brand, one(url.searchParams, 'lt_theme'));
      const loginLanguage = language;
      const lang = loginLanguage.locale;
      const fields = profileClaimAllowlist(client);
      const object = random(), stateSecret = random(), browser = random(), nonce = random(), verifier = random();
      await stateFor(object).createLogin({ stateDigest: await digest(stateSecret), browserDigest: await digest(browser), client: id, redirect: returnTo, serviceState, serviceChallenge: challenge, googleNonce: nonce, googleVerifier: verifier, expires: current + 600, ltTheme: one(url.searchParams, 'lt_theme'), ltLang: loginLanguage.carry ? loginLanguage.locale : null, ltVariant: brand?.variant || null });
      const cookieSet = cookieHeader(browser, 600);
      // The email choice/signup screens create exactly the same login state and
      // browser cookie as the Google redirect does; the email form POST later
      // consumes that same state. Email entry stays OFF unless the client opts
      // in (password_login) and the Chat verification RPC is configured.
      if (passwordChoiceEnabled(client)) {
        const carry = new URLSearchParams({ client_id: id, redirect_uri: returnTo, state: serviceState, code_challenge: challenge, code_challenge_method: 'S256' });
        if (brand) carry.set('lt_theme', theme);
        if (brand?.variant) carry.set('variant', brand.variant);
        const returnHref = serviceHomeHref(brand, client, returnTo);
        if (loginLanguage.carry) carry.set('lang', loginLanguage.locale);
        if (url.pathname === '/login' && one(url.searchParams, 'provider') !== 'google') {
          const formAction = carryLang(`/login/password?state=${encodeURIComponent(`${object}.${stateSecret}`)}`, loginLanguage);
          const body = brand
            ? brandLoginPage({ brand, theme, lang, googleHref: `/login/google?${carry}`, formAction, signupHref: `/signup?${carry}`, returnHref })
            : loginChoicePage(`/login/google?${carry}`, formAction, `/signup?${carry}`, loginLanguage);
          return passwordPage(200, body, loginLanguage, { 'set-cookie': cookieSet });
        }
        if (url.pathname === '/signup') {
          const formAction = carryLang(`/signup/password?state=${encodeURIComponent(`${object}.${stateSecret}`)}`, loginLanguage);
          const body = brand
            ? brandSignupPage({ brand, theme, lang, formAction, loginHref: `/login?${carry}`, carry: carry.toString(), returnHref })
            : signupFormPage(formAction, '', loginLanguage, `/login?${carry}`, carry.toString());
          return passwordPage(200, body, loginLanguage, { 'set-cookie': cookieSet });
        }
      }
      if (url.pathname === '/signup') return json(404, { error: 'not_found' });
      const google = new URL('https://accounts.google.com/o/oauth2/v2/auth');
      const values = { client_id: googleClientId, redirect_uri: CALLBACK, response_type: 'code', scope: fields.length ? 'openid email profile' : 'openid', state: `${object}.${stateSecret}`, nonce, code_challenge: await digest(verifier), code_challenge_method: 'S256' };
      for (const [k, v] of Object.entries(values)) google.searchParams.set(k, v);
      return redirect(google.href, { 'set-cookie': cookieSet });
    }
    if (url.pathname === '/age-confirm/google' && request.method === 'POST') return googleAgeConfirmSubmit(request, current, language);
    if (url.pathname === '/age-confirm/password' && request.method === 'POST') return passwordAgeConfirmSubmit(request, current, language);
    if ((url.pathname === '/login/password' || url.pathname === '/signup/password') && request.method === 'POST') {
      if (!passwordRpcConfigured) return json(404, { error: 'not_found' });
      const register = url.pathname === '/signup/password';
      const state = split(one(url.searchParams, 'state')), browser = cookieValue(request);
      if (!state || !opaque.test(browser)) return json(400, { error: 'invalid_request' });
      const contentLength = Number(request.headers.get('content-length') || '0');
      if (contentLength > 4096) return json(400, { error: 'invalid_request' });
      const form = new URLSearchParams(await request.text());
      const email = one(form, 'email').trim().toLowerCase();
      const password = one(form, 'password');
      const name = one(form, 'name').trim().slice(0, 160);
      const baseAction = `${register ? '/signup/password' : '/login/password'}?state=${encodeURIComponent(state.join('.'))}`;
      let action = carryLang(baseAction, language);
      let flowLanguage = language;
      let err = workerErrors(flowLanguage);
      const formError = (message) => passwordPage(200, register ? signupFormPage(action, message, flowLanguage) : loginFormPage(action, message, flowLanguage), flowLanguage);
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || email.length > 255 || password.length < 1 || password.length > 128 ||
          (register && /[\x00-\x1f\x7f]/.test(name))) {
        return formError(register ? err.emailPasswordFormat : err.emailPasswordMissing);
      }
      // #7789: a request without the address header shares the conservative
      // 'unknown' budget instead of bypassing the gates. A failed login only
      // charges the day budget of the address that made it; a refused
      // signup counts against the hourly budget of the same address.
      const sourceHeader = request.headers.get('cf-connecting-ip');
      const source = sourceHeader || 'unknown';
      const trusted = await isTrustedSource(sourceHeader, trustedHashes);
      console.log(JSON.stringify({ auth_stage: 'password_login_ip_budget', trusted_source: trusted ? 'yes' : 'no' }));
      const failureDay = Math.floor(current / 86400);
      const tooMany = () => htmlPage(429, messagePage(err.tooManyAttempts, flowLanguage));
      if (register && !await allowWindowAttempt(stateFor, 'signup-gate', source, current, 3600, SIGNUP_HOURLY)) return tooMany();
      // 대표 결정 2026-11-25: 신뢰 출발지는 IP 단위 실패 한도(카운트·거절)만
      // 건너뛴다. 계정 단위 잠금(beginPasswordAttempt)과 속도 제한은 그대로다.
      if (!register && !trusted && await stateFor('password-login-gate').loginFailureBudget({ source, day: failureDay }) > LOGIN_FAILURE_DAILY) return tooMany();
      if (!await allowPasswordAttempt(stateFor, source, current)) return tooMany();
      const attempt = await diagnosed('password_attempt_failed', async () =>
        stateFor(state[0]).beginPasswordAttempt({ stateDigest: await digest(state[1]), browserDigest: await digest(browser), now: current, maxAttempts: 5 }));
      if (!attempt.ok && attempt.reason === 'exhausted') {
        return htmlPage(429, messagePage(err.attemptsExceeded, flowLanguage));
      }
      if (!attempt.ok) return json(400, { error: 'invalid_request' });
      flowLanguage = storedLanguage(language, attempt.login?.lt_lang);
      err = workerErrors(flowLanguage);
      action = carryLang(baseAction, flowLanguage);
      // The pending login record already carries the validated client and its
      // redirect/PKCE values, so a form error re-renders the same skin without a
      // new lookup and without trusting anything from the submitted form except
      // the cosmetic lt_theme value.
      const brand = resolveBrand(attempt.login?.client, attempt.login?.lt_variant);
      const theme = resolveTheme(brand, one(form, 'lt_theme'));
      const carry = new URLSearchParams({
        client_id: attempt.login.client, redirect_uri: attempt.login.redirect,
        state: attempt.login.service_state, code_challenge: attempt.login.service_challenge,
        code_challenge_method: 'S256',
      });
      if (brand) carry.set('lt_theme', theme);
      if (brand?.variant) carry.set('variant', brand.variant);
      const returnHref = serviceHomeHref(brand, clients[attempt.login.client], attempt.login.redirect);
      if (flowLanguage.carry && !carry.get('lang')) carry.set('lang', flowLanguage.locale);
      const errorPage = (message) => passwordPage(200, register
        ? (brand
          ? brandSignupPage({ brand, theme, lang: flowLanguage.locale, formAction: action, loginHref: carryLang(`/login?${carry}`, flowLanguage), message, carry: carry.toString(), returnHref })
          : signupFormPage(action, message, flowLanguage, carryLang(`/login?${carry}`, flowLanguage), carry.toString()))
        : (brand
          ? brandLoginPage({ brand, theme, lang: flowLanguage.locale, formAction: action, signupHref: carryLang(`/signup?${carry}`, flowLanguage), message, showGoogle: false, returnHref })
          : loginFormPage(action, message, flowLanguage, carryLang(`/signup?${carry}`, flowLanguage))), flowLanguage);
      // #7818: the 14-or-older confirmation gates every email signup.
      if (register) {
        const refused = signupAgeGateResponse({ form, language: flowLanguage, action, variant: brand?.variant, returnHref, render: (body) => passwordPage(200, body, flowLanguage) });
        if (refused) return refused;
      }
      const registry = stateFor('google-account-registry');
      const passwordFingerprint = await passwordIdentityFingerprint(identityKey, email);
      const ownershipUnproven = () => errorPage(recoveryEnabled ? recoveryStrings(flowLanguage.locale, findEnabled).refused : register
        ? err.signupAccountExists
        : err.loginAccountUnknown);
      // #7551: a signup never attaches to a live account; checked before the
      // Chat credential is created so a refused signup leaves nothing behind.
      if (register && await registry.passwordBindingRefused({ fingerprint: passwordFingerprint, epoch: '', register: true })) {
        return ownershipUnproven();
      }
      // Prove deletion before touching the credential: a deleted identity is a
      // distinct outcome from a wrong password, and it must not mint a new sub_.
      if (!register && await registry.identityIsDeleted({ fingerprint: passwordFingerprint })) {
        return errorPage(err.accountDeletedSignup);
      }
      if (register) {
        try {
          await flushPendingChatDeletions(registry);
        } catch {
          return htmlPage(503, messagePage(err.unavailable, flowLanguage));
        }
      }
      const rpcPath = register ? '/internal/password-register' : '/internal/password-verify';
      const payload = register ? { email, password, name } : { email, password };
      const rpcBody = encoder.encode(JSON.stringify(payload));
      let response;
      try {
        response = await fetcher(passwordRpcOrigin.replace(/\/+$/, '') + rpcPath, { method: 'POST', redirect: 'manual', headers: await passwordRpcHeaders(passwordRpcSecret, rpcPath, rpcBody, current), body: rpcBody });
      } catch {
        return htmlPage(503, messagePage(err.connectFailed, flowLanguage));
      }
      if (response.status !== 200) {
        if (response.status === 401 && !register) {
          // #7789: only a refused credential charges the day budget; a trusted
          // source never charges it (its rejection is skipped above as well).
          if (!trusted) await stateFor('password-login-gate').loginFailureBudget({ source, day: failureDay, charge: true });
          return errorPage(err.invalidCredentials);
        }
        let code = '';
        try { code = String((await response.json())?.error?.code || ''); } catch { /* status-only fallback */ }
        if (response.status === 409 || code === 'account_exists') return errorPage(recoveryEnabled ? recoveryStrings(flowLanguage.locale, findEnabled).refused : err.emailInUse);
        if (response.status === 400 && code.startsWith('invalid_')) return errorPage(err.invalidInput);
        return htmlPage(503, messagePage(err.unavailable, flowLanguage));
      }
      let data;
      try { data = await response.json(); } catch { return htmlPage(503, messagePage(err.unavailable, flowLanguage)); }
      if (data?.ok !== true || !/^usr_[A-Za-z0-9_-]{1,79}$/.test(data.product_user_id ?? '') ||
          !CREDENTIAL_EPOCH.test(data.credential_epoch ?? '')) {
        return htmlPage(503, messagePage(err.unavailable, flowLanguage));
      }
      const credentialEpoch = data.credential_epoch;
      if (await registry.passwordBindingRefused({ fingerprint: passwordFingerprint, epoch: credentialEpoch, register })) {
        return ownershipUnproven();
      }
      if (register) await registry.clearIdentityDeletion({ fingerprint: passwordFingerprint });
      const pending = await diagnosed('login_state_read_failed', async () =>
        stateFor(state[0]).consumeLogin({ stateDigest: await digest(state[1]), browserDigest: await digest(browser), now: current }));
      if (!pending) return json(400, { error: 'invalid_callback' });
      if (!clients[pending.client]?.redirect_uris?.includes(pending.redirect)) return json(400, { error: 'invalid_callback' });
      // #7818 PR 2: an account created before PR 1 has no confirmation row.
      // Ask once here, after the credential is proven and before the code.
      const finalLanguage = storedLanguage(flowLanguage, pending.lt_lang);
      if (!register && await registry.ageConfirmedAt({ fingerprint: passwordFingerprint }) === null) {
        return passwordAgeConfirmStart({ request, current, pending, stateKey: state[0], browser, fingerprint: passwordFingerprint, userId: data.product_user_id, subject: email, credentialEpoch, language: finalLanguage });
      }
      return finishPasswordLogin({
        request, current, pending, stateKey: state[0], fingerprint: passwordFingerprint,
        userId: data.product_user_id, subject: email, credentialEpoch, register,
        email, brand, theme, lang: finalLanguage.locale, language: finalLanguage,
      });
    }
    if (url.pathname === '/oauth/google/callback' && request.method === 'GET') {
      const state = split(one(url.searchParams, 'state')), browser = cookieValue(request), code = one(url.searchParams, 'code');
      if (!state || !opaque.test(browser) || !code) return json(400, { error: 'invalid_callback' });
      const pending = await diagnosed('login_state_read_failed', async () => stateFor(state[0]).consumeLogin({ stateDigest: await digest(state[1]), browserDigest: await digest(browser), now: current }));
      if (!pending) return json(400, { error: 'invalid_callback' });
      if (!clients[pending.client]?.redirect_uris?.includes(pending.redirect)) return json(400, { error: 'invalid_callback' });
      const callbackLanguage = storedLanguage(language, pending.lt_lang);
      const googleToken = await diagnosed('google_token_exchange_failed', async () => {
        const response = await diagnosed('google_fetch_failed', () => fetcher('https://oauth2.googleapis.com/token', { method: 'POST', redirect: 'manual', headers: { 'content-type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ client_id: googleClientId, client_secret: googleClientSecret, redirect_uri: CALLBACK, grant_type: 'authorization_code', code, code_verifier: pending.google_verifier }) }));
        if (!response.ok) {
          console.error(JSON.stringify({ auth_stage: 'google_token_exchange_failed', status: response.status }));
          throw new Error('google token endpoint failed');
        }
        return diagnosed('google_response_parse_failed', () => response.json());
      });
      const identity = await diagnosed('google_id_token_verification_failed', async () => {
        const keyResponse = await fetcher('https://www.googleapis.com/oauth2/v3/certs', { redirect: 'manual' });
        if (!keyResponse.ok) throw new Error('google keys unavailable');
        return verifyGoogleIdToken({ token: googleToken.id_token, jwks: await keyResponse.json(), clientId: googleClientId, nonce: pending.google_nonce, now: now(), profile: profileClaimAllowlist(clients[pending.client]).length > 0 });
      });
      if (await identityDeletedWithPendingCleanup({ registry: stateFor('google-account-registry'), fingerprint: await identityFingerprint(identityKey, identity.sub), flushPending: flushPendingChatDeletions })) {
        return deletedGoogleAccountResponse(callbackLanguage);
      }
      const fingerprint = await identityFingerprint(identityKey, identity.sub);
      const userId = await googleProductUserId(identity.sub);
      // #7818 PR 2: a first Google account, or an older account that never
      // confirmed, answers the same gate before anything is created or resumed.
      if (await stateFor('google-account-registry').ageConfirmedAt({ fingerprint }) === null) {
        return googleAgeConfirmStart({ request, current, pending, stateKey: state[0], browser, subject: identity.sub, fingerprint, userId, profile: identity.profile, language: callbackLanguage });
      }
      return finishGoogleLogin({ request, current, pending, subject: identity.sub, userId, fingerprint, profile: identity.profile, stateKey: state[0], language: callbackLanguage });
    }
    if ((url.pathname === '/token' || url.pathname === '/logout') && request.method === 'POST') {
      const bodyStarted = performance.now();
      const params = new URLSearchParams(await request.text());
      const id = one(params, 'client_id'), client = clients[id];
      if (tokenTiming) tokenTiming.bodyParseMs = performance.now() - bodyStarted;
      if (!client || client.id !== id) return json(401, { error: 'invalid_client' });
      const clientAuthStarted = performance.now();
      try { await verifyClient(params, client, current); } catch { return json(401, { error: 'invalid_client' }); }
      finally { if (tokenTiming) tokenTiming.clientAuthMs = performance.now() - clientAuthStarted; }
      let subject, accountId, object, sessionId, profile, amr = ['google'], nextSecret = random();
      if (url.pathname === '/token' && one(params, 'grant_type') === 'authorization_code') {
        const code = split(one(params, 'code')), verifier = one(params, 'code_verifier'), returnTo = one(params, 'redirect_uri');
        if (!code || !opaque.test(verifier) || !client.redirect_uris.includes(returnTo)) return json(400, { error: 'invalid_grant' });
        object = code[0]; sessionId = random();
        const codeExchangeStarted = performance.now();
        const result = await diagnosed('session_storage_failed', async () => stateFor(object).exchangeCode({ codeDigest: await digest(code[1]), client: id, redirect: returnTo, challenge: await digest(verifier), now: current, id: sessionId, expires: current + 30 * 24 * 3600, refreshDigest: await digest(nextSecret) }));
        if (tokenTiming) tokenTiming.codeExchangeMs = performance.now() - codeExchangeStarted;
        if (!result) return json(400, { error: 'invalid_grant' });
        subject = result.subject;
        accountId = result.accountId;
        amr = result.amr === 'pwd' ? ['pwd'] : ['google'];
        const profileStarted = performance.now();
        try {
          const indexed = await stateFor('google-account-registry').indexAccountSession({
            accountId, objectId: object, sessionId, expires: current + 30 * 24 * 3600, now: current,
          });
          if (indexed !== true) throw new Error('session_index_failed');
        } catch (error) {
          try { await stateFor(object).forceRevokeForAccountDeletion({ id: sessionId }); } catch { /* fail closed */ }
          throw error;
        }
        const fields = profileClaimAllowlist(client);
        if (fields.length) {
          if (typeof result.encryptedProfile !== 'string') throw new Error('profile unavailable');
          const [iv, cipher, extra] = result.encryptedProfile.split('.');
          if (!iv || !cipher || extra !== undefined) throw new Error('invalid profile');
          const aad = encoder.encode(`profile:${id}:${await digest(code[1])}`);
          const plain = await crypto.subtle.decrypt({name:'AES-GCM',iv:un64(iv),additionalData:aad}, refreshKey, un64(cipher));
          profile = verifiedIssuedProfile(JSON.parse(new TextDecoder().decode(plain)), fields);
        }
        if (tokenTiming) tokenTiming.profileMs = performance.now() - profileStarted;
      } else {
        const token = one(params, 'refresh_token').split('.');
        if (token.length !== 3 || !token.every(x => opaque.test(x))) return json(400, { error: 'invalid_grant' });
        [object, sessionId] = token;
        if (url.pathname === '/logout') {
          const revoked = await stateFor(object).revoke({ id: sessionId, client: id, digest: await digest(token[2]), now: current });
          return revoked ? json(200, { ok: true }) : json(400, { error: 'invalid_grant' });
        }
        if (one(params, 'grant_type') !== 'refresh_token') return json(400, { error: 'invalid_grant' });
        const oldDigest = await digest(token[2]);
        const snapshot = await stateFor(object).inspectRefresh({ id: sessionId, client: id, digest: oldDigest, now: current });
        if (!snapshot) return json(400, { error: 'invalid_grant' });
        const account = await stateFor('google-account-registry').accountById(snapshot.account_id);
        if (!account || account.state !== 'active') return json(400, { error: 'invalid_grant' });
        const refreshAmr = snapshot.amr === 'pwd' ? ['pwd'] : ['google'];
        const access = await issueAccessToken({ key: signingKey, kid: signingKid, issuer: ORIGIN, audience: id, subject: snapshot.subject, accountId: snapshot.account_id, sessionId, now: current, amr: refreshAmr, accountCreatedAt: await accountCreatedAtFor(snapshot.account_id) });
        const response = { access_token: access, token_type: 'Bearer', expires_in: 900, refresh_token: `${object}.${sessionId}.${nextSecret}` };
        const iv = crypto.getRandomValues(new Uint8Array(12)), aad = encoder.encode(`${id}:${sessionId}`);
        const cipher = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: aad }, refreshKey, encoder.encode(JSON.stringify(response)));
        const result = await stateFor(object).rotate({ id: sessionId, client: id, digest: oldDigest, replacement: await digest(nextSecret), encryptedResult: `${b64(iv)}.${b64(new Uint8Array(cipher))}`, now: current });
        if (!result.ok) return json(400, { error: 'invalid_grant' });
        const currentAccount = await stateFor('google-account-registry').accountById(result.accountId);
        if (!currentAccount || currentAccount.state !== 'active') return json(400, { error: 'invalid_grant' });
        const [storedIv, storedCipher] = result.encryptedResult.split('.');
        const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: un64(storedIv), additionalData: aad }, refreshKey, un64(storedCipher));
        return json(200, JSON.parse(new TextDecoder().decode(plain)));
      }
      const tokenSignStarted = performance.now();
      const access = await issueAccessToken({ key: signingKey, kid: signingKid, issuer: ORIGIN, audience: id, subject, accountId, sessionId, now: current, amr, accountCreatedAt: await accountCreatedAtFor(accountId) });
      if (tokenTiming) tokenTiming.tokenSignMs = performance.now() - tokenSignStarted;
      const response = { access_token: access, token_type: 'Bearer', expires_in: 900, refresh_token: `${object}.${sessionId}.${nextSecret}` };
      if (profile) { response.account_id = accountId; response.profile = profile; }
      Object.assign(response, await emailAssertionField({
        clientId: id, secret: emailAssertionKey, profile, sub: accountId, now: current,
      }));
      return finishTokenTiming(json(200, response), tokenTiming, id);
    }
    return json(404, { error: 'not_found' });
  }
  return { async fetch(request) {
    try {
      const url = new URL(request.url);
      const language = requestLanguage(request, url);
      const response = await app(request, url, language);
      return withLanguageCookie(response, language);
    } catch { return json(503, { error: 'authentication_unavailable' }); }
  } };
}

export const AUTH_STATE_METHODS = new Set(['createLogin', 'consumeLogin', 'beginPasswordAttempt', 'claimAssertion', 'loginFailureBudget', 'resetLoginFailureBudget', 'createCode', 'exchangeCode', 'inspectRefresh', 'rotate', 'revoke', 'forceRevokeForAccountDeletion', 'indexAccountSession', 'beginAccountDeletion', 'indexedAccountSessions', 'releaseAccountDeletion', 'finalizeAccountDeletion', 'pruneAccountDeletionAudit', 'nextAccountDeletionAuditExpiry', 'resolveAccount', 'accountById', 'accountCreatedAt', 'ageConfirmedAt', 'putAccount', 'createAgeConfirmation', 'readAgeConfirmation', 'consumeAgeConfirmation', 'claimAgeConfirmation', 'releaseAgeConfirmation', 'recordAgeConfirmationResult', 'readAgeConfirmationResult', 'setAccountStatus', 'identityIsDeleted', 'clearIdentityDeletion', 'recordAccountChatUsers', 'accountIdsForChatUser', 'pendingChatAccountDeletions', 'completeChatAccountDeletion', 'passwordBindingRefused', 'emailRecoveryCandidate', 'completeEmailRecovery', 'passwordEmailConfirmed', 'reserveEmailConfirmation', 'recordEmailConfirmationToken', 'completeEmailConfirmation', 'emailConfirmationBackfill', 'getCurrentBookmark', 'onNextSessionRestoreBookmark', 'abort', 'confirmPersonaKeyEmail', 'rollbackConfirmationAdoption']);
async function revokeMappedAccountSessionsWith({ registry, stateFor, productUserId, except }) {
  try {
    for (const accountId of await registry.accountIdsForChatUser({ productUserId })) {
      if (accountId === except) continue;
      const account = await registry.accountById(accountId);
      if (!account || account.state !== 'active') continue;
      const sessions = await registry.indexedAccountSessions({ accountId });
      if (!Array.isArray(sessions)) return false;
      for (const row of sessions) {
        if (!row || !opaque.test(row.object_id ?? '') || !opaque.test(row.session_id ?? '')) return false;
        if (await stateFor(row.object_id).forceRevokeForAccountDeletion({ id: row.session_id }) !== true) return false;
      }
    }
    return true;
  } catch { return false; }
}

async function completeEmailRecoveryWith({ registry, stateFor, env, recoveryFetcher, token, newPassword, now }) {
  if (!recoverySwitch(env.PADIEM_AUTH_EMAIL_RECOVERY_ENABLED)) return { status: 404 };
  if (!validRecoveryToken(token) || typeof newPassword !== 'string' || newPassword.length > 128 || !Number.isSafeInteger(now)) return { status: 400 };
  const rpc = (action, payload) => recoveryRpc({
    secret: env.PADIEM_AUTH_PASSWORD_RPC_SECRET, origin: env.PADIEM_CHAT_PASSWORD_RPC_ORIGIN,
    fetcher: recoveryFetcher, now,
  }, action, payload);
  const response = await rpc('inspect', { token, new_password: newPassword });
  if (response.status !== 200) {
    const failure = await response.json();
    if (response.status === 400 && failure?.error?.code === 'invalid_password') return { status: 400, error: 'password_recovery_password_invalid' };
    return { status: response.status >= 500 ? 503 : 400 };
  }
  const proof = await response.json();
  if (proof?.ok !== true || !validRecoveryEmail(proof.email) || proof.email !== proof.email.trim().toLowerCase() ||
      !/^sub_[A-Za-z0-9_-]+$/.test(proof.account_id ?? '') || !CREDENTIAL_EPOCH.test(proof.credential_epoch ?? '')) return { status: 400 };
  const reset = proof.mode === 'reset';
  if (reset && (!recoverySwitch(env.PADIEM_AUTH_PASSWORD_FIND_ENABLED) || !/^usr_[0-9a-f]{32}$/.test(proof.product_user_id ?? ''))) return { status: 400 };
  const bytes = un64(env.PADIEM_AUTH_IDENTITY_HMAC_KEY);
  if (bytes.length !== 32) throw new Error('identity_key_unavailable');
  const key = await crypto.subtle.importKey('raw', bytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const fingerprint = await passwordIdentityFingerprint(key, proof.email);
  const candidate = await registry.emailRecoveryCandidate(reset ? { fingerprint, now, mode: 'reset' } : { fingerprint, now });
  if (!candidate || candidate.account_id !== proof.account_id || candidate.credential_epoch !== proof.credential_epoch) return { status: 400 };
  const availability = await rpc('status', { email: proof.email });
  if (availability.status !== 200) return { status: 503 };
  const current = await availability.json();
  if (current?.ok !== true || (reset ? current.present !== true : current.available !== true)) return { status: 400 };
  const prepared = await prepareAccountDeletion(registry, stateFor, { accountId: candidate.account_id, now });
  if (!prepared.ok) return { status: 503 };
  try {
    if (reset && !await revokeMappedAccountSessionsWith({ registry, stateFor, productUserId: proof.product_user_id, except: candidate.account_id })) return { status: 503 };
    const completed = await rpc('complete', { token, new_password: newPassword, account_id: candidate.account_id, credential_epoch: candidate.credential_epoch });
    const answer = await completed.json();
    if (completed.status === 400 && answer?.error?.code === 'invalid_password') return { status: 400, error: 'password_recovery_password_invalid' };
    if (completed.status !== 200) return { status: completed.status >= 500 ? 503 : 400 };
    if (answer?.ok !== true || !/^usr_[0-9a-f]{32}$/.test(answer.product_user_id ?? '') ||
        answer.account_id !== candidate.account_id || answer.credential_epoch !== candidate.credential_epoch) return { status: 503 };
    if (reset && answer.product_user_id !== proof.product_user_id) return { status: 503 };
    return { ok: true };
  } finally {
    await registry.releaseAccountDeletion({ accountId: candidate.account_id, lockToken: prepared.lockToken });
  }
}

export class AuthStateObject extends AuthState {
  constructor(state, env, { recoveryFetcher = fetch, recoveryStateFor = (name) => durableStateBindingFor(env)(name), deletedAccountCleanup = null } = {}) {
    super(state, { lazySchema: Boolean(state.id) }); this.state = state; this.env = env;
    this.recoveryFetcher = recoveryFetcher; this.recoveryStateFor = recoveryStateFor; this.deletedAccountCleanup = deletedAccountCleanup;
  }
  async getCurrentBookmark() {
    if (typeof this.storage.getCurrentBookmark !== 'function') throw new Error('pitr_unavailable');
    return this.storage.getCurrentBookmark();
  }
  async onNextSessionRestoreBookmark(bookmark) {
    if (typeof this.storage.onNextSessionRestoreBookmark !== 'function') throw new Error('pitr_unavailable');
    return this.storage.onNextSessionRestoreBookmark(bookmark);
  }
  async abort() {
    if (typeof this.state.abort !== 'function') throw new Error('pitr_restart_unavailable');
    return this.state.abort();
  }
  rollbackConfirmationAdoption({ runId, confirmedAt, apply = false }) {
    return restoreConfirmationAdoption(this, { runId, confirmedAt, apply });
  }
  // The one judgment for a mailed proof. 'restore' (#7606) brings back the
  // credential of a Chat-only withdrawal; 'reset' (#7679 password find) changes
  // the password of a live credential and exists only while its switch is on.
  // Both need a live, unblocked, undeleted account that was linked with a
  // password, and at least one product still using it.
  async emailRecoveryCandidate({ fingerprint, now, mode = 'restore' }) {
    if (!recoverySwitch(this.env.PADIEM_AUTH_EMAIL_RECOVERY_ENABLED)) return null;
    if (mode !== 'restore' && !(mode === 'reset' && recoverySwitch(this.env.PADIEM_AUTH_PASSWORD_FIND_ENABLED))) return null;
    const candidate = this.passwordRecoveryAccount({ fingerprint, now });
    if (!candidate || !CREDENTIAL_EPOCH.test(candidate.credential_epoch)) return null;
    // A surviving common account has another active product link. A stale
    // auth mapping after last-link deletion is not proof that it survived.
    const result = plainRpc(await this.env.IDENTITY_AUTHORITY.list_active_product_links_for_subject({ canonical_subject_id: candidate.account_id }));
    const links = Array.isArray(result) ? result : result?.ok === true ? result.links : null;
    // A restoration needs the Chat link to be gone; a password change does not.
    if (!Array.isArray(links) || !links.length || links.some(link => !link || link.state !== 'active' || typeof link.product_id !== 'string' || (mode === 'restore' && link.product_id === 'b62'))) return null;
    return candidate;
  }
  // #7679: a password change ends the sessions of every other common account
  // this Chat user is recorded under, the same set the signed revoke route
  // covers for Chat's own password change (#7078). The proven account itself
  // is revoked under its lock by prepareAccountDeletion.
  async revokeMappedAccountSessions(input) {
    return revokeMappedAccountSessionsWith({ registry: this, stateFor: this.recoveryStateFor, ...input });
  }
  async completeEmailRecovery(input) {
    return this.state.blockConcurrencyWhile(() => completeEmailRecoveryWith({
      registry: this, stateFor: this.recoveryStateFor, env: this.env,
      recoveryFetcher: this.recoveryFetcher, ...input,
    }));
  }
  async createCode(input) {
    if (input.encryptedProfile) await this.storage.setAlarm(input.expires * 1000);
    return super.createCode(input);
  }
  async alarm() {
    const now = Math.floor(Date.now() / 1000);
    const tables = new Set(this.sql.exec("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('code_profiles','account_deletion_audit')").toArray().map(row => row.name));
    if (tables.has('code_profiles')) this.clearExpiredProfiles(now);
    if (tables.has('account_deletion_audit')) this.pruneAccountDeletionAudit({ now });
    const next = tables.has('account_deletion_audit') ? this.nextAccountDeletionAuditExpiry() : null;
    if (next && typeof this.storage.setAlarm === 'function') await this.storage.setAlarm(Math.max(Date.now() + 1000, next * 1000));
  }
  async beginAccountDeletion(input) {
    const locked = super.beginAccountDeletion(input);
    if (locked && typeof this.env?.IDENTITY_AUTHORITY?.list_active_product_links_for_subject === 'function') {
      try {
        const result = plainRpc(await this.env.IDENTITY_AUTHORITY.list_active_product_links_for_subject({ canonical_subject_id: input.accountId }));
        const links = Array.isArray(result?.links) ? result.links : (Array.isArray(result) ? result : []);
        const productUserIds = links.map(link => link?.product_user_id).filter(id => typeof id === 'string' && /^usr_[A-Za-z0-9_-]{1,79}$/.test(id));
        if (productUserIds.length) this.recordAccountChatUsers({ accountId: input.accountId, productUserIds });
      } catch { /* prepare never fails on optional link snapshot */ }
    }
    return locked;
  }
  async finalizeAccountDeletion(input) {
    const finalized = super.finalizeAccountDeletion(input);
    if (finalized) {
      const next = this.nextAccountDeletionAuditExpiry();
      if (next && typeof this.storage.setAlarm === 'function') await this.storage.setAlarm(Math.max(Date.now() + 1000, next * 1000));
    }
    return finalized;
  }
  async recoverDeletedAccount(accountId, now) {
    let stage = 'account_deletion_record_check';
    let prepared;
    try {
      const decision = plainRpc(await this.env.COMMON_LOGIN_DELETION_RECORD.resolve_subject_removed_by_account_deletion({ canonical_subject_id: accountId }));
      if (decision?.ok !== true || decision?.removed_by_account_deletion !== true) {
        console.error(JSON.stringify({ auth_stage: stage }));
        return false;
      }
      stage = 'account_deletion_recovery_prepare';
      // Use this registry directly: a fetch to this same DO would deadlock
      // while resolveAccount holds blockConcurrencyWhile.
      prepared = await prepareAccountDeletion(this, this.recoveryStateFor, { accountId, now });
      if (!prepared.ok) throw new Error('account_deletion_prepare_failed');
      stage = 'account_deletion_recovery_finalize';
      const accountIdHash = await digestHex(accountId);
      const completed = await this.finalizeAccountDeletion({ accountId, accountIdHash, lockToken: prepared.lockToken, now });
      if (completed !== true) throw new Error('account_deletion_finalize_failed');
      if (this.deletedAccountCleanup) {
        stage = 'account_deletion_recovery_cleanup_handoff';
        const handoff = await this.deletedAccountCleanup({ accountIdHash });
        if (handoff?.state !== 'deleted' || !/^[0-9a-f]{64}$/.test(handoff.accountIdHash ?? '')) throw new Error('account_deletion_cleanup_handoff_invalid');
        console.log(JSON.stringify({ auth_stage: 'account_deletion_recovery_local_complete' }));
        return handoff;
      }
      stage = 'account_deletion_recovery_chat_cleanup';
      await chatDeletionFlusher({ passwordRpcSecret: this.env.PADIEM_AUTH_PASSWORD_RPC_SECRET, passwordRpcOrigin: this.env.PADIEM_CHAT_PASSWORD_RPC_ORIGIN, now: () => now })(this, accountIdHash);
      console.log(JSON.stringify({ auth_stage: 'account_deletion_recovery_complete' }));
      return DELETED_ACCOUNT;
    } catch {
      if (prepared?.ok) {
        try { await this.releaseAccountDeletion({ accountId, lockToken: prepared.lockToken }); }
        catch { console.error(JSON.stringify({ auth_stage: 'account_deletion_recovery_abort' })); }
      }
      console.error(JSON.stringify({ auth_stage: stage }));
      return false;
    }
  }
  async resolveAccount({ fingerprint, productId, userId, subject, provider = 'google', now = Math.floor(Date.now() / 1000), allowRecreate = false, credentialEpoch = null, register = false, ageConfirmedAt = null }) {
    // DO serialization prevents two concurrent first logins from issuing two
    // authority calls or binding one fingerprint to different accounts.
    return this.state.blockConcurrencyWhile(async () => {
      if (!allowRecreate && this.identityIsDeleted({ fingerprint })) throw new Error('identity_deleted');
      if (provider === 'password') {
        // #7551: re-checked under the same serialization that binds.
        if (typeof credentialEpoch !== 'string' || !credentialEpoch) throw new Error('credential_epoch_required');
        if (this.passwordBindingRefused({ fingerprint, epoch: credentialEpoch, register })) throw new Error('identity_ownership_unproven');
      }
      const result = await this.resolveAccountUnchecked({ fingerprint, productId, userId, subject, provider, now, ageConfirmedAt });
      if (provider === 'password') this.recordPasswordCredentialEpoch({ fingerprint, epoch: credentialEpoch });
      return result;
    });
  }
  async resolveAccountUnchecked({ fingerprint, productId, userId, subject, provider, now, ageConfirmedAt = null }) {
    const current = this.accountByFingerprint(fingerprint);
    if (current && (current.state !== 'active' || productId !== 'b62')) {
      if ((productId === 'b62' || provider === 'password') && typeof userId === 'string' && /^usr_[A-Za-z0-9_-]{1,79}$/.test(userId)) {
        this.recordAccountChatUsers({ accountId: current.account_id, productUserIds: [userId] });
      }
      logAccountCheck(productId, provider, true, 'skipped_known');
      return current;
    }
    const mode = accountProvisioningMode(this.env.PADIEM_AUTH_ACCOUNT_ISSUER_MODE);
    if (mode === 'on' && current) {
      if ((productId === 'b62' || provider === 'password') && typeof userId === 'string' && /^usr_[A-Za-z0-9_-]{1,79}$/.test(userId)) {
        this.recordAccountChatUsers({ accountId: current.account_id, productUserIds: [userId] });
      }
      logAccountCheck(productId, provider, true, 'skipped_known');
      return current;
    }

    let issued = null;
    if (mode === 'on') {
      // Issue first, then use the legacy product-link RPC only as a connection.
      // A failed registration fails closed before any local account row is written.
      issued = await diagnosed('identity_subject_registration_failed', () => registerAccountProposal({
        authority: this.env.IDENTITY_AUTHORITY,
        authProvider: provider,
        providerSubject: subject,
        proposal: accountProposal(),
      }));
    }

    let checked = 'failed';
    const linked = await diagnosed('identity_authority_rpc_failed', async () => {
      const request = { product_id: productId, product_user_id: userId, auth_provider: provider, provider_subject: subject };
      if (current) request.expected_canonical_subject_id = current.account_id;
      let raw;
      try {
        raw = await withIdentityRpcTimeout(
          this.env.IDENTITY_AUTHORITY.resolve_or_create_product_link(request),
          identityRpcTimeoutMs(this.env),
        );
      } catch (error) {
        // #9455: closed outcome words only - never a message or identifier.
        const outcome = error?.name === 'IdentityRpcTimeout' ? 'timeout'
          : error?.name === 'NetworkConnectionLost' ? 'disconnected' : 'threw';
        console.error(JSON.stringify({ auth_stage: 'identity_authority_rpc_error', product: productId, outcome }));
        throw error;
      }
      const result = plainRpc(raw);
      if (result?.ok !== true || result?.link?.state !== 'active' || result?.link?.product_id !== productId || result?.link?.product_user_id !== userId || !/^sub_[A-Za-z0-9_-]+$/.test(result?.link?.canonical_subject_id ?? '')) {
        // Only the authority's closed error code and the product id: no subject, fingerprint or user id.
        const code = typeof result?.error?.code === 'string' && /^[a-z0-9_]{1,64}$/.test(result.error.code) ? result.error.code : (result?.ok === true ? 'link_shape_mismatch' : 'unknown');
        const shape = result === null ? 'null' : typeof result === 'object' ? (result.constructor?.name || 'object') + ':' + Object.keys(result).sort().join(',') : typeof result;
        const errorKeys = result && typeof result.error === 'object' && result.error ? Object.keys(result.error).sort().join(',') : '';
        console.error(JSON.stringify({ auth_stage: 'identity_authority_rejected', product: productId, code, shape, error_keys: errorKeys, expected_subject_sent: Boolean(current) }));
        checked = 'rejected';
        const recovered = provider === 'google' && productId === 'b62' && current && result?.ok === false && code === 'identity_rebind_forbidden'
          ? await this.recoverDeletedAccount(current.account_id, now)
          : false;
        if (recovered) return recovered;
        throw new Error('identity authority failed');
      }
      checked = 'called';
      return result;
    }).finally(() => logAccountCheck(productId, provider, Boolean(current), checked));
    if (linked?.state === 'deleted') return linked;
    if (current && current.account_id !== linked.link.canonical_subject_id) throw new Error('identity_conflict');

    if (mode === 'on') {
      if (issued.accountId !== linked.link.canonical_subject_id) throw new Error('identity_conflict');
    } else if (mode === 'shadow') {
      try {
        const compared = await registerAccountProposal({
          authority: this.env.IDENTITY_AUTHORITY,
          authProvider: provider,
          providerSubject: subject,
          proposal: accountProposal(),
        });
        const matches = compared.accountId === linked.link.canonical_subject_id;
        logProvisioningShadow(productId, provider, Boolean(current), matches ? 'match' : 'mismatch');
        if (matches) issued = compared;
      } catch {
        // Shadow observations never change today's accepted answer or expose an id.
        logProvisioningShadow(productId, provider, Boolean(current), 'registration_rejected');
      }
    }
    return diagnosed('account_mapping_storage_failed', async () => this.putAccount({
      fingerprint,
      accountId: linked.link.canonical_subject_id,
      ...(issued ? { accountCreatedAt: issued.accountCreatedAt } : {}),
      ...(ageConfirmedAt !== null ? { ageConfirmedAt } : {}),
      productUserId: (productId === 'b62' || provider === 'password') ? userId : undefined,
      now,
    }));
  }
  async fetch(request) {
    const action = new URL(request.url).pathname.slice(1);
    if (request.method !== 'POST' || !AUTH_STATE_METHODS.has(action)) return json(404, { error: 'not_found' });
    if (['emailRecoveryCandidate', 'completeEmailRecovery'].includes(action) && !recoverySwitch(this.env.PADIEM_AUTH_EMAIL_RECOVERY_ENABLED)) return json(404, { error: 'not_found' });
    // #9475 follow-up: passwordEmailConfirmed only reads an already recorded
    // confirmation, so login must reach it even while the signup mail switch
    // is off. The mail-writing methods stay behind the switch.
    if (['reserveEmailConfirmation', 'recordEmailConfirmationToken', 'completeEmailConfirmation'].includes(action) && !recoverySwitch(this.env.PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED)) return json(404, { error: 'not_found' });
    try {
      this._ensureSchemaFor(action);
      return json(200, { value: (await this[action](await request.json())) ?? null });
    } catch (error) {
      // #9455: the method name (closed set) and the error's own name only.
      // Never a message, value, fingerprint or token.
      const name = typeof error?.name === 'string' ? error.name.slice(0, 64) : 'Error'; // tier-limit-keep: 1 error names are code-defined and capped for log safety
      console.error(JSON.stringify({ auth_stage: 'auth_state_failure', action, error: name }));
      return json(500, { error: 'state_failure' });
    }
  }
}

export default {
  async fetch(request, env, ctx) {
    try {
      const path = new URL(request.url).pathname;
      if ((path === '/password/recovery' || path.startsWith('/password/recovery/')) && !recoverySwitch(env.PADIEM_AUTH_EMAIL_RECOVERY_ENABLED)) return json(404, { error: 'not_found' });
      if (path === '/email/confirm' && !recoverySwitch(env.PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED)) return json(404, { error: 'not_found' });
      // The public key endpoint remains available during bootstrap before the
      // Google client secret and per-service login configuration are installed.
      if (request.method === 'GET' && new URL(request.url).pathname === '/.well-known/jwks.json') {
        const data = JSON.parse(env.PADIEM_AUTH_JWKS);
        if (!Array.isArray(data?.keys) || !data.keys.length) return json(503, { error: 'authentication_unavailable' });
        const keys = data.keys.map(({ kty, crv, x, y, kid, use, alg }) => ({ kty, crv, x, y, kid, use, alg }));
        return json(200, { keys });
      }
      const clients = JSON.parse(env.PADIEM_AUTH_CLIENTS);
      const jwks = JSON.parse(env.PADIEM_AUTH_JWKS);
      const signingKey = await crypto.subtle.importKey('jwk', JSON.parse(env.PADIEM_AUTH_ES256_PRIVATE_JWK), { name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign']);
      const identityBytes = Uint8Array.from(atob(env.PADIEM_AUTH_IDENTITY_HMAC_KEY.replaceAll('-', '+').replaceAll('_', '/').padEnd(Math.ceil(env.PADIEM_AUTH_IDENTITY_HMAC_KEY.length / 4) * 4, '=')), c => c.charCodeAt(0));
      if (identityBytes.length !== 32) throw new Error('identity key must be 32 bytes');
      const identityKey = await crypto.subtle.importKey('raw', identityBytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
      const refreshBytes = un64(env.PADIEM_AUTH_REFRESH_ENCRYPTION_KEY);
      if (refreshBytes.length !== 32) throw new Error('refresh key must be 32 bytes');
      const refreshKey = await crypto.subtle.importKey('raw', refreshBytes, 'AES-GCM', false, ['encrypt', 'decrypt']);
      if (!env.GOOGLE_CLIENT_ID || !env.GOOGLE_CLIENT_SECRET || !env.PADIEM_AUTH_SIGNING_KID || !env.IDENTITY_AUTHORITY) throw new Error('missing binding');
      const stateFor = stateBindingFor(env);
      return await createApp({ clients, googleClientId: env.GOOGLE_CLIENT_ID, googleClientSecret: env.GOOGLE_CLIENT_SECRET, identityKey, refreshKey, adminSecret: env.PADIEM_AUTH_ADMIN_SECRET, accountDeleteRpcSecret: env.PADIEM_ACCOUNT_DELETE_RPC_SECRET, passwordRpcSecret: env.PADIEM_AUTH_PASSWORD_RPC_SECRET, passwordRpcOrigin: env.PADIEM_CHAT_PASSWORD_RPC_ORIGIN, signingKey, signingKid: env.PADIEM_AUTH_SIGNING_KID, jwks, stateFor, emailRecoveryEnabled: env.PADIEM_AUTH_EMAIL_RECOVERY_ENABLED, passwordFindEnabled: env.PADIEM_AUTH_PASSWORD_FIND_ENABLED, emailConfirmationEnabled: env.PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED, accountCreatedAtClaims: env.PADIEM_AUTH_ACCOUNT_CREATED_AT_CLAIM_ENABLED, emailAssertionKey: env.PADIEM_AUTH_EMAIL_ASSERTION_KEY_LOVETREE, trustedSourceHashes: env.PADIEM_AUTH_TRUSTED_SOURCE_HASHES, defer: typeof ctx?.waitUntil === 'function' ? work => ctx.waitUntil(work) : undefined }).fetch(request);
    } catch { return json(503, { error: 'authentication_unavailable' }); }
  }
};

