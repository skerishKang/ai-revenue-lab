# -*- coding: utf-8 -*-
"""#9037: photo-date and desktop sidebar browser checks."""
from __future__ import annotations
import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
import pytest
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from _support.static_server import (configured_base_url, serve_static_site, serve_built_site)

ROOT = Path(__file__).resolve().parents[1]
CHROME = next((p for p in (os.environ.get("B61_CHROME_PATH"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe") if p and Path(p).is_file()), None)
BASELINE = ROOT / "docs" / "design-9037" / "baseline-mobile.json"

@pytest.fixture(scope="module")
def site():
    if sync_playwright is None or not CHROME or not Path(CHROME).is_file():
        pytest.skip("Playwright/Chrome unavailable")
    with serve_built_site(ROOT) as site_url:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=str(CHROME))
            try:
                yield browser, site_url
            finally:
                browser.close()

def make_page(site, uri, width, theme="light"):
    browser,base=site
    page=browser.new_page(viewport={"width":width,"height":900 if width>=1100 else 844},
                          color_scheme="light",reduced_motion="reduce",device_scale_factor=1)
    page.add_init_script("localStorage.setItem('theme',"+repr(theme)+");")
    page.route("**/*",lambda route: route.continue_()
        if route.request.url.startswith(base) else route.abort())
    page.goto(base+uri,wait_until="load")
    page.evaluate("document.fonts.ready")
    return page

def detail(site,width,theme="light"):
    page=make_page(site,"activity.html",width,theme)
    page.locator("#activityList > .activity-item").first.click()
    page.locator("#activityDetail:not([hidden])").wait_for()
    return page

MEASURE="""() => {
 const rect=e=>{const r=e.getBoundingClientRect();
  return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width,height:r.height}};
 const ids=['activityDetail','detailTitle','detailDate','detailBody','detailTerms',
   'detailLink','activityShare','shareStatus'];
 const boxes={};
 for(const id of ids){const el=document.getElementById(id);boxes[id]=rect(el);}
 boxes.para=rect(document.querySelector('#detailBody p'));
 const pane=document.getElementById('activityDetail');
 const p=document.querySelector('#detailBody p');
 return {boxes,grid:getComputedStyle(pane).display,
   order:[...pane.children].map(e=>e.id),
   font:parseFloat(getComputedStyle(p).fontSize),
   overflow:document.documentElement.scrollWidth-document.documentElement.clientWidth};
}"""

def test_photo_date_is_same_as_card_and_readable(site):
    page=make_page(site,"media.html",1440)
    try:
        card=page.locator("#mediaGrid [data-media-thumb]").nth(1)
        date=card.locator(".tile-notes li").last.inner_text().strip()
        assert date=="2026-06-15"
        card.click()
        page.locator("#mediaLightbox[open]").wait_for()
        field=page.locator("#lightboxDate")
        assert field.is_visible()
        assert field.inner_text()==date
        assert field.get_attribute("datetime")==date
        assert field.evaluate("(e)=>e.tagName")=="TIME"
        assert page.evaluate("""() => {
          const t=document.getElementById('lightboxTitle');
          const d=document.getElementById('lightboxDate');
          const s=document.getElementById('lightboxSource');
          return !!(t.compareDocumentPosition(d)&Node.DOCUMENT_POSITION_FOLLOWING)
            && !!(d.compareDocumentPosition(s)&Node.DOCUMENT_POSITION_FOLLOWING);
        }""")
    finally: page.close()

def test_home_meeting_photo_shows_its_existing_date(site):
    page=make_page(site,"index.html",1440)
    try:
        card=page.locator("#homeMedia [data-media-thumb]").first
        assert "제1차 산업건설위원회" in card.get_attribute("data-media-title")
        card.click()
        page.locator("#mediaLightbox[open]").wait_for()
        field=page.locator("#lightboxDate")
        assert field.is_visible()
        assert field.inner_text().strip()=="2026-06-15"
        assert field.get_attribute("datetime")=="2026-06-15"
        assert page.evaluate("""() => {
            const title=document.getElementById('lightboxTitle');
            const date=document.getElementById('lightboxDate');
            const source=document.getElementById('lightboxSource');
            return !!(title.compareDocumentPosition(date)&Node.DOCUMENT_POSITION_FOLLOWING)
                && !!(date.compareDocumentPosition(source)&Node.DOCUMENT_POSITION_FOLLOWING);
        }""")
    finally: page.close()


def test_profile_has_no_date(site):
    page=make_page(site,"media.html",1440)
    try:
        page.locator("#mediaGrid [data-media-thumb]").first.click()
        page.locator("#mediaLightbox[open]").wait_for()
        assert page.locator("#lightboxDate").is_hidden()
    finally: page.close()

@pytest.mark.parametrize("width,theme",[(1440,"light"),(1440,"dark"),(1280,"light")])
def test_desktop_sidebar_280_and_dom_order(site,width,theme):
    page=detail(site,width,theme)
    try:
        m=page.evaluate(MEASURE);b=m["boxes"]
        assert m["grid"]=="grid",m
        for key in ("detailDate","detailLink","activityShare"):
            assert abs(b[key]["width"]-280)<=1,(key,m)
            assert abs(b[key]["x"]-b["detailBody"]["right"]-56)<=2,(key,m)
        assert b["detailBody"]["width"]<=40*m["font"]+1,m
        assert b["para"]["width"]<=40*m["font"]+1,m
        assert b["detailLink"]["bottom"]<=b["activityShare"]["y"]+1,m
        ids=m["order"]
        order=["detailTitle","detailDate","detailBody","detailTerms","detailLink","activityShare"]
        assert all(k in ids for k in order),ids
        assert list(map(ids.index,order))==sorted(map(ids.index,order)),ids
        assert m["overflow"]<=1,m
    finally: page.close()

@pytest.mark.parametrize("width",[1100,820,390])
def test_mobile_unchanged_under_1101(site,width):
    before=json.loads(BASELINE.read_text(encoding="utf-8"))[str(width)]
    page=detail(site,width)
    try:
        after=page.evaluate(MEASURE)
        # #10446: leave 12px below the sticky header. The old 1100px
        # capture stopped at the end of the shorter, form-free document.
        header = page.locator('.topbar').bounding_box()
        assert header['y'] == 0 and header['height'] == 60
        detail_top = header['height'] + 12
        shift = detail_top - round(before['boxes']['activityDetail']['y'])
        assert page.locator('#activityBack').bounding_box()['y'] >= detail_top
        for key in ("activityDetail","detailTitle","detailDate","detailBody",
                    "detailTerms","detailLink","activityShare","para"):
            for prop in ("x","y","width","height"):
                expected = before["boxes"][key][prop] + (shift if prop == "y" else 0)
                assert abs(expected-after["boxes"][key][prop])<=0.5, (width,key,prop,before,after)
        assert before["grid"]==after["grid"]
        assert before["overflow"]==after["overflow"]
    finally: page.close()
