// Walks every screen one person can meet in a common sign-in and returns the
// rendered pages by name. Shared by the service-name tests and the frozen
// hashes that hold the Chat and LoveTree screens to their exact bytes.
import { createHash } from 'node:crypto';
import { createSkinHarness, normalise, url } from './skin-harness.mjs';

export const CHAT_CALLBACK = 'https://chat.padiem.net/auth/shared/callback';
const PASSWORD = 'synthetic-right-password';
const attr = (value) => value.replaceAll('&amp;', '&');
const cookieOf = (response) => response.headers.get('set-cookie')?.split(';')[0] ?? '';

export const verify = ({ password }) => password === PASSWORD
  ? Response.json({ ok: true, product_user_id: 'usr_' + '7'.repeat(32), credential_epoch: '2026-11-12T00:00:00+00:00' })
  : Response.json({ error: { code: 'invalid_credentials' } }, { status: 401 });

// Sends the form a page shows, hidden fields included, as a browser would.
export async function submit(app, page, fields, cookie, headers = {}) {
  const form = page.match(/<form method="post" action="([^"]+)">([\s\S]*?)<\/form>/);
  const body = new URLSearchParams();
  for (const [, name, value] of form[2].matchAll(/<input type="hidden" name="([^"]+)" value="([^"]*)">/g)) body.set(name, attr(value));
  for (const [name, value] of Object.entries(fields)) body.set(name, value);
  const response = await app.fetch(new Request(new URL(attr(form[1]), url), {
    method: 'POST', redirect: 'manual', body, headers: { 'content-type': 'application/x-www-form-urlencoded', cookie, ...headers },
  }));
  return { response, html: await response.text() };
}

export const follow = async (app, page, text, headers = {}) => {
  const href = [...page.matchAll(/<a class="[^"]*" href="([^"]+)">([^<]*)<\/a>/g)].find(([, , label]) => label === text)?.[1];
  const response = await app.fetch(new Request(new URL(attr(href), url), { headers }));
  return { response, html: await response.text() };
};

export async function walk(clientId, extra = {}, { clients = {}, headers = {} } = {}) {
  const person = { email: 'person@example.invalid', password: PASSWORD };
  const wrong = { ...person, password: 'synthetic-wrong-password' };
  const joined = { ...person, name: '', age_confirm: 'yes' };
  const make = (switches = {}) => createSkinHarness({ clients, verify, emailRecoveryEnabled: true, passwordFindEnabled: true, ...switches });
  const f = await make(), mail = await make({ emailConfirmationEnabled: true });
  const pages = {};
  const open = async (path, harness = f) => {
    const { response, html } = await harness.begin(path, clientId, extra, headers);
    return { html, cookie: cookieOf(response) };
  };
  const login = await open('/login');
  pages.login = login.html;
  pages['login-wrong-password'] = (await submit(f.app, login.html, wrong, login.cookie, headers)).html;
  const signup = await open('/signup');
  pages.signup = signup.html;
  pages['signup-need-check'] = (await submit(f.app, signup.html, person, signup.cookie, headers)).html;
  pages['signup-under-14'] = (await submit(f.app, signup.html, { ...person, under14: '1' }, signup.cookie, headers)).html;
  // An account from before the age check is asked once after its password.
  const older = await open('/login');
  const gate = await submit(f.app, older.html, person, older.cookie, headers);
  pages.age = gate.html;
  pages['age-need-check'] = (await submit(f.app, gate.html, {}, cookieOf(gate.response), headers)).html;
  pages['age-under-14'] = (await submit(f.app, pages['age-need-check'], { under14: '1' }, cookieOf(gate.response), headers)).html;
  const fresh = await open('/signup');
  pages['signup-complete'] = (await submit(f.app, fresh.html, joined, fresh.cookie, headers)).html;
  const mailed = await open('/signup', mail);
  pages['signup-complete-mail'] = (await submit(mail.app, mailed.html, joined, mailed.cookie, headers)).html;
  pages['signup-complete-resent'] = (await submit(mail.app, pages['signup-complete-mail'], {}, '', headers)).html;
  return pages;
}

const stable = (html) => normalise(html)
  .replace(/([?;&]code=)[A-Za-z0-9._-]+/g, '$1CODE')
  .replace(/(name="(?:handle|resend)" value=")[^"]+/g, '$1VALUE');

export const hashes = (pages) => Object.fromEntries(Object.entries(pages)
  .map(([name, html]) => [name, createHash('sha256').update(stable(html)).digest('hex').slice(0, 32)]));

export async function frozenScreens() {
  const found = {};
  for (const clientId of ['b62', 'lovetree-4-0']) {
    for (const [lang, header] of [['ko', 'ko-KR'], ['en', 'en-US']]) {
      found[`${clientId}/${lang}`] = hashes(await walk(clientId, {}, { headers: { 'accept-language': header } }));
    }
  }
  return found;
}
