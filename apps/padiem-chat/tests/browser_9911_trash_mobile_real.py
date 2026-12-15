"""Real mobile browser against local static app and simulated project APIs."""
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

STATIC = Path(__file__).resolve().parents[1] / 'static'
def screenshot_if_requested(page, name):
    # Never persist screenshots unless the caller explicitly supplies a private path.
    directory = os.environ.get('TRASH_TEST_PRIVATE_SCREENSHOT_DIR')
    if directory:
        directory = Path(directory)
        assert directory.is_absolute(), 'Screenshot directory must be absolute and private'
        directory = directory.resolve()
        repo = Path(__file__).resolve().parents[3]
        assert not directory.is_relative_to(repo), 'Screenshots must be outside the repository'
        directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(directory / name))


def assert_geometry(page, selector, *, scroll=False):
    element = page.locator(selector)
    expect(element).to_be_visible()
    if scroll:
        element.scroll_into_view_if_needed()
    result = element.evaluate('''el => {
        const r = el.getBoundingClientRect();
        const root = document.documentElement;
        const clips = [];
        for (let p = el.parentElement; p; p = p.parentElement) {
            const style = getComputedStyle(p), b = p.getBoundingClientRect();
            if (/(auto|scroll|hidden|clip)/.test(style.overflowX + ' ' + style.overflowY)) {
                clips.push({left: b.left, right: b.right, top: b.top, bottom: b.bottom,
                            x: style.overflowX, y: style.overflowY});
            }
        }
        return {rect: {left:r.left, right:r.right, top:r.top, bottom:r.bottom,
                       width:r.width, height:r.height}, clips,
                viewport: {width: innerWidth, height: innerHeight},
                documentWidth: root.scrollWidth, bodyWidth: document.body.scrollWidth};
    }''')
    r, v = result['rect'], result['viewport']
    assert v['width'] == 390, result
    assert result['documentWidth'] <= 390 and result['bodyWidth'] <= 390, result
    assert r['width'] > 0 and r['height'] > 0, result
    assert r['left'] >= -0.5 and r['right'] <= 390.5, result
    if selector == '#confirmDialog':
        assert r['top'] >= -0.5 and r['bottom'] <= v['height'] + 0.5, result
    if scroll:
        assert r['top'] >= -0.5 and r['bottom'] <= v['height'] + 0.5, result
        for clip in result['clips']:
            if clip['x'] in ('auto', 'scroll', 'hidden', 'clip'):
                assert r['left'] >= clip['left'] - 0.5 and r['right'] <= clip['right'] + 0.5, result
            if clip['y'] in ('auto', 'scroll', 'hidden', 'clip'):
                assert r['top'] >= clip['top'] - 0.5 and r['bottom'] <= clip['bottom'] + 0.5, result
        assert element.evaluate('''el => {
            const r = el.getBoundingClientRect();
            const hit = document.elementFromPoint((r.left+r.right)/2, (r.top+r.bottom)/2);
            return hit === el || el.contains(hit);
        }'''), result


def assert_dialog_geometry(page):
    assert_geometry(page, '#confirmDialog')
    for selector in ('#confirmDialogCancel', '#confirmDialogConfirm'):
        assert_geometry(page, selector, scroll=True)

class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)
    def log_message(self, *args):
        pass

