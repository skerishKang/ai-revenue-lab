const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { test, before, after } = require('node:test');
const base = process.env.B61_BASE_URL;
let browser;

before(async () => {
  assert.ok(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), '기대값: 로컬 시험');
  browser = await chromium.launch({ headless: true, executablePath: process.env.B61_CHROME_PATH });
});
after(async () => browser?.close());

async function start(t, width = 1440, height = 900) {
  const p = await browser.newPage({ viewport: { width, height }, reducedMotion: 'reduce' });
  t.after(() => p.close());
  p.setDefaultTimeout(8000);
  await p.route('**/*', route => new URL(route.request().url()).origin === new URL(base).origin
    ? route.continue() : route.abort());
  await p.goto(base);
  await p.evaluate(() => window.BookAIReady);
  await p.waitForSelector('#libOverflow');
  return p;
}

async function bible(p) {
  await p.evaluate(() => {
    setReaderContext({ kind: 'bible', book: '성경', volume: '고린도전서', chapter: 14, chapterCount: 16 });
    showScreen('reader');
    applyReaderViewMode('page');
  });
  await p.waitForSelector('#readerPageBody [data-source-locator*="1CO:14:"]');
}

test('닫은 계정 창의 초점과 두 진입점', { timeout: 45000 }, async t => {
  const p = await start(t);
  for (const reload of [false, true]) {
    if (reload) {
      await p.reload();
      await p.evaluate(() => window.BookAIReady);
    }
    for (const today of [false, true]) {
      await p.evaluate(flag => showScreen(flag ? 'today' : 'library'), today);
      if (!today) await p.click('#libOverflow');
      await p.click(today ? '#todayCloudButton' : '#bookaiAccountMenu');
      await p.waitForSelector('#authGateSheet[aria-hidden=false]');
      await p.click('#authGateClose');
      const captured = await p.evaluate(() => [...document.querySelectorAll('#authGateSheet button')].filter(b => {
        b.focus();
        return b === document.activeElement;
      }).length);
      assert.equal(captured, 0, '기대값: 닫힌 창에 초점 0개');
    }
  }
});

test('권과 장, 마지막 쪽 기준으로 완독', { timeout: 20000 }, async t => {
  const p = await start(t);
  const states = await p.evaluate(() => {
    const content = storyMemoryResolveContent('성경');
    return ['1CO:13', '1CO:14', 'JHN:3', 'REV:22'].map(loc => {
      const record = { canonicalLocator: `bible:web:${loc}:1`, page: 1, unitPageCount: 2,
        authoritative: true, updatedAt: Date.now(), contentId: content.id };
      storyMemoryWriteResumeRecord(content, record);
      renderLibrary();
      return [storyMemoryResumeUnitLabel(content, record), storyMemoryLibraryReadingSummary().complete,
        document.getElementById('openBook').textContent];
    });
  });
  assert.deepEqual(states, [['고린도전서 13장', 0, '계속 읽기'], ['고린도전서 14장', 0, '계속 읽기'],
    ['요한복음 3장', 0, '계속 읽기'], ['요한계시록 22장', 1, '다시 읽기']], '기대값: 마지막 장의 끝만 완독 1');
});

test('본문 없는 책은 안내만 표시', { timeout: 20000 }, async t => {
  const p = await start(t);
  const empty = await p.evaluate(() => BOOKS.filter((b, i) => {
    selected = i;
    renderLibrary();
    const open = document.getElementById('openBook');
    if (open.textContent !== '준비 중') return false;
    open.click();
    return document.querySelector('#library.active') && document.getElementById('libNote').innerText.includes('준비 중');
  }).map(b => b.title).sort());
  assert.deepEqual(empty, ['죄와 벌', '오만과 편견', '이상한 나라의 앨리스', '나의 이야기'].sort(), '기대값: 준비 중 4권');
});

test('서재 메뉴 클릭 재시도 중에도 스크롤 금지', { timeout: 60000 }, async t => {
  for (const width of [390, 1440]) {
    const p = await start(t, width, width === 390 ? 844 : 900);
    for (const delay of [150, 400, 800, 1500]) {
      await p.evaluate(ms => {
        const cover = document.createElement('div');
        cover.style.cssText = 'position:fixed;inset:0;z-index:99999';
        document.body.append(cover);
        document.getElementById('library').scrollTo(326, 100);
        setTimeout(() => cover.remove(), ms);
      }, delay);
      await p.click('#libOverflow');
      const result = await p.evaluate(() => {
        const shelf = document.getElementById('library');
        const rects = [...document.querySelectorAll('#libOverflowMenu button')].map(e => e.getBoundingClientRect());
        return [shelf.scrollLeft, shelf.scrollTop, rects.every(r => r.left >= 0 && r.right <= innerWidth)];
      });
      assert.deepEqual(result, [0, 0, true], `기대값: ${width} / ${delay}ms 양축 0, 메뉴 안쪽`);
      await p.keyboard.press('Escape');
    }
  }
});

