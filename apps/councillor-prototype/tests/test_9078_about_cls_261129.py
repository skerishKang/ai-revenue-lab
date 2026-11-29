# -*- coding: utf-8 -*-
"""#9078: reserve photo dimensions and render the existing introduction video before paint."""
from __future__ import annotations

import http.server
from pathlib import Path
import subprocess
import sys
import threading

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
CLS_OBSERVER = """(() => {
  window.__cls = 0;
  window.__shiftSources = [];
  new PerformanceObserver(list => {
    for(const e of list.getEntries()) {
      if(e.hadRecentInput) continue;
      window.__cls += e.value;
      window.__shiftSources.push({
        value:e.value,
        sources:(e.sources||[]).map(s=>({
          name:s.node?.className || s.node?.nodeName || "",
          prevY:s.previousRect.y,
          newY:s.currentRect.y
        }))
      });
    }
  }).observe({type:"layout-shift",buffered:true});
})()"""


@pytest.fixture(scope="module")
def dist(tmp_path_factory):
    output = tmp_path_factory.mktemp("imr-9078-dist")
    run = subprocess.run([sys.executable, "scripts/build-dist", "--out", str(output)],
                         cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    return output


def test_photo_intrinsic_size_and_video_prerender(dist):
    html = (dist / "about.html").read_text(encoding="utf-8")
    import re
    photo = re.search(r'<img\s+class="intro-photo"[^>]*>', html, re.S)
    assert photo is not None
    assert 'width="500"' in photo.group(0)
    assert 'height="641"' in photo.group(0)
    assert '<div class="intro-video" id="introVideo">' in html
    assert '<video controls preload="metadata"' in html
    assert '<source src="' in html and 'type="video/mp4"' in html
    assert '<p class="intro-video-title">소개 영상 · 2025년 촬영</p>' in html


@pytest.fixture(scope="module")
def site(dist):
    if sync_playwright is None or not CHROME.is_file():
        pytest.skip("Headless Playwright/Chrome unavailable")
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,directory=str(dist),**kwargs)
        def log_message(self,*args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True,executable_path=str(CHROME))
            try:
                yield browser, f"http://127.0.0.1:{server.server_address[1]}/about.html"
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("width,height",[(820,1180),(390,844),(1440,900)])
def test_about_initial_layout_does_not_shift_from_late_video(site,width,height):
    browser,url = site
    values=[]
    for _ in range(2):
        page = browser.new_page(viewport={"width":width,"height":height},
                                reduced_motion="reduce",device_scale_factor=1)
        try:
            page.add_init_script(CLS_OBSERVER)
            page.goto(url,wait_until="load")
            page.wait_for_timeout(1100)
            m=page.evaluate("""() => ({
              cls:window.__cls,
              sources:window.__shiftSources,
              photoRect:(()=>{const r=document.querySelector('.intro-photo').getBoundingClientRect();
                  return {width:r.width,height:r.height}})(),
              hasVideo:!!document.querySelector('#introVideo video'),
              hidden:document.getElementById('introVideo').hidden
            })""")
            values.append(m)
            assert m["cls"] < 0.1, (width,m)
            assert m["hasVideo"] and not m["hidden"],(width,m)
        finally:
            page.close()
    assert len(values) == 2
