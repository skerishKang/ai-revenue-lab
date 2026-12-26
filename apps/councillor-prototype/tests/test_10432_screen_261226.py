"""#10432: measure the built pages, including the pixels around form controls."""
from collections import Counter
from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path
import re

import pytest

from _support.static_server import serve_built_site

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
WIDTHS = (320, 390, 820, 1440)
PAGES = ('index', 'activity', 'policy', 'media', 'about', 'news', '404')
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
def screen(site, name, width, theme='light', scale=1):
    browser, url = site
    page = browser.new_page(viewport={'width': width, 'height': 844}, reduced_motion='reduce',
                            device_scale_factor=scale, service_workers='block')
    try:
        page.set_default_timeout(8000)
        page.route('**/api/site-feedback**', lambda route: route.abort())
        page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
        assert page.goto(url + name + '.html').ok
        page.evaluate('document.fonts.ready')
        assert page.locator('html').get_attribute('data-theme') == theme
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        yield page
    finally:
        page.close()


@pytest.mark.parametrize('width,scale', [(w, 1) for w in WIDTHS] + [(390, 3)])
def test_10433_media_frames_and_sources(site, width, scale):
    with screen(site, 'media', width, scale=scale) as page:
        photos = page.locator('#mediaGrid .tile-thumb')
        boxes = photos.evaluate_all('''images => images.map(e => {
            const {width, height} = e.getBoundingClientRect();
            return [width, height, e.sizes];
        })''')
        assert len(boxes) == 13
        for w, h, sizes in boxes:
            assert w > 0 and abs(h - w * 3 / 4) <= 1, (w, h)
            assert sizes == '(max-width: 600px) 100vw, (max-width: 1100px) 50vw, 33vw'
        if width == 390:
            photo = photos.nth(1)
            photo.scroll_into_view_if_needed()
            page.wait_for_function('document.querySelectorAll(".tile-thumb")[1].naturalWidth > 0')
            assert photo.evaluate('e => e.currentSrc').endswith('-640.webp')
            w, h, _ = boxes[1]
            assert max(w / 640, h / 480) * scale <= 1.6


@pytest.mark.parametrize('width', WIDTHS)
def test_10434_jump_clears_sticky_header(site, width):
    with screen(site, 'policy', width) as page:
        for target in ('policyForumsTitle', 'policyVideosTitle', 'billSearch'):
            page.evaluate('scrollTo(0, 0)')
            page.locator(f'.policy-jump a[href="#{target}"]').click()
            top = page.locator('#' + target).bounding_box()['y']
            bottom = page.locator('.topbar').evaluate('e => e.getBoundingClientRect().bottom')
            assert top >= bottom + 8 and abs(top - 80) <= 1, (target, top, bottom)
            if target == 'billSearch':
                assert page.locator('#billSearch:focus').count() == 1