test('다섯 테마의 형광펜과 메모', { timeout: 25000 }, async t => {
  const p = await start(t);
  await bible(p);
  for (const theme of ['default', 'light', 'sepia', 'dark', 'glass']) {
    const colors = await p.evaluate(name => {
      __smReaderSettingsV1.setTheme(name);
      const line = document.querySelector('#readerPageBody [data-source-locator]');
      return ['hl-yellow', 'hl-mint', 'hl-pink', 'hl-blue', 'memo'].map(kind => {
        const mark = document.createElement('mark');
        mark.className = `smal smal-${kind}`;
        line.append(mark);
        const color = getComputedStyle(mark).backgroundColor;
        mark.remove();
        return color;
      });
    }, theme);
    assert.equal(colors.filter(c => c === 'rgba(0, 0, 0, 0)').length, 0, `기대값: ${theme} 투명 바탕 0`);
  }
});

test('읽기 화면 폭에 따른 단추의 중심점', { timeout: 45000 }, async t => {
  const p = await start(t);
  await bible(p);
  for (const [width, height] of [[744,1133],[768,1024],[769,1024],[800,1280],[810,1080],
    [820,1180],[834,1194],[900,1200],[1024,768],[1180,820],[390,844]]) {
    await p.setViewportSize({width, height});
    await p.waitForTimeout(480);
    const bad = await p.evaluate(() => {
      const off = [];
      let rail = false;
      let dock = false;
      for (const e of document.querySelectorAll('#pageTurnNext,#pageTurnPrev,#smalOverflowBtn,#v2ChapterChip,.mobile-dock button,.panel-rail-tab')) {
        const r = e.getBoundingClientRect();
        if (!r.width || !r.height || !e.checkVisibility({visibilityProperty:true,opacityProperty:true})) continue;
        if (e.closest('.mobile-dock')) dock = true;
        if (e.matches('.panel-rail-tab')) rail = true;
        if (!e.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))) off.push(e.id || e.className);
      }
      if (rail && dock) off.push('탭 중복');
      return off;
    });
    assert.deepEqual(bad, [], `기대값: ${width} 가림 0`);
  }
});

test('전체 기억·복습·검색과 현재 읽기', { timeout: 60000 }, async t => {
  for (const [width,height] of [[1440,900],[390,844]]) {
    const p = await start(t,width,height);
    await bible(p);
    await p.evaluate(() => {
      const node = document.querySelector('#readerPageBody [data-source-locator]');
      const locator = node.dataset.sourceLocator;
      __smAnnotationStoreModuleV1.save([{kind:'highlight', locator, text:'표시한 구절', start:0, end:5, color:'mint'}]);
      __smAnnotationLayerV1.reload();
      for (const body of ['하늘 메모','바다 메모']) createUserMemory({kind:'note', context:__smCurrentReaderLabel, body});
      document.body.classList.add('memory-open');
    });
    for (const button of ['[data-memory-scope="global"]','#todayAllMemoryBtn','#todayOpenGlobal','#todayRecallBtn']) {
      if (button.startsWith('#')) await p.evaluate(() => showScreen('today'));
      await p.click(button);
      const rows = p.locator('#globalMemoryOverview .global-context-preview button:visible');
      await rows.first().waitFor();
      assert.equal(await rows.count(), 3, `기대값: ${button} 세 항목`);
      await p.fill('#memorySearchInput','바다');
      assert.equal(await rows.count(), 1, '기대값: 검색 결과 한 개');
      assert.match(await rows.first().textContent(), /바다 메모/, '기대값: 검색어 일치');
      await p.fill('#memorySearchInput','');
      await p.click('[data-memory-scope="current"]');
      assert.equal(await rows.count(), 0, '기대값: 현재 읽기에서 전체 목록 숨김');
    }
  }
});

test('고전 본문과 단위 선택이 겹치지 않음', { timeout: 120000 }, async t => {
  const p = await start(t);
  for (const [width,height] of [[1440,900],[1280,800],[1024,768],[390,844]]) {
    await p.setViewportSize({width,height});
    for (const book of ['일리아드','오디세이','아이네이스','변신 이야기','실낙원','신곡']) {
      await p.evaluate(book => {
        setReaderContext({kind:'book',book,unitOrdinal:1});
        showScreen('reader');
      }, book);
      await p.waitForFunction(title => storyMemoryReaderBindingStatus().mode === 'static' &&
        __smDynamicReaderState.content.title === title && document.querySelector('#readerPageBody [data-source-locator]'), book);
      await p.waitForTimeout(350);
      const result = await p.evaluate(() => {
        const nav = document.querySelector('#readerUnitNav').getBoundingClientRect();
        const labels = [...document.querySelectorAll('#readerChapterTitle,#readerVolumeTitle,#readerPageBody [data-source-locator]')];
        const overlaps = labels.filter(e => {
          const r = e.getBoundingClientRect();
          return r.width && r.height && r.top < nav.bottom && r.bottom > nav.top && r.left < nav.right && r.right > nav.left;
        });
        return [document.querySelector('#readerUnitSelect').selectedOptions[0].text, overlaps.length];
      });
      assert.deepEqual(result, [book === '신곡' ? '1곡' : '1권', 0], `기대값: ${book} ${width} 겹침 0`);
    }
  }
});
