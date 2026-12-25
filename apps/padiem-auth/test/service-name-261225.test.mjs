// The sign-in screens name the service a person came from (#10423, #10428):
// Global Classroom by its own client, the Council tools by one listed variant of
// the Chat client. Chat and LoveTree keep their exact bytes.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { AUTH_BRANDS, resolveBrand } from '../skin.mjs';
import { createSkinHarness, EN } from './skin-harness.mjs';
import { CHAT_CALLBACK, follow, frozenScreens, submit, verify, walk } from './walk-screens.mjs';

const registered = JSON.parse(readFileSync(new URL('../wrangler.toml', import.meta.url), 'utf8')
  .match(/^PADIEM_AUTH_CLIENTS = '''(.*)'''$/m)[1]);
const only = (id) => ({ [id]: { redirect_uris: registered[id].redirect_uris } });
const CLASSROOM = only('global-classroom'), CHAT = only('b62');
const KO = { 'accept-language': 'ko-KR' };
const visible = (html) => html.replace(/<(style|script)>[\s\S]*?<\/\1>/g, '');
const title = (html) => html.match(/<title>([^<]*)<\/title>/)[1];
const wordmark = (html) => html.match(/<p class="brand">.*?<\/span><span>([^<]*)<\/span>/)?.[1];
const links = (html, label) => [...html.matchAll(/<a class="[^"]*" href="([^"]+)">([^<]*)<\/a>/g)]
  .filter(([, , text]) => text === label).map(([, href]) => href.replaceAll('&amp;', '&'));
const cookieOf = (response) => response.headers.get('set-cookie').split(';')[0];

test('every Chat and LoveTree screen keeps its exact bytes', async () => {
  const frozen = JSON.parse(readFileSync(new URL('./fixtures/screens-261225-baseline.json', import.meta.url), 'utf8'));
  assert.deepEqual(await frozenScreens(), frozen);
});

const NAMED = [
  { who: 'global-classroom', extra: { redirect_uri: 'https://classroom.padiem.net/auth/callback' }, clients: CLASSROOM, headers: KO,
    mark: 'Global Classroom', login: 'Global Classroom에 로그인', back: 'Global Classroom으로 돌아가기',
    under14: 'Global Classroom은 만 14세 이상부터 가입할 수 있어요.' },
  { who: 'global-classroom', extra: { redirect_uri: 'https://classroom.padiem.net/auth/callback' }, clients: CLASSROOM, headers: EN,
    mark: 'Global Classroom', login: 'Sign in to Global Classroom', back: 'Return to Global Classroom',
    under14: 'You must be 14 or older to sign up for Global Classroom.' },
  { who: 'b62', extra: { redirect_uri: CHAT_CALLBACK, variant: 'council' }, clients: CHAT, headers: KO,
    mark: 'PADIEM 의원3종', login: '의원3종에 로그인', back: '의원3종으로 돌아가기',
    under14: 'PADIEM 의원3종은 만 14세 이상부터 가입할 수 있어요.' },
  { who: 'b62', extra: { redirect_uri: CHAT_CALLBACK, variant: 'council' }, clients: CHAT, headers: EN,
    mark: 'PADIEM 의원3종', login: 'Sign in to Council Tools', back: 'Return to Council Tools',
    under14: 'You must be 14 or older to sign up for PADIEM Council Tools.' },
];

for (const { who, extra, clients, headers, mark, login, back, under14 } of NAMED) {
  test(`${mark} (${headers === KO ? 'ko' : 'en'}): its own words on every screen, and never "Chat"`, async () => {
    const pages = await walk(who, extra, { clients, headers });
    assert.equal(Object.keys(pages).length, 11);
    for (const [name, html] of Object.entries(pages)) {
      assert.equal(wordmark(html), mark, name);
      assert.ok(title(html).endsWith(` · ${mark}`), name);
      assert.ok(!/chat|LoveTree|러브트리/i.test(visible(html).replaceAll('chat.padiem.net', '')), name);
      assert.ok(html.includes('<body class="light">'), name);
    }
    for (const name of ['login', 'login-wrong-password']) {
      assert.ok(pages[name].includes(`<h1 id="login-title">${login}</h1>`), name);
    }
    for (const name of ['signup-under-14', 'age-under-14']) assert.ok(pages[name].includes(under14), name);
    assert.ok(/name="handle"/.test(pages.age));
    for (const name of ['signup-complete', 'signup-complete-mail', 'signup-complete-resent']) {
      const [href] = links(pages[name], back);
      assert.equal(new URL(href).origin + new URL(href).pathname, extra.redirect_uri, name);
      assert.ok(new URL(href).searchParams.get('code'), name);
    }
  });
}

test('the way back is the first screen of the registered address this sign-in came from', async () => {
  for (const redirect_uri of registered['global-classroom'].redirect_uris) {
    const pages = await walk('global-classroom', { redirect_uri }, { clients: CLASSROOM, headers: KO });
    for (const name of ['login', 'login-wrong-password', 'signup', 'signup-need-check']) {
      assert.deepEqual(links(pages[name], 'Global Classroom으로 돌아가기'), [new URL(redirect_uri).origin + '/'], name);
    }
  }
});

test('an unregistered address gets no screen and no link, and no request value names one', async () => {
  const f = await createSkinHarness({ clients: CLASSROOM });
  const good = registered['global-classroom'].redirect_uris[1];
  for (const redirect_uri of ['https://evil.example/auth/callback', good + '/', 'https://classroom.padiem.net/']) {
    for (const path of ['/login', '/signup']) {
      const { response, html } = await f.begin(path, 'global-classroom', { redirect_uri });
      assert.equal(response.status, 400);
      assert.ok(!html.includes('<a '));
    }
  }
  const evil = 'https://evil.example/';
  const { html } = await f.begin('/login', 'global-classroom',
    { redirect_uri: good, return_to: evil, return: evil, returnHref: evil, home: evil });
  assert.ok(!html.includes('evil.example'));
  assert.deepEqual(links(html, 'Global Classroom으로 돌아가기'), ['https://classroom.padiem.net/']);
});

test('only Global Classroom shows the way back on its sign-in screens', async () => {
  assert.deepEqual(Object.values(AUTH_BRANDS).filter((brand) => brand.returnLink).map((brand) => brand.id), ['global-classroom']);
  // A hand-made form that names another brand still gets no foreign link.
  const f = await createSkinHarness({ clients: CHAT, verify });
  const start = await f.begin('/signup', 'b62', { redirect_uri: CHAT_CALLBACK }, KO);
  const forged = await submit(f.app, start.html, { email: 'a@example.invalid', password: 'synthetic-pass', brand: 'global-classroom' }, cookieOf(start.response), KO);
  assert.deepEqual(links(forged.html, 'Global Classroom으로 돌아가기'), []);
});

test('the variant is one listed word of the Chat client and never another brand', async () => {
  assert.equal(resolveBrand('b62', 'council').id, 'b62');
  for (const value of ['', 'Council', 'council ', 'lovetree-4-0', 'global-classroom', 'constructor', '__proto__', null, undefined, {}]) {
    assert.equal(resolveBrand('b62', value), AUTH_BRANDS.b62);
  }
  for (const other of ['lovetree-4-0', 'global-classroom']) assert.equal(resolveBrand(other, 'council'), AUTH_BRANDS[other]);
  for (const none of ['b61', 'b62-staging', 'council']) assert.equal(resolveBrand(none, 'council'), null);

  const f = await createSkinHarness({ clients: CHAT });
  const plain = await f.begin('/login', 'b62', { redirect_uri: CHAT_CALLBACK }, KO);
  const unlisted = await f.begin('/login', 'b62', { redirect_uri: CHAT_CALLBACK, variant: 'lovetree-4-0' }, KO);
  assert.equal(title(unlisted.html), title(plain.html));
  assert.ok(!unlisted.html.includes('variant='), 'an unlisted value is not carried on');
  // Two values are no value.
  const twice = await f.app.fetch(new Request(links(plain.html, '이메일로 회원가입')[0].replace('/signup?', 'https://auth.padiem.net/login?') + '&variant=council&variant=council'));
  assert.equal(title(await twice.text()), title(plain.html));
});

test('the Council words stay across sign-up, the language and a wrong password', async () => {
  const f = await createSkinHarness({ clients: CHAT, verify });
  const start = await f.begin('/login', 'b62', { redirect_uri: CHAT_CALLBACK, variant: 'council' }, KO);
  assert.equal(title(start.html), '의원3종에 로그인 · PADIEM 의원3종');
  const signup = await follow(f.app, start.html, '이메일로 회원가입', KO);
  assert.equal(wordmark(signup.html), 'PADIEM 의원3종');
  const back = await follow(f.app, signup.html, '이메일로 로그인', KO);
  assert.equal(title(back.html), '의원3종에 로그인 · PADIEM 의원3종');

  const [address] = links(back.html, '이메일로 회원가입');
  const english = await f.app.fetch(new Request('https://auth.padiem.net' + address.replace('/signup?', '/login?') + '&lang=en', { headers: KO }));
  const page = await english.text();
  assert.equal(title(page), 'Sign in to Council Tools · PADIEM 의원3종');
  // The form carries no variant of its own: the word comes back from the login state.
  assert.ok(!page.match(/<form[^>]*>/)[0].includes('variant'));
  const refused = await submit(f.app, page, { email: 'a@example.invalid', password: 'wrong' }, cookieOf(english), KO);
  assert.equal(title(refused.html), 'Sign in to Council Tools · PADIEM 의원3종');
  const again = await follow(f.app, refused.html, 'Create an account with email', KO);
  assert.equal(wordmark(again.html), 'PADIEM 의원3종');
  assert.ok(again.html.includes('<html lang="en">'));
});

test('the pages without a service name (password find, mail link, plain errors) never say "Chat"', async () => {
  const f = await createSkinHarness({ clients: CHAT, verify, emailRecoveryEnabled: true, passwordFindEnabled: true, emailConfirmationEnabled: true });
  const start = await f.begin('/login', 'b62', { redirect_uri: CHAT_CALLBACK, variant: 'council' }, KO);
  const pages = [
    (await submit(f.app, start.html, { email: 'no-domain@host', password: 'x' }, cookieOf(start.response), KO)).html,
    (await follow(f.app, start.html, '비밀번호 찾기', KO)).html,
  ];
  for (const path of ['/password/recovery/confirm', '/email/confirm']) {
    pages.push(await (await f.app.fetch(new Request('https://auth.padiem.net' + path, { headers: KO }))).text());
  }
  for (const html of pages) assert.ok(html.includes('<h1') && !/chat/i.test(visible(html)), title(html));
});

test('a state store from before this field still signs in, with the client\'s own words', async () => {
  const f = await createSkinHarness({ clients: CHAT, verify });
  const start = await f.begin('/login', 'b62', { redirect_uri: CHAT_CALLBACK, variant: 'council' }, KO);
  for (const object of f.stateObjects.values()) {
    const attempt = object.beginPasswordAttempt?.bind(object);
    if (attempt) object.beginPasswordAttempt = (input) => { const found = attempt(input); if (found.login) delete found.login.lt_variant; return found; };
  }
  const refused = await submit(f.app, start.html, { email: 'a@example.invalid', password: 'wrong' }, cookieOf(start.response), KO);
  assert.equal(refused.response.status, 200);
  assert.equal(title(refused.html), 'Chat에 로그인 · PADIEM Chat');
});
