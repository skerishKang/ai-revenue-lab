"""#10512 — the assembled site, locally or at IMR_BASE_URL."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import pytest

from _support.static_server import serve_built_site

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
PAGES = ('index', 'about', 'activity', 'policy', 'media', 'news', '404')
DATA = json.loads((ROOT / 'static/miraen.json').read_text(encoding='utf-8'))
pytestmark = pytest.mark.skipif(sync_playwright is None, reason='browser tests unavailable')


@pytest.fixture(scope='module')
def site():
    assert sync_playwright is not None
    with serve_built_site(ROOT) as url, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=os.getenv('B61_CHROME_PATH'))
        try:
            yield browser, url
        finally:
            browser.close()


@contextmanager
def screen(site, name, width=390, height=844, theme='light', scripts=True, pending=None):
    browser, url = site
    with browser.new_context(viewport={'width': width, 'height': height}, reduced_motion='reduce',
                             java_script_enabled=scripts, has_touch=True, service_workers='block') as ctx:
        ctx.set_default_timeout(7000)
        ctx.route('**/api/site-feedback**', lambda route: route.abort())
        ctx.add_init_script(f"localStorage.setItem('theme','{theme}')")
        ctx.add_init_script('''window.layoutShift = 0;
            new PerformanceObserver(list => {
                for (const entry of list.getEntries()) {
                    if (!entry.hadRecentInput) window.layoutShift += entry.value;
                }
            }).observe({type:'layout-shift', buffered:true});''')
        if pending is not None:
            ctx.route('**/static/miraen.json*', lambda r: pending.append(r))
        page = ctx.new_page()
        response = page.goto(url + name + '.html')
        assert response.ok or (name == '404' and response.status == 404)
        page.evaluate('document.fonts.ready')
        if scripts and pending is None:
            page.evaluate('window.COUNCILLOR_DATA_READY')
            assert page.locator('html').get_attribute('data-theme') == theme
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        yield page


def test_search_counts_dates_and_clear(site):
    with screen(site, 'activity') as page:
        search = page.locator('#activitySearch')
        select = page.locator('#activityFilter')
        count = page.locator('#activityCount[role=status]')
        assert count.is_visible()
        assert count.bounding_box()['y'] < page.locator('#activityList').bounding_box()['y']
        for q, tag, expected in [('', 'all', 10), ('토론회', 'all', 3), ('주차', 'all', 1),
                                 ('2026-11', 'all', 2), ('2026-11', '위원회', 1),
                                 ('', '토론회', 3), ('2026-11-04', '토론회', 0)]:
            search.fill(q)
            select.select_option(tag)
            assert page.locator('.activity-link:visible').count() == expected
            assert count.inner_text() == ('10건' if not q and tag == 'all' else f'10건 중 {expected}건')
        assert '검색 결과가 없습니다. 전체 10건.' in page.locator('#activityEmpty').inner_text()
        page.get_by_role('button', name='검색어 지우기').click()
        assert search.input_value() == '' and select.input_value() == 'all'
        assert page.locator('#activitySearch:focus').count() == 1
        assert count.inner_text() == '10건' and page.locator('.activity-link:visible').count() == 10
        assert page.locator('#activityEmpty').is_hidden()


def test_combined_search_date(site):
    with screen(site, 'activity') as page:
        page.goto(site[1] + 'activity.html?scope=all&q=2026-11')
        page.wait_for_selector('#activityList[data-activity-ready=true]')
        assert page.locator('.activity-link:visible').count() == 2
        assert page.locator('#combinedPolicyList a:visible').count() >= 1
        assert page.locator('#activityCount').inner_text() == '10건 중 2건'


@pytest.mark.parametrize('name,total', [('index', 3), ('media', 13)])
def test_photo_position_swipe_and_backdrop(site, name, total):
    with screen(site, name) as page:
        page.locator('[data-media-thumb]').nth(2).click()
        photo = page.locator('#lightboxImg')
        photo.evaluate('i => i.decode()')
        counter = page.locator('#lightboxCount[role=status]')
        assert counter.is_visible() and counter.inner_text() == f'3 / {total}'
        title = page.locator('#lightboxTitle').inner_text()
        for start, end, number in [(290, 80, 4 if total == 13 else 1), (80, 290, 3)]:
            photo.evaluate('''(img, points) => {
                for (const [index, type] of ['touchstart', 'touchend'].entries()) {
                    const touch = new Touch({identifier: 0, target: img, clientX: points[index], clientY: 280});
                    img.dispatchEvent(new TouchEvent(type, {bubbles: true, changedTouches: [touch],
                        touches: index ? [] : [touch]}));
                }
            }''', [start, end])
            assert counter.inner_text() == f'{number} / {total}'
            assert (page.locator('#lightboxTitle').inner_text() == title) == (number == 3)
        photo.click()
        assert page.locator('#mediaLightbox').is_visible()
        page.mouse.click(4, 6)
        assert page.locator('#mediaLightbox').is_hidden()
        assert page.locator('[data-media-thumb]').nth(2).evaluate('el => el === document.activeElement')


def test_photo_freezes_background(site):
    with screen(site, 'media', 1440, 900) as page:
        trigger = page.locator('.media-tile').nth(5)
        trigger.evaluate("el => el.scrollIntoView({block:'center'})")
        y = page.evaluate('scrollY')
        x = trigger.bounding_box()['x']
        assert y > 0
        trigger.click()
        assert page.locator('#mediaLightbox[open]').is_visible()
        page.mouse.wheel(0, 600)
        page.evaluate('new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')
        assert page.evaluate('scrollY') == y
        assert trigger.bounding_box()['x'] == x
        page.keyboard.press('Escape')
        page.wait_for_selector('#mediaLightbox', state='hidden')
        assert page.evaluate('scrollY') == y and trigger.bounding_box()['x'] == x
        assert trigger.evaluate('e => document.activeElement === e')


def test_open_photo_updates_after_data(site):
    held = []
    with screen(site, 'media', pending=held) as page:
        assert len(held) == 1
        page.locator('.media-tile').nth(1).click()
        assert page.locator('#mediaLightbox[open]').is_visible()
        page.keyboard.press('ArrowRight')
        title = page.locator('#lightboxTitle').inner_text()
        held[0].continue_()
        page.evaluate('window.COUNCILLOR_DATA_READY')
        assert page.locator('#lightboxSource').inner_text() == DATA['media']['photoSourceNotice']
        assert page.locator('#lightboxTitle').inner_text() == title
        assert page.locator('#lightboxCount').inner_text() == '3 / 13'


@pytest.mark.parametrize('name', PAGES)
def test_button_names_and_close(site, name):
    with screen(site, name) as page:
        size = page.locator('#textSizeToggle')
        for _ in range(2):
            assert size.inner_text().strip() in size.get_attribute('aria-label')
            size.click()
        for card in page.locator('[data-media-thumb]').all():
            label = card.get_attribute('aria-label')
            assert ' '.join(card.inner_text().split()) in ' '.join(label.split())
            assert label.endswith('크게 보기')
        opener = page.locator('#siteFeedbackOpen')
        body = page.locator('#siteFeedbackBody')
        for action in ('close', 'Escape'):
            opener.click()
            if action == 'close':
                body.fill('유지 확인')
                page.locator('#siteFeedbackForm').get_by_role('button', name='닫기').click()
            else:
                assert body.input_value() == '유지 확인'
                body.press(action)
            assert opener.is_visible() and opener.evaluate('e => e === document.activeElement')
            assert page.locator('#siteFeedbackForm').is_hidden() and body.input_value() == '유지 확인'


def test_late_receipt_keeps_new_draft(site):
    with screen(site, 'index') as page:
        # Hold the response in the page: no feedback leaves the browser.
        page.evaluate('''() => {
            window.fetch = () => new Promise(resolve => {
                window.finishFeedback = () => resolve(new Response('{"ok":true}', {status:201}));
            });
        }''')
        opener = page.locator('#siteFeedbackOpen')
        body = page.locator('#siteFeedbackBody')
        opener.click()
        body.fill('처음 글')
        page.locator('.site-feedback-send').click()
        body.press('Escape')
        opener.click()
        body.fill('다음 글')
        page.evaluate('finishFeedback()')
        page.wait_for_function('!document.querySelector(".site-feedback-send").disabled')
        assert body.input_value() == '다음 글'
        assert body.is_visible() and body.evaluate('e => e === document.activeElement')
        assert page.locator('#siteFeedbackDone').is_hidden()


@pytest.mark.parametrize('width,height', [(360, 225), (844, 390), (390, 500), (390, 501)])
def test_compact_bars(site, width, height):
    with screen(site, 'activity', width, height) as page:
        bars = page.locator('.topbar,.mobile-tabbar')
        fixed = bars.evaluate_all('els => els.map(e => getComputedStyle(e).position)')
        if height <= 500:
            assert fixed == ['static', 'static']
            page.evaluate('scrollBy(0,300)')
            assert page.locator('.topbar').bounding_box()['y'] < 0
        else:
            assert fixed == ['sticky', 'fixed']
            assert page.evaluate("parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop) >= 60")
            assert page.evaluate("parseFloat(getComputedStyle(document.documentElement).scrollPaddingBottom) >= 45")


@pytest.mark.parametrize('name', PAGES)
def test_tab_clearance(site, name):
    with screen(site, name) as page:
        seen = set()
        for _ in range(160):
            page.keyboard.press('Tab')
            target = page.evaluate('''() => {
                const e = document.activeElement;
                if (e === document.body) return null;
                const r = e.getBoundingClientRect();
                const top = document.querySelector('.topbar').getBoundingClientRect().bottom;
                const bottom = document.querySelector('.mobile-tabbar').getBoundingClientRect().top;
                return [e.outerHTML.slice(0, 100), r.y, r.bottom, r.height,
                    !!e.closest('.topbar,.mobile-tabbar,.skip-link'), top, bottom];
            }''')
            if not target:
                break
            markup, y, end, height, bar, top, bottom = target
            seen.add(markup)
            if not bar and height <= bottom - top:
                assert y >= top - 0.5 and end <= bottom + 0.5, target
        assert seen and any('siteFeedbackOpen' in el for el in seen)


@pytest.mark.parametrize('name', PAGES)
def test_theme_color_and_phone(site, name):
    with screen(site, name) as page:
        phone = page.locator('.site-footer a[href="tel:062-613-5133"]:visible')
        assert phone.count() == 1 and phone.inner_text() == '의원실 전화 062-613-5133'
        assert phone.bounding_box()['height'] >= 44
        assert not page.locator('footer a[href^="mailto:"]:visible').count()
        meta = page.locator('meta[name="theme-color"]')
        assert meta.count() == 1
        for expected in ('#ffffff', '#0b1a2e', '#ffffff'):
            assert meta.get_attribute('content').lower() == expected
            page.locator('#themeToggle').click()


@pytest.mark.parametrize('name', ['about', 'policy'])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_print(site, name, theme):
    with screen(site, name, 1440, theme=theme) as page:
        page.emulate_media(media='print')
        assert page.locator('.topbar:visible,.mobile-tabbar:visible,button:visible,input:visible,video:visible').count() == 0
        assert page.evaluate('''() => getComputedStyle(document.body).backgroundColor === 'rgb(255, 255, 255)' &&
            [...document.querySelectorAll('main *,footer *')].filter(e => e.getClientRects().length && e.innerText)
                .every(e => getComputedStyle(e).color === 'rgb(0, 0, 0)')''')
        separator = '.bill-row' if name == 'policy' else '.profile-list > div'
        line = page.locator(separator).first.evaluate('e => getComputedStyle(e).borderBottomColor')
        assert line == 'rgb(204, 204, 204)'
        if name == 'policy':
            page.wait_for_selector('#policyBills details[open]')
            assert page.locator('.bill-row:visible').count() == 61
            assert page.locator('.bill-row').evaluate_all("rows => rows.every(e => getComputedStyle(e).breakInside === 'avoid')")
            page.emulate_media(media='screen')
            page.wait_for_selector('#policyBills details:not([open])')
            assert not page.locator('#policyBills details').evaluate('d => d.open')


@pytest.mark.parametrize('scripts', [True, False])
def test_activity_link_words(site, scripts):
    with screen(site, 'activity', scripts=scripts) as page:
        for index, item in enumerate(DATA['activity']['items']):
            host = urlsplit(item['url']).hostname
            label = '의회 원문 보기' if host.startswith('council.') else '영상 보기' if 'youtube' in host else '원문 보기'
            row = page.locator('.activity-item').nth(index)
            if scripts:
                row.locator('.activity-link').click()
                page.wait_for_selector('#detailTitle:focus')
                link = page.locator('#detailLink')
            else:
                link = row.locator('noscript .detail-link')
            assert link.get_attribute('href') == item['url']
            assert link.inner_text().replace('↗', '').strip() == label
            if scripts:
                page.keyboard.press('Escape')
                page.wait_for_selector('#activityList:visible')


@pytest.mark.parametrize('name,number', [('index', 3), ('media', 8)])
def test_photo_words(site, name, number):
    with screen(site, name, 1440) as page:
        labels = page.locator('.col-item-meta,.tile-kind').all_inner_texts()
        assert labels.count('사진') == number and '포토' not in labels
        assert page.locator('.media-source').evaluate_all("els => els.length && els.every(e => e.innerText === '↗')")


def test_forums_newest_first(site):
    with screen(site, 'policy') as page:
        cards = page.locator('#policyForums article')
        assert cards.locator('.card-num').all_inner_texts() == ['01', '02', '03']
        assert cards.locator('.policy-meta').all_inner_texts() == ['2026-11-02', '2026-10-29', '2026-10-07']
        expected = sorted(DATA['policy']['forums'], key=lambda row: row['date'], reverse=True)
        assert cards.locator('h3').all_inner_texts() == [item['title'] for item in expected]


@pytest.mark.parametrize('width', [390, 820, 900, 901, 1024, 1440, 1920])
def test_intro_video(site, width):
    with screen(site, 'about', width) as page:
        photo = page.locator('.intro-photo').bounding_box()
        bio = page.locator('.intro-bio').bounding_box()
        video = page.locator('#introVideo video').bounding_box()
        assert video['height'] == pytest.approx(video['width'] * 9 / 16, abs=1)
        if width >= 901:
            assert video['x'] == pytest.approx(bio['x'], abs=1)
            assert video['y'] >= bio['y'] + bio['height'] and video['x'] > photo['x'] + photo['width']
        else:
            assert video['y'] == pytest.approx(max(e['y'] + e['height'] for e in [photo, bio]) + 32, abs=0.5)
            note = page.locator('#introVideo .source-note').bounding_box()
            profile = page.locator('.profile-list').bounding_box()
            assert profile['y'] - (note['y'] + note['height']) == pytest.approx(32, abs=0.5)
        assert page.evaluate('new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(layoutShift))))') <= 0.01


@pytest.mark.parametrize('width', [390, 1440])
def test_strip_links(site, width):
    with screen(site, 'index', width) as page:
        links = page.locator('.hero-strip a.strip-item')
        assert links.count() == 3
        for i, path in enumerate(('activity', 'about', 'policy')):
            link = links.nth(i)
            assert link.evaluate('e => e.href') == urljoin(site[1], path)
            link.hover()
            assert 'underline' in link.locator('.strip-title').evaluate('e => getComputedStyle(e).textDecorationLine')
            page.mouse.move(0, 0)
            link.focus()
            assert 'underline' in link.locator('.strip-title').evaluate('e => getComputedStyle(e).textDecorationLine')
        official = page.locator('.strip-link').inner_text()
        assert official.count('↗') == 1 and '→' not in official
        assert page.locator('.key-activity-card.is-summary').count() == 1
