"""#10432 B1: exercise the assembled pages, not an isolated markup fixture."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
from urllib.parse import quote

import pytest

from _support.static_server import serve_built_site

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
PAGES = ('index', 'about', 'activity', 'policy', 'media', 'news', '404')
ITEMS = json.loads((ROOT / 'static/miraen.json').read_text(encoding='utf-8'))['activity']['items']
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
def screen(site, path, width=390, theme='light', scripts=True):
    browser, url = site
    ctx = browser.new_context(viewport={'width': width, 'height': 844}, reduced_motion='reduce',
                              java_script_enabled=scripts, service_workers='block')
    try:
        ctx.set_default_timeout(6000)
        ctx.route('**/api/site-feedback**', lambda route: route.abort())
        ctx.add_init_script(f"localStorage.setItem('theme','{theme}')")
        page = ctx.new_page()
        assert page.goto(url + path).ok
        page.evaluate('document.fonts.ready')
        if scripts:
            page.evaluate('window.COUNCILLOR_DATA_READY')
            assert page.locator('html').get_attribute('data-theme') == theme
        yield page
    finally:
        ctx.close()


def assert_clear_of_tabs(page):
    page.evaluate('scrollTo(0, document.documentElement.scrollHeight)')
    assert page.evaluate('''() => {
        const tabs = document.querySelector('.mobile-tabbar');
        const limit = tabs.offsetHeight ? tabs.getBoundingClientRect().top : innerHeight;
        const elements = document.querySelectorAll('.site-footer :is(a, button, textarea, p, label, span)');
        return document.documentElement.scrollWidth <= innerWidth && [...elements].every(e =>
            !e.getClientRects().length || e.getBoundingClientRect().bottom <= limit);
    }''')


@pytest.mark.parametrize('name', PAGES)
@pytest.mark.parametrize('width,theme', [(320, 'light'), (390, 'dark'), (820, 'light'), (1440, 'dark')])
def test_10442_feedback(site, name, width, theme):
    with screen(site, name + '.html?q=test#check', width, theme) as page:
        assert page.locator('footer #siteFeedbackOpen').count() == 1
        assert page.locator('footer #siteFeedbackForm').count() == 1
        assert page.locator('script[src$="/site-feedback.js"]').count() == 1
        assert ('Wikimedia Commons' in page.locator('.footer-note').inner_text()) == (name == 'index')
        requests = []

        def intercept(route):
            if route.request.method == 'POST':
                requests.append(route.request.post_data_json['screen']['url'])
            route.abort()

        page.route('**/api/site-feedback**', intercept)
        assert_clear_of_tabs(page)
        page.locator('#siteFeedbackOpen').click()
        body = page.locator('#siteFeedbackBody')
        assert body.evaluate('e => e === document.activeElement')
        tabs = page.locator('.mobile-tabbar').bounding_box()
        if tabs:
            send = page.locator('.site-feedback-send').bounding_box()
            assert send['y'] + send['height'] <= tabs['y']
        page.locator('.site-feedback-send').click()
        assert page.locator('#siteFeedbackError').inner_text() == '내용을 적어 주세요.'
        assert body.get_attribute('aria-invalid') == 'true' and not requests
        assert_clear_of_tabs(page)
        body.fill('확인🙂')
        assert page.locator('#siteFeedbackCount').inner_text() == '3 / 2000'
        with page.expect_event('requestfailed', predicate=lambda r: '/api/site-feedback' in r.url):
            page.locator('.site-feedback-send').click()
        # The public server canonicalizes only the page suffix and home path.
        canonical = site[1] + ('' if name == 'index' else name)
        assert requests in ([site[1] + name + '.html'], [canonical])


@pytest.mark.parametrize('name', PAGES)
def test_10443_current_page_without_script(site, name):
    with screen(site, name + '.html', scripts=False) as page:
        href = './' if name == 'index' else './' + name
        for nav in ('.top-nav', '.mobile-tabbar', '.footer-nav'):
            expected = name in (PAGES[:6] if nav == '.footer-nav' else PAGES[:5])
            current = page.locator(nav + ' a[aria-current]')
            assert current.count() == int(expected), (name, nav)
            if expected:
                assert current.get_attribute('aria-current') == 'page'
                assert current.get_attribute('href') == href
                assert ('active' in (current.get_attribute('class') or '').split()) == (nav != '.footer-nav')


@pytest.mark.parametrize('width', [390, 1440])
def test_10444_native_rows(site, width):
    with screen(site, 'activity.html', width) as page:
        page.wait_for_selector('#activityList[data-activity-ready=true]')
        rows = page.locator('li.activity-item')
        assert rows.count() == len(ITEMS)
        assert page.locator('li.activity-item:is([role],[tabindex])').count() == 0
        assert rows.evaluate_all('''rows => rows.every(row => {
            const a = row.querySelector(':scope > a');
            if (!a || a.getAttribute('href') !== '#' + row.id || !a.querySelector('.item-more')) return false;
            const r = row.getBoundingClientRect();
            const link = a.getBoundingClientRect();
            return link.height >= 44 && ['x','y','width','height'].every(k => Math.abs(r[k]-link[k]) <= 1);
        })''')
        page.locator('#activityFilter').press('Tab')
        first = rows.first.locator('a:focus-visible')
        assert first.evaluate('e => getComputedStyle(e).outlineOffset') == '-4px'
        page.keyboard.press('Enter')
        page.wait_for_selector('#detailTitle:focus')
        assert page.url.endswith('#' + ITEMS[0]['id'])
        header = page.locator('.topbar').bounding_box()
        assert page.locator('#activityBack').bounding_box()['y'] >= header['y'] + header['height']


def without_scripting_media(page):
    # Keep scripts running, but emulate a browser that ignores these media queries.
    removed = page.evaluate('''() => {
        const link = document.querySelector('link[href$="/activity.css"]');
        const rules = Array.from(link.sheet.cssRules);
        const keep = rules.filter(rule => !(rule instanceof CSSMediaRule &&
            rule.conditionText.includes('scripting:')));
        const style = document.createElement('style');
        style.textContent = keep.map(rule => rule.cssText).join('\\n');
        link.replaceWith(style);
        return rules.length - style.sheet.cssRules.length;
    }''')
    assert removed > 0
    page.evaluate('document.fonts.ready')


@pytest.mark.parametrize('width', [320, 390, 820, 1440])
def test_10444_without_scripting_media(site, width):
    with screen(site, 'activity.html', width) as page:
        page.wait_for_selector('#activityList[data-activity-ready=true]')
        rows = page.locator('li.activity-item')
        boxes = '''rows => {
            const box = e => {
                const r = e.getBoundingClientRect();
                return [r.x, r.y, r.width, r.height];
            };
            return rows.map(row => [box(row), box(row.querySelector(':scope > a'))]);
        }'''
        normal = rows.evaluate_all(boxes)
        without_scripting_media(page)
        fallback = rows.evaluate_all(boxes)
        assert len(normal) == len(fallback) == len(ITEMS)
        for original, actual in zip(normal, fallback):
            row, link = actual
            assert row == pytest.approx(original[0], abs=1)
            assert link == pytest.approx(original[1], abs=1)
            assert link == pytest.approx(row, abs=1)
            assert link[3] >= 44


@pytest.mark.parametrize('width', [320, 390, 820, 1440])
def test_10444_empty_row(site, width):
    with screen(site, 'activity.html', width) as page:
        page.locator('#activitySearch').fill('no-record-261226')
        empty = page.locator('#activityEmpty:visible')
        assert empty.locator('a').count() == 0
        metrics = '''e => {
            const s = getComputedStyle(e);
            return [s.display, s.padding, e.getBoundingClientRect().height, s.gridTemplateColumns];
        }'''
        original = empty.evaluate(metrics)
        assert original[:3] == ['grid', '18px 20px', 68]
        without_scripting_media(page)
        assert empty.evaluate(metrics) == original


def test_10444_no_script_content(site):
    with screen(site, 'activity.html', scripts=False) as page:
        rows = page.locator('li.activity-item')
        assert rows.count() == len(ITEMS)
        assert page.locator('a a').count() == 0
        for i, item in enumerate(ITEMS):
            row = rows.nth(i)
            assert row.locator(':scope > a').count() == 1
            assert row.locator(':scope > a').get_attribute('href') == '#' + item['id']
            assert row.locator('noscript').is_visible()
            paragraphs = [s for s in item.get('body', '').split('\n\n') if s]
            assert row.locator('noscript .detail-body p').all_inner_texts() == paragraphs
            if item.get('url'):
                assert row.locator('noscript .detail-link').get_attribute('href') == item['url']


@pytest.mark.parametrize('button,modifiers', [('left', ['Control']), ('middle', [])])
@pytest.mark.parametrize('query', ['', '?scope=all&q=' + quote('토론')])
def test_10444_new_tab(site, button, modifiers, query):
    with screen(site, 'activity.html' + query) as page:
        source = page.url
        link = page.locator('li.activity-item:visible > a').first
        assert link.count() == 1
        target = source + link.get_attribute('href')
        with page.context.expect_page() as popup:
            link.click(button=button, modifiers=modifiers)
        other = popup.value
        try:
            other.wait_for_selector('#detailTitle:focus')
            assert other.url == target
            assert other.locator('#detailTitle').inner_text() in other.title()
            assert page.url == source and page.locator('#activityList').is_visible()
        finally:
            other.close()


@pytest.mark.parametrize('width', [320, 390, 820, 1440])
def test_10446_detail_clearance(site, width):
    with screen(site, 'activity.html', width) as page:
        page.locator('.activity-link').first.click()
        page.wait_for_selector('#detailTitle:focus')
        header = page.locator('.topbar').bounding_box()
        detail = page.locator('#activityDetail').bounding_box()
        assert header['height'] == 60
        assert detail['y'] - (header['y'] + header['height']) == pytest.approx(12, abs=0.5)


@pytest.mark.parametrize('action,index', [('back', 5), ('Escape', 6), ('button', 7)])
@pytest.mark.parametrize('width', [390, 1440])
def test_10446_return_to_row(site, action, index, width):
    with screen(site, 'activity.html', width) as page:
        original = page.title()
        item = ITEMS[index]
        row = page.locator('#' + item['id'])
        row.evaluate("e => e.scrollIntoView({block:'center'})")
        y = page.evaluate('scrollY')
        assert y > 0
        row.click()
        page.wait_for_selector('#detailTitle:focus')
        assert page.title() == item['title'] + ' — ' + original.split(' — ', 1)[1]
        if action == 'back':
            page.go_back()
        elif action == 'button':
            page.locator('#activityBack').click()
        else:
            page.keyboard.press(action)
        page.wait_for_selector('#activityList:visible')
        page.evaluate('new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')
        assert page.title() == original and not page.evaluate('location.hash')
        assert row.locator(':scope > a:focus').count() == 1
        assert abs(page.evaluate('scrollY') - y) <= 1
        page.go_forward()
        page.wait_for_selector('#detailTitle:focus')
        assert page.title() == item['title'] + ' — ' + original.split(' — ', 1)[1]


def test_10446_search_and_return(site):
    query = '?scope=all&q=' + quote('토론')
    with screen(site, 'activity.html' + query) as page:
        original = page.title()
        link = page.locator('li.activity-item:visible > a').last
        assert link.count() == 1
        href = link.get_attribute('href')
        link.evaluate("e => e.scrollIntoView({block:'center'})")
        y = page.evaluate('scrollY')
        link.click()
        page.wait_for_selector('#detailTitle:focus')
        assert page.url.endswith(query + href)
        page.keyboard.press('Escape')
        page.wait_for_selector('#activityList:visible')
        assert page.title() == original and page.url.endswith(query)
        assert page.locator('#activitySearch').input_value() == '토론'
        assert link.evaluate('e => e === document.activeElement')
        assert abs(page.evaluate('scrollY') - y) <= 1


@pytest.mark.parametrize('item', ITEMS[:3], ids=lambda item: item['id'])
def test_10446_direct_title(site, item):
    original = json.loads((ROOT / 'partials/pages.json').read_text(encoding='utf-8'))['activity.html']['title']
    with screen(site, 'activity.html?q=' + quote(item['title'][:2]) + '#' + item['id']) as page:
        page.wait_for_selector('#detailTitle:focus')
        assert page.title() == item['title'] + ' — ' + original.split(' — ', 1)[1]
        page.keyboard.press('Escape')
        page.wait_for_selector('#activityList:visible')
        assert page.title() == original
        assert page.locator('#' + item['id'] + ' > a:focus').count() == 1


@pytest.mark.parametrize('width', [320, 390, 820, 1440])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_10452_bill_links(site, width, theme):
    with screen(site, 'policy.html', width, theme) as page:
        page.locator('#policyBills details').evaluate_all('els => els.forEach(e => e.open = true)')
        rows = page.locator('.bill-row-link')
        assert rows.count() == 61
        assert rows.evaluate_all('''links => links.every(a => {
            const mark = a.querySelector('.ext-mark[aria-hidden=true]');
            const title = a.querySelector('.bill-title');
            const label = a.getAttribute('aria-label') || '';
            return a.target === '_blank' && a.relList.contains('noopener') && mark?.textContent === '↗' &&
                a.querySelectorAll('.ext-mark').length === 1 && label.includes(title.textContent) &&
                label.endsWith('(새 탭)') && mark.getBoundingClientRect().right <= a.getBoundingClientRect().right + 1;
        })''')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        if width == 1440:
            for part in ('.bill-number', '.bill-title', '.bill-date', '.bill-result'):
                assert len(set(rows.locator(part).evaluate_all('els => els.map(e => e.offsetLeft)'))) == 1
        page.keyboard.press('Tab')
        rows.first.focus()
        assert rows.first.evaluate("e => e.matches(':focus-visible')")
        assert 'underline' in rows.first.locator('.bill-title').evaluate('e => getComputedStyle(e).textDecorationLine')
        heights = rows.evaluate_all('els => els.map(e => e.offsetHeight)')
        rows.locator('.ext-mark').evaluate_all('els => els.forEach(e => e.remove())')
        assert rows.evaluate_all('els => els.map(e => e.offsetHeight)') == heights
