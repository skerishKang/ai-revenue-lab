// Synthetic auth Worker harness shared by the #347 orbit tests and the
// screenshot tool. It mirrors the production wiring closely enough to render
// the real login/signup screens: four registered clients, a password RPC stub,
// and an in-memory SQLite state object. No real account, cookie or network
// request is involved.
import { createHash } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { AuthState } from '../state.mjs';
import { createApp, AuthStateObject } from '../worker.mjs';

export const url = 'https://auth.padiem.net';
export const REDIRECT = 'https://lovetree.example/auth/callback';
export const EN = { 'accept-language': 'en-US,en;q=0.9,ko;q=0.8' };

const b64 = (x) => Buffer.from(x).toString('base64url');
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));
const sum = async (x) => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));

function storage() {
  const db = new DatabaseSync(':memory:');
  return { sql: { exec(q, ...p) { const stmt = db.prepare(q); if (stmt.columns().length) { const rows = stmt.all(...p); return { toArray: () => rows }; } stmt.run(...p); return { toArray: () => [] }; } },
    transactionSync(fn) { db.exec('BEGIN'); try { const out = fn(); db.exec('COMMIT'); return out; } catch (e) { db.exec('ROLLBACK'); throw e; } } };
}

// The random per-request query values are the only variable part of a page.
export const normalise = (html) => html
  .replace(/code_challenge=[A-Za-z0-9_-]+/g, 'code_challenge=CHALLENGE')
  .replace(/state=[A-Za-z0-9._%-]+/g, 'state=STATE');

// `overrides` reach createApp as they are (for example a feature switch).
// `clients` adds registered clients ({ id: { redirect_uris, ... } }), `verify`
// answers the password check of an email sign-in, and `extra` of begin/signup
// may name any request value (redirect_uri, variant, lang ...).
export async function createSkinHarness({ clients = {}, verify, ...overrides } = {}) {
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const clientKey = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const publicClient = await crypto.subtle.exportKey('jwk', clientKey.publicKey); publicClient.kid = 'client';
  const objects = new Map();
  const mails = [];
  let queue = Promise.resolve();
  let registered = 0;
  const authority = {
    async resolve_or_create_product_link(v) {
      // One common account per signed-up person, like the real authority.
      return { ok: true, link: { state: 'active', product_id: v.product_id, product_user_id: v.product_user_id, canonical_subject_id: v.auth_provider === 'password' ? `sub_${v.product_user_id.slice(4)}` : 'sub_existing' } };
    },
  };
  const stateFor = (id) => {
    if (!objects.has(id)) {
      const state = { storage: storage(), blockConcurrencyWhile(fn) { const next = queue.then(fn); queue = next.catch(() => {}); return next; } };
      objects.set(id, id === 'google-account-registry' ? new AuthStateObject(state, { IDENTITY_AUTHORITY: authority }) : new AuthState(state));
    }
    return objects.get(id);
  };
  const app = createApp({
    ...overrides,
    clients: {
      'lovetree-4-0': { id: 'lovetree-4-0', password_login: true, redirect_uris: [REDIRECT], jwks: { keys: [publicClient] } },
      b62: { id: 'b62', password_login: true, redirect_uris: [REDIRECT], jwks: { keys: [publicClient] } },
      brandless: { id: 'brandless', password_login: true, redirect_uris: [REDIRECT], jwks: { keys: [publicClient] } },
      ...Object.fromEntries(Object.entries(clients).map(([id, client]) => [id, { password_login: true, ...client, id, jwks: { keys: [publicClient] } }])),
    },
    googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey,
    adminSecret: 'synthetic-admin-secret', accountDeleteRpcSecret: 'synthetic-account-delete-secret-32chars',
    passwordRpcSecret: 'synthetic-password-rpc-secret-32chars-min', passwordRpcOrigin: 'https://chat.padiem.net',
    signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] },
    stateFor, now: () => 1000,
    // Only the signup confirmation flows (#7679) reach the password RPC.
    async fetcher(address, options = {}) {
      const path = new URL(address).pathname;
      if (path === '/internal/password-register') {
        return Response.json({ ok: true, product_user_id: `usr_${String(++registered).padStart(32, '0')}`, credential_epoch: '2026-11-12T00:00:00+00:00' });
      }
      if (path === '/internal/password-verify' && verify) return verify(JSON.parse(Buffer.from(options.body).toString('utf8')));
      if (path === '/internal/email-confirmation/send') {
        const payload = JSON.parse(Buffer.from(options.body).toString('utf8'));
        const token = b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`mail-${mails.length}`)));
        mails.push({ ...payload, token });
        return Response.json({ ok: true, token_digest: createHash('sha256').update(`padiem-email-confirmation:v1\0${token}`).digest('hex') });
      }
      throw new Error('unexpected fetch');
    },
  });
  async function begin(path = '/login', clientId = 'lovetree-4-0', extra = {}, headers = {}) {
    const q = new URLSearchParams({ client_id: clientId, redirect_uri: REDIRECT, state: rand(), code_challenge: await sum(rand()), code_challenge_method: 'S256' });
    for (const [name, value] of Object.entries(extra)) if (value) q.set(name, value);
    const response = await app.fetch(new Request(`${url}${path}?${q}`, { headers }));
    return { response, html: await response.text() };
  }
  // Walks one email signup to the screen it ends on (#7679).
  async function signup(email, clientId = 'lovetree-4-0', extra = {}, headers = {}) {
    const form = await begin('/signup', clientId, extra, headers);
    const action = form.html.match(/action="(\/signup\/password\?state=[^"]+)"/)[1].replaceAll('&amp;', '&');
    const fields = new URLSearchParams({ name: '', email, password: 'synthetic-safe-password', age_confirm: 'yes' });
    if (extra.lt_theme) fields.set('lt_theme', extra.lt_theme);
    const response = await app.fetch(new Request(`${url}${action}`, {
      method: 'POST', body: fields,
      headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: form.response.headers.get('set-cookie').split(';')[0], ...headers },
    }));
    return { response, html: await response.text() };
  }
  // Posts back the opaque resend value the signup screen rendered.
  async function resend(html, headers = {}) {
    const handle = html.match(/name="resend" value="([^"]+)"/)?.[1] ?? '';
    const response = await app.fetch(new Request(`${url}/signup/confirmation/resend`, {
      method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', ...headers },
      body: new URLSearchParams({ resend: handle }),
    }));
    return { response, html: await response.text(), handle };
  }
  return { app, begin, signup, resend, mails, stateObjects: objects };
}
