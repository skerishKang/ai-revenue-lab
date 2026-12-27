# -*- coding: utf-8 -*-
"""#10451: first-paint speed — font loading, long cache, photo sizes, hero preload, search action."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from _support.static_server import serve_static_site

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
PAGES = ('index', 'about', 'activity', 'policy', 'media', 'news', '404')
CHROME = os.getenv('B61_CHROME_PATH') or r'C:\Program Files\Google\Chrome\Application\chrome.exe'
PAGES_JSON = json.loads((ROOT / 'partials/pages.json').read_text(encoding='utf-8'))


def webp_size(path: Path):
    data = path.read_bytes()
    assert data[:4] == b'RIFF' and data[8:12] == b'WEBP', path
    chunk = data[12:16]
    if chunk == b'VP8X':
        return 1 + int.from_bytes(data[24:27], 'little'), 1 + int.from_bytes(data[27:30], 'little')
    if chunk == b'VP8 ':
        return (int.from_bytes(data[26:28], 'little') & 0x3FFF,
                int.from_bytes(data[28:30], 'little') & 0x3FFF)
    if chunk == b'VP8L':
        bits = int.from_bytes(data[21:25], 'little')
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    raise AssertionError(f'unknown webp chunk {chunk!r}')


@pytest.fixture(scope='module')
def dist(tmp_path_factory):
    out = tmp_path_factory.mktemp('imr-10451-dist')
    run = subprocess.run([sys.executable, 'scripts/build-dist', '--out', str(out)],
                         cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
    assert run.returncode == 0, run.stdout + run.stderr
    return out


@pytest.fixture(scope='module')
def browser_site(dist):
    if sync_playwright is None or not Path(CHROME).is_file():
        pytest.skip('Headless Playwright/Chrome unavailable')
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, executable_path=CHROME)
        with serve_static_site(dist) as url:
            try:
                yield browser, url
            finally:
                browser.close()


def test_10451_about_font_preloads_are_gone():
    about = PAGES_JSON['about.html']['subsetPreloads']
    assert 'PretendardVariable.subset' not in about
    assert 'rel="preload"' not in about


def test_10451_body_font_css_is_not_render_blocking():
    sys.path.insert(0, str(ROOT / 'scripts'))
    import assemble
    for page in PAGES:
        html = assemble.render(f'{page}.html')
        head = html.split('</head>')[0]
        noscript = re.search(
            r'<noscript>\s*<link rel="stylesheet"[^>]*pretendard-variable-dynamic-subset\.css[^>]*>',
            head)
        assert noscript, page
        outside = re.sub(r'<noscript>.*?</noscript>', '', head, flags=re.S)
        links = re.findall(r'<link\b[^>]*pretendard-variable-dynamic-subset\.css[^>]*>', outside)
        assert len(links) == 1, (page, links)
        loader = links[0]
        assert 'rel="stylesheet"' in loader and 'media="print"' in loader and 'onload=' in loader, loader
        assert "this.media='all'" in loader or "l.media='all'" in loader, loader
        # The script-off fallback is the only blocking copy.
        blocking = re.findall(r'<link\b[^>]*rel="stylesheet"[^>]*>', outside)
        assert all('pretendard-variable-dynamic-subset.css' not in tag or 'media="print"' in tag
                   for tag in blocking), (page, blocking)


def test_10451_fallback_font_faces_stay_at_or_under_three_rules():
    rules = []
    for path in (ROOT / 'static' / 'css').rglob('*.css'):
        css = path.read_text(encoding='utf-8')
        rules += re.findall(r'@font-face\s*\{[^}]*Pretendard Fallback[^}]*\}', css)
    assert len(rules) <= 3, f'fallback @font-face rules: {len(rules)}'


def test_10451_body_font_fallback_keeps_layout_metrics():
    css = (ROOT / 'static' / 'css' / 'base.css').read_text(encoding='utf-8')
    assert '@font-face' in css and 'Pretendard Fallback' in css
    assert 'size-adjust:' in css and 'ascent-override:' in css and 'descent-override:' in css
    assert '"Pretendard Variable", "Pretendard", "Pretendard Fallback"' in css


def test_10451_activity_count_is_prerendered_before_script(dist):
    data = json.loads((ROOT / 'static' / 'miraen.json').read_text(encoding='utf-8'))
    html = (dist / 'activity.html').read_text(encoding='utf-8')
    slot = f'<p class="activity-status" id="activityCount" role="status">{len(data["activity"]["items"])}건</p>'
    assert slot in html
    assert '<p class="activity-status" id="activityCount" role="status" hidden>' not in html


def test_10451_body_font_loads_with_scripts_off(browser_site):
    browser, url = browser_site
    ctx = browser.new_context(viewport={'width': 390, 'height': 844}, java_script_enabled=False,
                              reduced_motion='reduce', service_workers='block')
    try:
        ctx.route('**/api/site-feedback**', lambda route: route.abort())
        page = ctx.new_page()
        page.goto(url + 'about.html', wait_until='load')
        page.evaluate('document.fonts.ready')
        state = page.evaluate('''() => ({
            family: getComputedStyle(document.body).fontFamily,
            loaded: [...document.fonts].some(f => f.family.replace(/["']/g, '').includes('Pretendard') && f.status === 'loaded')
        })''')
        assert 'Pretendard Variable' in state['family']
        assert state['loaded'] is True, state
    finally:
        ctx.close()


def test_10451_hashed_asset_folder_and_no_duplicate_addresses(dist):
    versions = [p for p in (dist / 'v').iterdir() if p.is_dir()]
    assert len(versions) == 1, versions
    version = versions[0]
    assert re.fullmatch(r'[0-9a-f]{12,}', version.name), version.name
    assets = version / 'static'
    for rel in ('css/base.css', 'css/components.css', 'css/pages/home.css', 'css/pages/about.css',
                'fonts/maruburi.css', 'fonts/pretendard/pretendard-variable-dynamic-subset.css',
                'fonts/maruburi/MaruBuri-Bold.woff2', 'app.js', 'site-feedback.js'):
        assert (assets / rel).is_file(), rel
    # The same file must not exist under the old /static address as well.
    for path in assets.rglob('*'):
        if path.is_file():
            rel = path.relative_to(assets)
            assert not (dist / 'static' / rel).exists(), rel
    assert not (dist / 'static' / 'css').exists()
    assert not (dist / 'static' / 'fonts').exists()
    assert not (dist / 'static' / 'app.js').exists()
    assert not (dist / 'static' / 'site-feedback.js').exists()
    assert (dist / 'static' / 'miraen.json').is_file()
    assert (dist / 'static' / 'images' / 'profile-portrait-beige.webp').is_file()

    prefix = f'./v/{version.name}/static/'
    old_refs = ('./static/css/', './static/fonts/', './static/app.js', './static/site-feedback.js')
    for page in PAGES:
        html = (dist / f'{page}.html').read_text(encoding='utf-8')
        for old in old_refs:
            assert old not in html, (page, old)
        refs = re.findall(r'(?:href|src)="(\./v/[^"]+)"', html)
        assert refs, page
        for ref in refs:
            assert ref.startswith(prefix), (page, ref)
            assert (dist / ref[2:]).is_file(), (page, ref)

    # Every relative font URL inside the hashed CSS still resolves from its new place.
    for css in assets.rglob('*.css'):
        text = css.read_text(encoding='utf-8')
        for raw in re.findall(r'url\(([^)]+)\)', text):
            target = raw.strip().strip('"\'')
            if target.startswith(('data:', 'http://', 'https://', '#')):
                continue
            if target.startswith('/'):
                resolved = dist / target.lstrip('/')
            else:
                resolved = (css.parent / target.split('?')[0].split('#')[0]).resolve()
            assert resolved.is_file(), (css.relative_to(dist), target)


def test_10451_headers_only_make_v_immutable(dist):
    headers = (dist / '_headers').read_text(encoding='utf-8')
    lines = [line.rstrip() for line in headers.splitlines() if line.strip()]
    rules = [line for line in lines if not line.startswith((' ', '\t'))]
    assert rules == ['/v/*'], rules
    assert any(line.strip() == 'Cache-Control: public, max-age=31536000, immutable' for line in lines)
    assert sum('Cache-Control' in line for line in lines) == 1


def _load_build_module():
    sys.path.insert(0, str(ROOT / 'scripts'))
    loader = importlib.machinery.SourceFileLoader('build_dist_10451', str(ROOT / 'scripts' / 'build-dist'))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_10451_content_hash_tracks_changes_and_is_stable(tmp_path, dist):
    module = _load_build_module()
    source = tmp_path / 'static'
    (source / 'css').mkdir(parents=True)
    (source / 'fonts').mkdir()
    (source / 'css' / 'base.css').write_text('body { color: #000; }', encoding='utf-8')
    (source / 'fonts' / 'face.woff2').write_bytes(b'font-one')
    (source / 'app.js').write_text('console.log(1);', encoding='utf-8')
    first = module.bundle_version(source)
    assert first == module.bundle_version(source)
    assert re.fullmatch(r'[0-9a-f]{12,}', first)
    (source / 'css' / 'base.css').write_text('body { color: #111; }', encoding='utf-8')
    second = module.bundle_version(source)
    assert second != first
    assert module.bundle_version(ROOT / 'static') == next((dist / 'v').iterdir()).name


def test_10451_about_photo_has_small_variants_and_sizes(dist):
    html = (dist / 'about.html').read_text(encoding='utf-8')
    photo = re.search(r'<img\s+class="intro-photo"[^>]*>', html, re.S)
    assert photo is not None
    tag = photo.group(0)
    srcset = re.search(r'srcset="([^"]+)"', tag)
    sizes = re.search(r'sizes="([^"]+)"', tag)
    assert srcset and sizes, tag
    candidates = []
    for part in srcset.group(1).split(','):
        url, width = part.strip().split()
        assert width.endswith('w')
        candidates.append((url, int(width[:-1])))
    widths = [w for _, w in candidates]
    assert widths == sorted(widths) and max(widths) == 500
    assert 300 <= min(widths) <= 360 and any(360 < w < 500 for w in widths), widths
    assert '288px' in sizes.group(1) and '360px' in sizes.group(1), sizes.group(1)
    original = ROOT / 'static' / 'images' / 'profile-portrait-beige.webp'
    owidth, oheight = webp_size(original)
    assert (owidth, oheight) == (500, 641)
    for url, width in candidates:
        assert url.startswith('./static/images/'), url
        path = dist / url[2:]
        assert path.is_file(), url
        w, h = webp_size(path)
        assert w == width, (url, w, width)
        assert abs(h - round(oheight * width / owidth)) <= 1, (url, w, h)
        assert path.stat().st_size < original.stat().st_size


def test_10451_about_photo_lossy_500_keeps_frame_and_original():
    images = ROOT / 'static' / 'images'
    original = images / 'profile-portrait-beige.webp'
    lossy = images / 'profile-portrait-beige-500-q90.webp'
    assert original.is_file() and lossy.is_file()
    assert webp_size(lossy) == (500, 641)
    assert lossy.stat().st_size < original.stat().st_size
    try:
        from PIL import Image, ImageChops
    except ImportError:
        return
    a = Image.open(original).convert('RGB')
    b = Image.open(lossy).convert('RGB')
    assert a.size == b.size == (500, 641)
    diff = ImageChops.difference(a, b)
    px = list(diff.getdata())
    mad = sum(sum(c) for c in px) / (len(px) * 3)
    assert mad < 2.0, mad


def test_10451_about_photo_resize_only_no_crop_or_retouch():
    try:
        from PIL import Image, ImageChops
    except ImportError:
        pytest.skip('Pillow unavailable')
    images = ROOT / 'static' / 'images'
    original = Image.open(images / 'profile-portrait-beige.webp').convert('RGB')
    for width in (320, 400):
        path = images / f'profile-portrait-beige-{width}.webp'
        variant = Image.open(path).convert('RGB')
        expected_size = (width, round(original.height * width / original.width))
        assert variant.size == expected_size
        expected = original.resize(expected_size, Image.LANCZOS)
        diff = ImageChops.difference(expected, variant)
        assert diff.getbbox() is None, f'{path.name} is not a pure downscale of the original'


def test_10451_about_photo_picks_sharp_variant_by_density(browser_site):
    browser, url = browser_site
    picked = {}
    for scale in (1, 2, 3):
        ctx = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=scale,
                                  reduced_motion='reduce', service_workers='block')
        try:
            ctx.route('**/api/site-feedback**', lambda route: route.abort())
            ctx.add_init_script("localStorage.setItem('theme','light')")
            page = ctx.new_page()
            page.goto(url + 'about.html', wait_until='load')
            page.evaluate('document.fonts.ready')
            picked[scale] = page.locator('.intro-photo').evaluate('e => e.currentSrc')
        finally:
            ctx.close()
    assert 'profile-portrait-beige-320.webp' in picked[1], picked
    assert picked[2].endswith('profile-portrait-beige-500-q90.webp'), picked
    assert picked[3].endswith('profile-portrait-beige-500-q90.webp'), picked


def test_10451_home_hero_preloads_one_per_width_and_media_first_row_eager(dist, browser_site):
    index = (dist / 'index.html').read_text(encoding='utf-8')
    preloads = re.findall(r'<link[^>]+rel="preload"[^>]*>', index)
    hero = [tag for tag in preloads if 'hero-panorama' in tag]
    assert len(hero) == 2, hero
    mobile = [tag for tag in hero if 'hero-panorama-mobile.webp' in tag]
    desktop = [tag for tag in hero if 'hero-panorama.webp' in tag and 'hero-panorama-mobile' not in tag]
    assert len(mobile) == 1 and len(desktop) == 1
    assert 'as="image"' in mobile[0] and 'media="(max-width: 760px)"' in mobile[0]
    assert 'as="image"' in desktop[0] and 'media="(min-width: 761px)"' in desktop[0]

    media = (dist / 'media.html').read_text(encoding='utf-8')
    imgs = re.findall(r'<img class="tile-thumb"[^>]*>', media)
    assert len(imgs) >= 6
    for tag in imgs[:3]:
        assert 'loading="lazy"' not in tag, tag
    for tag in imgs[3:]:
        assert 'loading="lazy"' in tag, tag

    browser, url = browser_site
    for width, expected, forbidden in ((390, 'hero-panorama-mobile.webp', 'hero-panorama.webp'),
                                       (1440, 'hero-panorama.webp', 'hero-panorama-mobile.webp')):
        ctx = browser.new_context(viewport={'width': width, 'height': 844 if width == 390 else 900},
                                  reduced_motion='reduce', service_workers='block')
        try:
            ctx.route('**/api/site-feedback**', lambda route: route.abort())
            ctx.add_init_script("localStorage.setItem('theme','light')")
            page = ctx.new_page()
            seen = []
            page.on('request', lambda req: seen.append(req.url))
            page.goto(url + 'index.html', wait_until='load')
            page.wait_for_timeout(300)
            hero_urls = [u for u in seen if 'hero-panorama' in u]
            assert any(u.endswith(expected) for u in hero_urls), hero_urls
            if width == 390:
                assert not any(u.endswith(forbidden) for u in hero_urls), hero_urls
            else:
                assert not any(u.endswith('hero-panorama-mobile.webp') for u in hero_urls), hero_urls
        finally:
            ctx.close()


def test_10451_home_search_posts_to_clean_activity_url(dist, browser_site):
    index = (dist / 'index.html').read_text(encoding='utf-8')
    assert '<form class="home-search" action="./activity"' in index
    assert 'action="./activity.html"' not in index
    browser, url = browser_site
    ctx = browser.new_context(viewport={'width': 390, 'height': 844}, java_script_enabled=False,
                              reduced_motion='reduce', service_workers='block')
    try:
        ctx.route('**/api/site-feedback**', lambda route: route.abort())
        page = ctx.new_page()
        page.goto(url + 'index.html', wait_until='load')
        page.fill('.home-search-input', '주차')
        page.click('.home-search-go')
        page.wait_for_url(lambda target: 'q=' in target)
        path = page.evaluate('location.pathname')
        assert path == '/activity', path
        assert page.locator('.activity-item').count() >= 1
    finally:
        ctx.close()
