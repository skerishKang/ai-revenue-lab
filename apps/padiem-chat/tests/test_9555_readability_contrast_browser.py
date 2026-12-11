"""#9555 가독성 — 흐린 글자 대비 4.5와 아이콘 단추 이름 (실제 브라우저 픽셀 측정).

칠해진 대비 행렬 시험과 같은 방식: 계산된 글자색을 글자를 지운 화면의 픽셀
위에 놓고 최소 대비를 잰다. 대상은 조사에서 4.5 미만이던 글자들(답 시각,
입력창 안내, 역량 카드 상태·경과, 사이드바 구역 이름, 홈 눈썹, 지원 형식
단추)이며 테마 넷 × 폭 둘에서 모두 기준을 넘겨야 한다. 지원 형식 단추는
글자 크기 12px도 함께 본다. 아이콘만 있는 단추(답 도구 줄, 휴대폰 메뉴)는
title이 aria-label과 같은 문구여야 한다.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parents[1]
THEMES = ("light", "dark", "padiem-home", "padiem-glass")
VIEWPORTS = ((1440, 900), (390, 844))
TEXT_AA = 4.5

HIDE_TEXT = (
    "*,*::before,*::after{color:transparent!important;-webkit-text-fill-color:transparent!important;"
    "text-shadow:none!important;caret-color:transparent!important;transition:none!important}"
)

TEXT_BOX = r"""(selector) => Array.from(document.querySelectorAll(selector)).map((el) => {
  const style = getComputedStyle(el);
  let opacity = 1;
  for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
    opacity *= parseFloat(getComputedStyle(node).opacity || '1');
  }
  const rect = el.getBoundingClientRect();
  let box = [rect.left, rect.top, rect.right, rect.bottom];
  const range = document.createRange();
  range.selectNodeContents(el);
  const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0 && r.height > 0);
  if (rects.length) {
    box = [Math.min(...rects.map((r) => r.left)), Math.min(...rects.map((r) => r.top)),
           Math.max(...rects.map((r) => r.right)), Math.max(...rects.map((r) => r.bottom))];
  }
  const fullyVisible = box[0] >= 0 && box[1] >= 0 &&
    box[2] <= window.innerWidth && box[3] <= window.innerHeight;
  return {color: style.color, opacity, box, shown: fullyVisible && rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden'};
})"""


def _lum(c):
    def f(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2])


def _rgba(value):
    if value.startswith("color(srgb"):
        nums = [float(x) for x in re.findall(r"[\d.]+", value)]
        return (nums[0] * 255, nums[1] * 255, nums[2] * 255, nums[3] if len(nums) > 3 else 1.0)
    nums = [float(x) for x in re.findall(r"[\d.]+", value)]
    return (nums[0], nums[1], nums[2], nums[3] if len(nums) > 3 else 1.0)


def _contrast(ink, bg):
    a = ink[3]
    eff = tuple(ink[i] * a + bg[i] * (1 - a) for i in range(3))
    hi, lo = sorted((_lum(eff), _lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _painted_contrast(page, selectors):
    from PIL import Image

    found = {s: page.evaluate(TEXT_BOX, s) for s in selectors}
    style = page.add_style_tag(content=HIDE_TEXT)
    page.wait_for_timeout(150)
    image = Image.open(io.BytesIO(page.screenshot(animations="disabled"))).convert("RGB")
    style.evaluate("el => el.remove()")
    width, height = image.size
    result = {}
    for selector, items in found.items():
        ratios = []
        for item in items:
            left, top, right, bottom = item["box"]
            box = (max(0, int(left)), max(0, int(top)),
                   min(width, int(right + 0.999)), min(height, int(bottom + 0.999)))
            if not item["shown"] or box[2] <= box[0] or box[3] <= box[1]:
                continue
            ink = _rgba(item["color"])
            ink = ink[:3] + (ink[3] * item["opacity"],)
            ratios.append(min(_contrast(ink, px + (1.0,)) for px in set(image.crop(box).getdata())))
        result[selector] = ratios
    return result


THREAD_TARGETS = (
    "time.answer-action-time",
    "time.user-action-time",
    ".capability-turn-state",
    ".capability-elapsed",
    ".capability-terminal",
    "p.composer-note",
    "button.document-formats-toggle",
    ".sidebar-section-toggle-label",
    "p.history-empty",
    ".sidebar-legal a",
    ".composer-pc-status-label",
)
ICON_BUTTONS = (
    ".answer-copy",
    ".answer-action.answer-regenerate",
    ".answer-action.answer-listen",
    ".answer-action.answer-share",
    ".answer-action.answer-more",
)


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


SERVER_TAIL_LINES = 40


def _server_command(port):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "packages" / "padiem-ai-core")
    env["PADIEM_CHAT_RUNTIME_MODE"] = "mock"
    env["PADIEM_CHAT_LIVE_ENABLED"] = "false"
    env["PADIEM_MODELS_REGISTRY"] = str(
        APP_DIR / "tests" / "fixtures" / "models_private_fixture.json")
    server_python = sys.executable
    for candidate in (APP_DIR / ".venv" / "Scripts" / "python.exe",
                      APP_DIR / ".venv" / "bin" / "python"):
        if candidate.exists():
            server_python = str(candidate)
            break
    argv = [server_python, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(port)]
    return argv, env


def _server_failure(reason, output_path, exit_code=None):
    """Failure text with the server's own last lines, so the cause is visible."""
    try:
        with open(output_path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        lines = []
    tail = "\n".join(lines[-SERVER_TAIL_LINES:]) or "(no server output)"
    code = "" if exit_code is None else f" (exit code {exit_code})"
    return (f"{reason}{code}\n"
            f"--- last {SERVER_TAIL_LINES} lines of server output ---\n{tail}")


@contextlib.contextmanager
def _live_server(argv, env, port):
    """Run a server process, yield its base URL, and stop it on exit.

    Output goes to a temp file. On failure the message carries the last
    lines of that output and the exit code if the process died early.
    Nothing is printed on success, and the temp file is always removed.
    """
    fd, output_path = tempfile.mkstemp(prefix="live-server-", suffix=".log")
    output = os.fdopen(fd, "w", encoding="utf-8", errors="replace")
    proc = None
    try:
        proc = subprocess.Popen(argv, cwd=str(APP_DIR), env=env,
                                stdin=subprocess.DEVNULL, stdout=output,
                                stderr=subprocess.STDOUT)
        base = f"http://127.0.0.1:{port}"
        deadline = time.time() + 60
        while True:
            if proc.poll() is not None:
                raise RuntimeError(_server_failure(
                    "mock server exited before it was ready", output_path,
                    proc.returncode))
            try:
                with urllib.request.urlopen(base + "/health", timeout=3) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                pass
            if time.time() >= deadline:
                raise RuntimeError(_server_failure(
                    "mock server did not come up", output_path))
            time.sleep(0.5)
        yield base
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        output.close()
        try:
            os.remove(output_path)
        except OSError:
            pass


@pytest.fixture(scope="module")
def live_base(tmp_path_factory):
    # POSIX rejects a world-readable private registry. A checkout is normally
    # 0644, so give the mock server its own owner-only fixture copy instead of
    # changing the checked-in fixture's permissions for the whole test run.
    registry = tmp_path_factory.mktemp("readability") / "registry.json"
    shutil.copyfile(APP_DIR / "tests" / "fixtures" / "models_private_fixture.json",
                    registry)
    registry.chmod(0o600)
    port = _free_port()
    argv, env = _server_command(port)
    env["PADIEM_MODELS_REGISTRY"] = str(registry)
    with _live_server(argv, env, port) as base:
        yield base


def _open_thread(page, base, theme):
    page.goto(f"{base}/?theme={theme}", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("#messageInput", state="visible", timeout=15000)
    page.wait_for_timeout(400)
    page.locator("#messageInput").fill("대비 측정 질문입니다")
    page.locator("#sendButton").click()
    page.wait_for_function(
        "() => document.querySelector('#messageList .assistant-content')"
        "?.textContent?.includes('지금은 미리보기 환경입니다')", timeout=15000)
    page.wait_for_timeout(500)


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_small_text_clears_aa_and_icon_buttons_carry_titles(live_base):
    observations = []
    title_rows = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for theme in THEMES:
                for width, height in VIEWPORTS:
                    page = browser.new_page(viewport={"width": width, "height": height},
                                            reduced_motion="reduce")
                    page.goto(f"{live_base}/?theme={theme}", wait_until="domcontentloaded",
                              timeout=30000)
                    page.wait_for_selector("#messageInput", state="visible", timeout=15000)
                    page.wait_for_timeout(400)
                    hero = _painted_contrast(page, (".chat-hero-eyebrow",))
                    for selector, ratios in hero.items():
                        for ratio in ratios:
                            observations.append((theme, width, selector, round(ratio, 2)))
                    _open_thread(page, live_base, theme)
                    rows = _painted_contrast(
                        page, [s for s in THREAD_TARGETS
                               if s != "button.document-formats-toggle"])
                    page.locator("button.document-formats-toggle").scroll_into_view_if_needed()
                    page.wait_for_timeout(300)
                    rows.update(_painted_contrast(page, ("button.document-formats-toggle",)))
                    assert rows["time.answer-action-time"], (theme, width, "answer-time")
                    assert rows["button.document-formats-toggle"], (theme, width, "toggle")
                    for selector, ratios in rows.items():
                        for ratio in ratios:
                            observations.append((theme, width, selector, round(ratio, 2)))
                    # 지원 형식 단추는 12px여야 하고 390에서 페이지를 밀면 안 된다.
                    toggle_size = page.evaluate(
                        "() => getComputedStyle(document.querySelector("
                        "'button.document-formats-toggle')).fontSize")
                    assert float(toggle_size[:-2]) >= 12, (theme, width, toggle_size)
                    overflow = page.evaluate(
                        "document.documentElement.scrollWidth - window.innerWidth")
                    assert overflow <= 0, (theme, width, overflow)
                    # 아이콘 단추 이름: title이 aria-label과 같다.
                    for selector in ICON_BUTTONS:
                        pair = page.evaluate("""(sel) => {
                          const el = document.querySelector(sel);
                          return el ? {aria: el.getAttribute('aria-label'),
                                       title: el.getAttribute('title')} : null;
                        }""", selector)
                        title_rows.append((theme, width, selector, pair))
                    if width == 390:
                        page.locator("#mobileMenu").click()
                        page.wait_for_timeout(400)
                        for selector in ("#mobileMenu", "#mobileClose"):
                            pair = page.evaluate("""(sel) => {
                              const el = document.querySelector(sel);
                              return el ? {aria: el.getAttribute('aria-label'),
                                           title: el.getAttribute('title')} : null;
                            }""", selector)
                            title_rows.append((theme, width, selector, pair))
                    page.close()
        finally:
            browser.close()
    print(json.dumps(observations), flush=True)
    failing = [row for row in observations if row[3] < TEXT_AA]
    assert not failing, failing
    bad_titles = [row for row in title_rows
                  if row[3] is None or not row[3]["aria"] or row[3]["title"] != row[3]["aria"]]
    assert not bad_titles, bad_titles


def test_dead_server_failure_shows_error_line_and_exit_code():
    argv = [sys.executable, "-c",
            "import sys; print('boom: fixture config missing', file=sys.stderr); sys.exit(3)"]
    with pytest.raises(RuntimeError) as info:
        with _live_server(argv, dict(os.environ), _free_port()):
            pass
    message = str(info.value)
    assert "boom: fixture config missing" in message, message
    assert "exit code 3" in message, message