def test_mobile_trash_lifecycle():
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f'http://127.0.0.1:{server.server_address[1]}'
    active = {'f1': {'id': 'f1', 'name': 'long-filename-' * 12 + '.txt', 'media_type': 'text/plain', 'content_chars': 12}}
    trash = {}
    mutations = []
    def route(r):
        req = r.request
        u = urlsplit(req.url)
        if not req.url.startswith(origin + '/'):
            return r.abort()
        path = u.path
        if not path.startswith('/api/'):
            return r.continue_()
        method = req.method
        if path == '/api/auth/status':
            body = {'ok': True, 'ready': True, 'authenticated': True, 'history_ready': True, 'project_files_ready': True, 'shared_login_enabled': True, 'shared_session_present': True, 'user': {'name': 'Fixture', 'email': 'fixture@example.invalid'}}
        elif path == '/api/projects' and 'trashed=1' in u.query:
            body = {'ok': True, 'projects': []}
        elif path == '/api/projects':
            body = {'ok': True, 'projects': [{'id': 'p1', 'name': 'Fixture project'}], 'has_more': False}
        elif path == '/api/projects/p1/files':
            body = {'ok': True, 'files': list(active.values())}
        elif path == '/api/projects/p1/files/trash':
            body = {'ok': True, 'files': list(trash.values())}
        elif path.startswith('/api/projects/p1/files/') and method in ('DELETE', 'POST'):
            suffix = path.removeprefix('/api/projects/p1/files/').split('/')
            fid = suffix[0]
            mutations.append((method, path))
            if len(suffix) == 1 and method == 'DELETE' and fid in active:
                trash[fid] = dict(active.pop(fid), deleted_at='2026-12-14T00:00:00Z')
            elif suffix[1:] == ['restore'] and method == 'POST' and fid in trash:
                active[fid] = trash.pop(fid)
            elif suffix[1:] == ['permanent'] and method == 'DELETE' and fid in trash:
                trash.pop(fid)
            else:
                return r.fulfill(status=404, json={'ok': False})
            body = {'ok': True}
        elif path == '/api/conversations':
            body = {'ok': True, 'conversations': [], 'has_more': False}
        else:
            body = {'ok': True}
        r.fulfill(status=200, content_type='application/json', body=json.dumps(body))
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                context = browser.new_context(viewport={'width': 390, 'height': 844})
                context.route('**/*', route)
                page = context.new_page()
                page.goto(origin + '/')
                # Open the mobile navigation through its real control, if closed.
                manage = page.locator('#projectsList .project-manage')
                manage.wait_for(state='attached')
                page.locator('#mobileMenu').click()
                manage.click()
                expect(page.locator('#projectFilesList .project-file-row')).to_have_count(1)
                page.locator('#projectFilesList .project-file-row button').click()
                expect(page.locator('#confirmDialogConfirm')).to_be_visible()
                assert_dialog_geometry(page)
                page.locator('#confirmDialogConfirm').click()
                expect(page.locator('#projectFilesList .project-file-row')).to_have_count(0)
                page.locator('#projectTrashToggle').click()
                rows = page.locator('#projectTrashList .project-file-row')
                expect(rows).to_have_count(1)
                assert_geometry(page, '#projectTrashList .project-file-row button:nth-of-type(1)', scroll=True)
                assert_geometry(page, '#projectTrashList .project-file-row button:nth-of-type(2)', scroll=True)
                screenshot_if_requested(page, '01-trash.png')
                rows.first.locator('button').nth(0).click()
                expect(rows).to_have_count(0)
                expect(page.locator('#projectFilesList .project-file-row')).to_have_count(1)
                page.locator('#projectFilesList .project-file-row button').click()
                page.locator('#confirmDialogConfirm').click()
                expect(rows).to_have_count(1)
                rows.first.locator('button').nth(1).click()
                expect(page.locator('#confirmDialogConfirm')).to_be_visible()
                assert_dialog_geometry(page)
                # A short 390px-wide viewport forces the long confirmation to scroll.
                page.set_viewport_size({'width': 390, 'height': 300})
                page.locator('#confirmDialog').evaluate('(el) => { el.scrollTop = 0; }')
                before_scroll = page.locator('#confirmDialog').evaluate('(el) => el.scrollTop')
                assert_dialog_geometry(page)
                after_scroll = page.locator('#confirmDialog').evaluate('(el) => el.scrollTop')
                assert after_scroll > before_scroll, (before_scroll, after_scroll)
                screenshot_if_requested(page, '02-permanent-confirm-scrolled.png')
                page.set_viewport_size({'width': 390, 'height': 844})
                assert_dialog_geometry(page)
                screenshot_if_requested(page, '02-permanent-confirm.png')
                page.locator('#confirmDialogCancel').click()
                expect(rows).to_have_count(1)
                assert not any(path.endswith('/permanent') for _, path in mutations)
                rows.first.locator('button').nth(1).click()
                page.locator('#confirmDialogConfirm').click()
                expect(rows).to_have_count(0)
                expect(page.locator('#projectTrashEmpty')).to_be_visible()
                screenshot_if_requested(page, '03-empty.png')
                assert not active and not trash
                assert mutations == [('DELETE', '/api/projects/p1/files/f1'), ('POST', '/api/projects/p1/files/f1/restore'), ('DELETE', '/api/projects/p1/files/f1'), ('DELETE', '/api/projects/p1/files/f1/permanent')]
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
