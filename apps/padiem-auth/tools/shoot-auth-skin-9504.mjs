#!/usr/bin/env node
// #9504: screenshots of every screen the auth Worker renders, across the Chat,
// brandless and LoveTree surfaces at 1440/768/390. Used twice per review —
// once on the pre-change checkout (before/) and once on the changed one
// (after/) — so the PR shows the same screens side by side. Local synthetic
// harness only: no real login, no real account, no production call.
//
// Usage: node apps/padiem-auth/tools/shoot-auth-skin-9504.mjs <output-folder>
// playwright is not a repository dependency: set PLAYWRIGHT_ROOT if the global
// install is not found.
import { execSync } from 'node:child_process';
import { createServer } from 'node:http';
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { DatabaseSync } from 'node:sqlite';
import { AuthState } from '../state.mjs';
import { createApp, AuthStateObject } from '../worker.mjs';
import { createSkinHarness, url as authUrl, REDIRECT } from '../test/skin-harness.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const app = join(here, '..');
const shots = resolve(process.argv[2] || join(tmpdir(), 'padiem-auth-skin-9504'));

function playwrightRoot() {
  const candidates = [process.env.PLAYWRIGHT_ROOT, join(app, 'node_modules', 'playwright')];
  for (const shell of [undefined, 'cmd.exe']) {
    try {
      const root = execSync('npm root -g', { encoding: 'utf8', ...(shell ? { shell } : {}) }).trim();
      if (root) candidates.push(join(root, 'playwright'), join(root, 'playwright-core'));
    } catch { /* npm absent: fall through to the explicit candidates */ }
  }
  const found = candidates.find((path) => path && existsSync(join(path, 'package.json')));
  if (!found) throw new Error('playwright not found; set PLAYWRIGHT_ROOT to its install directory');
  return found;
}

const b64 = (x) => Buffer.from(x).toString('base64url');
const j64 = (x) => b64(JSON.stringify(x));
const sum = async (x) => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));

function storage() {
  const db = new DatabaseSync(':memory:');
  return {
    sql: { exec(q, ...p) { const s = db.prepare(q); if (s.columns().length) return { toArray: () => s.all(...p) }; s.run(...p); return { toArray: () => [] }; } },
    transactionSync(fn) { db.exec('BEGIN'); try { const o = fn(); db.exec('COMMIT'); return o; } catch (e) { db.exec('ROLLBACK'); throw e; } },
  };
}

// One Google signup walk, ending on the age gate — the same approach the
// #7818 screenshot tool uses, so the gate screen is the real rendered one.
async function renderGate(clientId, theme, lang) {
  const subject = `shot-${clientId}-${theme || 'default'}-${lang}`;
  const google = await crypto.subtle.generateKey({ name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
  const googleJwk = await crypto.subtle.exportKey('jwk', google.publicKey); googleJwk.kid = 'google';
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const client = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const publicClient = await crypto.subtle.exportKey('jwk', client.publicKey); publicClient.kid = 'client';
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  let nonce = '';
  const authority = { async resolve_or_create_product_link() { return { ok: true, link: { state: 'active', product_id: 'p', product_user_id: 'u', canonical_subject_id: 'sub_shot' } }; } };
  const objects = new Map();
  const stateFor = (id) => {
    if (!objects.has(id)) {
      let queue = Promise.resolve();
      const state = { storage: storage(), blockConcurrencyWhile(fn) { const next = queue.then(fn); queue = next.catch(() => {}); return next; } };
      objects.set(id, id === 'google-account-registry' ? new AuthStateObject(state, { IDENTITY_AUTHORITY: authority }) : new AuthState(state));
    }
    return objects.get(id);
  };
  const gateApp = createApp({
    clients: { [clientId]: { id: clientId, redirect_uris: ['https://client.example.invalid/callback'], jwks: { keys: [publicClient] } } },
    googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey,
    adminSecret: 'synthetic-admin-secret', accountDeleteRpcSecret: 'synthetic-account-delete-secret-32chars',
    signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] },
    stateFor, now: () => 1000,
    async fetcher(address) {
      if (String(address).includes('/certs')) return Response.json({ keys: [googleJwk] });
      if (String(address).includes('/oauth2.googleapis.com/token')) {
        const h = j64({ alg: 'RS256', kid: 'google' });
        const p = j64({ iss: 'https://accounts.google.com', aud: 'google-client', sub: subject, nonce, iat: 999, exp: 1100 });
        const input = `${h}.${p}`;
        const sig = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', google.privateKey, new TextEncoder().encode(input));
        return Response.json({ id_token: `${input}.${b64(sig)}` });
      }
      throw new Error('unexpected fetch ' + address);
    },
  });
  const params = new URLSearchParams({ client_id: clientId, redirect_uri: 'https://client.example.invalid/callback', state: rand(), code_challenge: await sum(rand()), code_challenge_method: 'S256' });
  if (theme) params.set('lt_theme', theme);
  const begin = await gateApp.fetch(new Request(`${authUrl}/login/google?${params}`, { headers: { 'accept-language': lang } }));
  if (begin.status !== 302) throw new Error(`google login begin ${begin.status} for ${clientId}`);
  const googleURL = new URL(begin.headers.get('location'));
  nonce = googleURL.searchParams.get('nonce');
  const cb = new URL(`${authUrl}/oauth/google/callback`);
  cb.searchParams.set('state', googleURL.searchParams.get('state'));
  cb.searchParams.set('code', 'synthetic-code');
  const cookie = begin.headers.get('set-cookie').split(';')[0];
  const response = await gateApp.fetch(new Request(cb, { headers: { cookie, 'accept-language': lang } }));
  const html = await response.text();
  if (response.status !== 200 || !html.includes('age_confirm')) throw new Error(`gate not rendered for ${clientId}/${theme}: ${response.status}`);
  return html;
}

