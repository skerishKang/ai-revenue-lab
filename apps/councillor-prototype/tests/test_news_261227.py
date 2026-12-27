# -*- coding: utf-8 -*-
"""#10451 news follow-up: add one notice and remove date labels from every news card."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from _support.static_server import serve_built_site

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
CHROME = os.getenv('B61_CHROME_PATH') or r'C:\Program Files\Google\Chrome\Application\chrome.exe'
NEW_ITEM = {
    'date': '2026-12-27',
    'title': '더 빠르고 보기 편하게',
    'changes': [
        '휴대폰에서 첫 화면이 더 빨리 열립니다.',
        '미디어 사진이 잘리지 않고 선명하게 보입니다.',
        '의정활동을 검색하면 몇 건을 찾았는지 알려 드리고, 날짜로도 찾을 수 있습니다.',
        '사진을 크게 볼 때 옆으로 밀어 넘길 수 있습니다.',
        '모든 쪽 아래에서 의원실 전화번호를 보고, 사이트 오류·불편을 알릴 수 있습니다.',
    ],
}


def load_data():
    raw = (ROOT / 'static' / 'miraen.json').read_bytes()
    assert b'\r\n' not in raw
    assert b'\xef\xbb\xbf' not in raw
    assert b'\xef\xbf\xbd' not in raw
    return json.loads(raw.decode('utf-8'))


@pytest.fixture(scope='module')
def dist(tmp_path_factory):
    out = tmp_path_factory.mktemp('imr-news-dist')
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
        with serve_built_site(ROOT) as url:
            try:
                yield browser, url
            finally:
                browser.close()


def test_new_news_item_is_first_exact_and_dates_stay_for_order():
    data = load_data()
    news = data['news']
    assert news[0] == NEW_ITEM
    assert len(news) == 9
    assert [n['date'] for n in news] == sorted((n['date'] for n in news), reverse=True)


def test_news_html_has_new_copy_latest_order_and_no_dates(dist):
    data = load_data()
    html = (dist / 'news.html').read_text(encoding='utf-8')
    cards = re.findall(r'<article class="info-card site-change">(.*?)</article>', html, re.S)
    assert len(cards) == len(data['news']) == 9
    assert all('<time' not in card and 'datetime' not in card for card in cards)
    assert all(not re.search(r'\d{4}-\d{2}-\d{2}', card) for card in cards)
    titles = [re.search(r'<h2>(.*?)</h2>', card, re.S).group(1) for card in cards]
    expected = [n['title'] for n in sorted(data['news'], key=lambda n: n['date'], reverse=True)]
    assert titles == expected
    first = cards[0]
    assert '<h2>더 빠르고 보기 편하게</h2>' in first
    for change in NEW_ITEM['changes']:
        assert f'<li>{change}</li>' in first


def test_news_css_removes_date_style_and_softens_title_top_margin():
    css = (ROOT / 'static' / 'css' / 'pages' / 'news.css').read_text(encoding='utf-8')
    assert '.site-change time' not in css
    assert re.search(r'\.site-change h2\s*\{[^}]*margin:\s*0 0 8px', css)


@pytest.mark.parametrize('scripts', [True, False])
def test_news_first_card_and_spacing_with_or_without_scripts(browser_site, scripts):
    browser, url = browser_site
    ctx = browser.new_context(viewport={'width': 390, 'height': 844}, reduced_motion='reduce',
                              java_script_enabled=scripts, service_workers='block')
    try:
        ctx.route('**/api/site-feedback**', lambda route: route.abort())
        ctx.add_init_script("localStorage.setItem('theme','light')")
        page = ctx.new_page()
        page.goto(url + 'news.html', wait_until='load')
        page.evaluate('document.fonts.ready')
        if scripts:
            page.evaluate('window.COUNCILLOR_DATA_READY')
        state = page.evaluate('''() => {
            const cards = [...document.querySelectorAll('#siteChangeList .site-change')];
            const first = cards[0];
            const card = first.getBoundingClientRect();
            const h2 = first.querySelector('h2').getBoundingClientRect();
            const cs = getComputedStyle(first);
            return {
                count: cards.length,
                titles: cards.map(c => c.querySelector('h2').textContent),
                firstTitle: first.querySelector('h2').textContent,
                firstItems: [...first.querySelectorAll('li')].map(li => li.textContent),
                times: document.querySelectorAll('#siteChangeList time').length,
                cardDateText: cards.some(c => /\\d{4}-\\d{2}-\\d{2}/.test(c.textContent)),
                topGap: h2.top - card.top,
                paddingTop: parseFloat(cs.paddingTop),
                paddingLeft: parseFloat(cs.paddingLeft),
                marginTop: parseFloat(getComputedStyle(first.querySelector('h2')).marginTop),
            };
        }''')
        assert state['count'] == 9
        assert state['firstTitle'] == NEW_ITEM['title']
        assert state['firstItems'] == NEW_ITEM['changes']
        assert state['times'] == 0 and state['cardDateText'] is False
        data = load_data()
        assert state['titles'] == [n['title'] for n in sorted(data['news'], key=lambda n: n['date'], reverse=True)]
        assert state['marginTop'] == 0
        assert abs(state['topGap'] - state['paddingTop']) <= 2
        assert abs(state['topGap'] - state['paddingLeft']) <= 8
    finally:
        ctx.close()