def contrast(a, b):
    def linear(c):
        v = c / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    def luminance(rgb):
        r, g, b = map(linear, rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05

    lo, hi = sorted((luminance(a), luminance(b)))
    return hi / lo


def left_edge(page, control):
    # Sample the straight side, away from rounded corners, text and the caret.
    image = pytest.importorskip('PIL.Image')
    control.evaluate("e => e.scrollIntoView({block: 'center'})")
    rect = control.bounding_box()
    x = round(rect['x'])
    y = round(rect['y'] + rect['height'] / 2)
    clip = {'x': x - 8, 'y': y, 'width': 16, 'height': 1}
    pixels = image.open(BytesIO(page.screenshot(clip=clip))).convert('RGB')
    return [pixels.getpixel((i, 0)) for i in range(pixels.width)]


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width', WIDTHS)
def test_10435_placeholder_contrast(site, theme, width):
    for name in ('index', 'activity', 'policy'):
        with screen(site, name, width, theme) as page:
            field = page.locator('input[type=search]')
            color, opacity = field.evaluate('''e => {
                const p = getComputedStyle(e, '::placeholder');
                return [p.color, p.opacity];
            }''')
            fg = tuple(map(int, re.findall(r'\d+', color)))
            bg = left_edge(page, field)[12]
            assert opacity == '1' and contrast(fg, bg) >= 4.5, (name, fg, bg)


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width', [390, 1440])
def test_10436_field_edges_and_search_shape(site, theme, width):
    shapes = []
    for name in ('index', 'activity', 'policy'):
        with screen(site, name, width, theme) as page:
            field = page.locator('input[type=search]')
            shapes.append(field.evaluate('''e => {
                const c = getComputedStyle(e);
                return [c.height, c.backgroundColor, c.borderRadius];
            }'''))
            controls = [field]
            if name == 'activity':
                controls.append(page.locator('#activityFilter'))
            for control in controls:
                edge = left_edge(page, control)
                assert contrast(edge[8], edge[7]) >= 3, (name, edge[8], edge[7])
    assert shapes[0] == shapes[1] == shapes[2], shapes


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width', [390, 1440])
def test_10437_keyboard_outline(site, theme, width):
    with screen(site, 'index', width, theme) as page:
        targets = ['.brand', '.home-search-input', '.footer-nav a:first-child']
        if width == 1440:
            targets.insert(1, '.top-nav a:not(.active)')
        for selector in targets:
            for _ in range(80):
                page.keyboard.press('Tab')
                if page.locator(selector + ':focus-visible').count():
                    break
            else:
                pytest.fail(f'Tab did not reach {selector}')
            focused = page.locator(':focus-visible')
            assert focused.evaluate('e => getComputedStyle(e).opacity') == '1'
            edge = left_edge(page, focused)
            assert contrast(edge[4], edge[2]) >= 3, (selector, edge[4], edge[2])


@pytest.mark.parametrize('width', [390, 1440])
def test_10437_activity_outline_not_clipped(site, width):
    with screen(site, 'activity', width, 'dark') as page:
        page.locator('#activityFilter').press('Tab')
        first = page.locator('.activity-item:first-child:focus-visible')
        edge = left_edge(page, first)
        offset = first.evaluate('e => parseInt(getComputedStyle(e).outlineOffset)')
        assert contrast(edge[7 - offset], edge[5 - offset]) >= 3, edge


@pytest.mark.parametrize('width', [320, 390, 820, 900, 901, 1024, 1440, 1920])
def test_10438_home_thumbnails(site, width):
    with screen(site, 'index', width) as page:
        thumbs = page.locator('.col-thumb').evaluate_all('''images => images.map(e => {
            const {width, height} = e.getBoundingClientRect();
            return [width, height, e.sizes];
        })''')
        assert thumbs and all(t == [120, 90, '120px'] for t in thumbs), thumbs


@pytest.mark.parametrize('width,rows', [(320, 2), (390, 2), (820, 1)])
def test_10439_footer_targets(site, width, rows):
    for name in PAGES:
        with screen(site, name, width) as page:
            links = page.locator('.footer-nav a').evaluate_all('''links => links.map(e => {
                const {width, height, top} = e.getBoundingClientRect();
                return [width, height, top];
            })''')
            assert len(links) == 7 and len({top for _, _, top in links}) == rows, (name, links)
            assert all(min(w, h) >= 44 for w, h, _ in links), (name, links)


@pytest.mark.parametrize('width', [390, 900, 901, 1024, 1280, 1440, 1920])
def test_10440_policy_rows(site, width):
    with screen(site, 'policy', width) as page:
        def rows(selector):
            tops = page.locator(selector + ' > *').evaluate_all('els => els.map(e => e.offsetTop)')
            return list(Counter(tops).values())

        assert rows('#policyForums') == ([3] if width > 900 else [1] * 3)
        videos = rows('#policyVideos')
        if width > 900:
            assert videos in ([2, 2], [4]), videos
        else:
            assert videos == [1] * 4


@pytest.mark.parametrize('width', [1024, 1360, 1440, 1920, 2560])
def test_10441_header_edges(site, width):
    with screen(site, 'index', width) as page:
        bar = page.locator('.topbar').bounding_box()
        assert (bar['x'], bar['width'], bar['height']) == (0, width, 60)
        assert page.locator('.topbar').evaluate('e => getComputedStyle(e).borderBottomWidth') == '1px'
        body = page.locator('.section-inner').first.bounding_box()
        logo = page.locator('.brand').bounding_box()
        buttons = page.locator('.top-actions-frame').bounding_box()
        assert body['width'] == (968 if width == 1024 else 1280)
        assert body['x'] == (width - body['width']) / 2
        assert abs(logo['x'] - body['x']) <= 1
        assert abs(buttons['x'] + buttons['width'] - body['x'] - body['width']) <= 1