const harness = await createSkinHarness();
const mailHarness = await createSkinHarness({ emailConfirmationEnabled: true, emailRecoveryEnabled: true });

const screens = new Map();
const setScreen = (name, html) => screens.set(name, html);

async function loginError(clientId) {
  // A wrong password re-renders the same skin with the refusal message.
  const begun = await harness.begin('/login', clientId);
  const action = begun.html.match(/action="(\/login\/password\?state=[^"]+)"/)?.[1].replaceAll('&amp;', '&');
  const response = await harness.app.fetch(new Request(`${authUrl}${action}`, {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: begun.response.headers.get('set-cookie').split(';')[0] },
    body: new URLSearchParams({ email: 'owner@example.invalid', password: 'synthetic-wrong-password' }),
  }));
  return response.text();
}

async function signupComplete(clientId, withMail = false) {
  const source = withMail ? mailHarness : harness;
  const walked = await source.signup(`shot-${clientId.replace(/[^a-z0-9-]/g, '')}@example.invalid`, clientId);
  return walked.html;
}

for (const [key, clientId, theme] of [['chat', 'b62', ''], ['plain', 'brandless', ''], ['lovetree', 'lovetree-4-0', 'night']]) {
  const extra = theme ? { lt_theme: theme } : {};
  setScreen(`${key}-login`, (await harness.begin('/login', clientId, extra)).html);
  setScreen(`${key}-signup`, (await harness.begin('/signup', clientId, extra)).html);
  setScreen(`${key}-signup-needcheck`, await (async () => {
    const begun = await harness.begin('/signup', clientId, extra);
    const action = begun.html.match(/action="(\/signup\/password\?state=[^"]+)"/)?.[1].replaceAll('&amp;', '&');
    const response = await harness.app.fetch(new Request(`${authUrl}${action}`, {
      method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: begun.response.headers.get('set-cookie').split(';')[0] },
      body: new URLSearchParams({ name: '', email: `shot-${key}@example.invalid`, password: 'synthetic-safe-password' }),
    }));
    return response.text();
  })());
  // The production switch (#9503) is on, so the completed signup shows the
  // confirmation-mail notice from the mail-enabled harness.
  setScreen(`${key}-signup-complete`, await signupComplete(clientId, true));
  setScreen(`${key}-age`, await renderGate(clientId, theme || undefined, 'ko'));
}
// The wrong-password RPC failure lands on the shared notice screen.
setScreen('notice-503', await loginError('b62'));
// The client-less mail screens, from a harness with both switches on.
setScreen('email-confirm', await (await mailHarness.app.fetch(new Request(`${authUrl}/email/confirm`))).text());
setScreen('recovery-request', await (await mailHarness.app.fetch(new Request(`${authUrl}/password/recovery`))).text());
setScreen('recovery-confirm', await (await mailHarness.app.fetch(new Request(`${authUrl}/password/recovery/confirm`))).text());

const external = [];
const server = createServer(async (req, res) => {
  const target = new URL(req.url, 'http://127.0.0.1');
  const html = screens.get(target.pathname.slice(1));
  try {
    if (html) {
      res.writeHead(200, { 'content-type': 'text/html;charset=utf-8' });
      res.end(html);
      return;
    }
    const response = await harness.app.fetch(new Request(`${authUrl}${target.pathname}${target.search}`));
    res.writeHead(response.status, Object.fromEntries(response.headers));
    res.end(Buffer.from(await response.arrayBuffer()));
  } catch (error) {
    res.writeHead(500, { 'content-type': 'text/plain' });
    res.end(String(error));
  }
});
await new Promise((done) => server.listen(0, '127.0.0.1', done));
const origin = `http://127.0.0.1:${server.address().port}`;

const playwright = await import(pathToFileURL(resolve(playwrightRoot(), 'index.js')).href);
const { chromium } = playwright.default ?? playwright;
const browser = await chromium.launch({ channel: process.env.PW_CHANNEL || 'chrome' });
mkdirSync(shots, { recursive: true });

const manifest = [];
for (const width of [1440, 768, 390]) {
  const context = await browser.newContext({ viewport: { width, height: width === 1440 ? 900 : 900 }, deviceScaleFactor: 1, reducedMotion: 'reduce' });
  context.on('request', (request) => {
    const requestUrl = request.url();
    if (!requestUrl.startsWith(origin) && !requestUrl.startsWith('data:') && !requestUrl.startsWith('blob:')) external.push(`${width} ${requestUrl}`);
  });
  for (const [name] of screens) {
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', (error) => errors.push(String(error)));
    await page.goto(`${origin}/${name}`, { waitUntil: 'load' });
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(200);
    const file = `${name}-${width}.jpg`;
    await page.screenshot({ path: join(shots, file), type: 'jpeg', quality: 86, fullPage: false });
    manifest.push({ screen: name, width, file, pageErrors: errors });
    await page.close();
  }
  await context.close();
}
await browser.close();
server.close();
writeFileSync(join(shots, 'manifest.json'), JSON.stringify({ shots: manifest, external_requests: external }, null, 2));
console.log(`captured ${manifest.length} shots into ${shots}`);
if (external.length) console.log(`EXTERNAL REQUESTS:\n${external.join('\n')}`);
