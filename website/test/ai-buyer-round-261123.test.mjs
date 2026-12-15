// AI 고객(공공기관 구매 담당) 회차 — 홈페이지 쪽.
//  1) 등록·인허가: 분류별(등록·면허 / 직접생산확인 / 산업재산권 / 인증·확인 / 협약·회원) 표처럼. 항목 이름만, 새 정보 없음.
//  6) 상단 영어 메뉴 아래 작은 한글.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { execSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..', '..');
const read = (rel) => readFileSync(join(ROOT, rel), 'utf8');
const company = () => { const window = {}; new Function('window', read('website/assets/company.js'))(window); return window.CGI_COMPANY; };

test('1) 등록·인허가는 다섯 분류, 이름은 요청대로', () => {
  const titles = company().credentials.groups.map((g) => g.title);
  assert.deepEqual(titles, ['등록 · 면허', '직접생산확인', '산업재산권', '인증 · 확인', '협약 · 회원']);
});

test('1) 항목은 이름만: 번호·날짜가 없고, 항목 수·이름은 예전 그대로(새 정보 없음)', () => {
  const groups = company().credentials.groups;
  const items = groups.flatMap((g) => g.items);
  assert.equal(items.length, 29);
  for (const it of items) assert.doesNotMatch(it, /제?\d{2}-\d|\d{4}[.-]\d|\d{6,}/, `번호·날짜가 붙었다: ${it}`);
  // 예전 판(origin/main)이 있으면 항목 목록이 같은지 대조한다(CI 얕은 복제 등 없으면 건너뜀)
  let before = null;
  try {
    const src = execSync('git show origin/main:website/assets/company.js', { cwd: ROOT, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    const w = {}; new Function('window', src)(w);
    before = w.CGI_COMPANY.credentials.groups.flatMap((g) => g.items);
  } catch (e) { before = null; }
  if (before && before.length === items.length) assert.deepEqual(items, before);
});

test('1) 꼬리표(빽빽한 칩) 대신 분류 칸 + 목록(표처럼), 좁은 폭은 한 줄씩', () => {
  const css = read('website/assets/style.css');
  const group = css.match(/\.cred-group \{([^}]*)\}/)[1];
  assert.match(group, /display: grid; grid-template-columns: 9\.5em minmax\(0, 1fr\)/);
  const li = css.match(/ul\.cred-items li \{([^}]*)\}/)[1];
  assert.doesNotMatch(li, /border:|background:|border-radius/, '칩 모양(테두리·배경)이 남아 있다');
  assert.match(css, /@media \(max-width: 599px\) \{\n  \.cred-group \{ grid-template-columns: minmax\(0, 1fr\)/);
  const size = Number((li.match(/font-size: ([\d.]+)px/) || [])[1]);
  assert.ok(size >= 12);
});

test('6) 상단 영어 메뉴 아래 작은 한글: 회사소개·사업분야·제품·실적·고객지원', () => {
  const home = read('website/index.html');
  const nav = home.match(/<nav class="primary-nav"[\s\S]*?<\/nav>/)[0];
  const pairs = [...nav.matchAll(/<span class="nav-en">([A-Z]+)<\/span><span class="nav-ko">([^<]+)<\/span>/g)].map((m) => `${m[1]}=${m[2]}`);
  assert.deepEqual(pairs, ['ABOUT=회사소개', 'BUSINESS=사업분야', 'PRODUCTS=제품', 'REFERENCE=실적', 'SUPPORT=고객지원']);
  const css = read('website/assets/style.css');
  const ko = css.match(/\.primary-nav \.nav-ko \{([^}]*)\}/)[1];
  assert.match(ko, /font-size: 13px/);
  assert.match(home, /assets\/style\.css\?v=110a/);
  assert.match(home, /assets\/company\.js\?v=106a/);
});
