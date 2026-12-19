"""입력창 placeholder 대비 — 테마 4종 × 폭 2종 실제 픽셀 최소값 4.5 이상.

안내문은 입력 글자보다 옅게 보여야 하므로, placeholder 잉크의 대비가
입력 글자 잉크의 대비보다 작으면서도 기준 4.5는 넘어야 한다. 측정 방식은
기존 대비 행렬 시험과 같은 방식(글자를 지운 화면 픽셀 위에 계산색을 얹은
최소값)이며, 상자는 placeholder 첫 줄이 실제로 그려지는 영역만 쓴다.
"""
from __future__ import annotations

import io
import os
import re
import socket
import subprocess
import sys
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

sys.path.insert(0, str(APP_DIR))
from _registry_switch_default import copy_fixture_registry  # noqa: E402
THEMES = ("light", "dark", "padiem-home", "padiem-glass")
VIEWPORTS = ((1440, 900), (390, 844))
TEXT_AA = 4.5

HIDE_TEXT = (
    "*,*::before,*::after{color:transparent!important;-webkit-text-fill-color:transparent!important;"
    "text-shadow:none!important;caret-color:transparent!important;transition:none!important}"
    "textarea::placeholder{color:transparent!important;opacity:0!important}"
)

MEASURE = r"""() => {
  const el = document.getElementById('messageInput');
  const cs = getComputedStyle(el);
  const ph = getComputedStyle(el, '::placeholder');
  const r = el.getBoundingClientRect();
  const padL = parseFloat(cs.paddingLeft) || 0;
  const padT = parseFloat(cs.paddingTop) || 0;
  const lineH = parseFloat(cs.lineHeight) || 20;
  return {
    placeholderColor: ph.color,
    placeholderOpacity: ph.opacity,
    inputColor: cs.color,
    box: [r.left + padL + 1, r.top + padT + 1, r.left + padL + 220, r.top + padT + lineH],
    fullyVisible: r.left >= 0 && r.top >= 0 && r.right <= window.innerWidth && r.bottom <= window.innerHeight,
  };
}"""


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


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def live_base(tmp_path_factory):
    port = _free_port()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "packages" / "padiem-ai-core")
    env["PADIEM_CHAT_RUNTIME_MODE"] = "mock"
    env["PADIEM_CHAT_LIVE_ENABLED"] = "false"
    # POSIX rejects a world-readable private registry, so the mock server
    # reads the staged owner-only copy the shared helper returns.
    registry = copy_fixture_registry(
        tmp_path_factory.mktemp("placeholder") / "registry.json")
    env["PADIEM_MODELS_REGISTRY"] = str(registry)
    server_python = sys.executable
    for candidate in (APP_DIR / ".venv" / "Scripts" / "python.exe",
                      APP_DIR / ".venv" / "bin" / "python"):
        if candidate.exists():
            server_python = str(candidate)
            break
    proc = subprocess.Popen(
        [server_python, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(APP_DIR), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(base + "/health", timeout=3) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("mock server did not come up")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_placeholder_clears_aa_and_stays_lighter_than_input(live_base):
    from PIL import Image

    observations = []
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
                    page.wait_for_timeout(500)
                    info = page.evaluate(MEASURE)
                    assert info["fullyVisible"], (theme, width, info)
                    style = page.add_style_tag(content=HIDE_TEXT)
                    page.wait_for_timeout(200)
                    image = Image.open(io.BytesIO(
                        page.screenshot(animations="disabled"))).convert("RGB")
                    style.evaluate("el => el.remove()")
                    img_w, img_h = image.size
                    left, top, right, bottom = info["box"]
                    box = (max(0, int(left)), max(0, int(top)),
                           min(img_w, int(right + 0.999)), min(img_h, int(bottom + 0.999)))
                    pixels = list(set(image.crop(box).getdata()))
                    assert pixels, (theme, width)
                    ph = _rgba(info["placeholderColor"])
                    ph = ph[:3] + (ph[3] * float(info["placeholderOpacity"] or 1),)
                    ph_min = min(_contrast(ph, px + (1.0,)) for px in pixels)
                    ink = _rgba(info["inputColor"])
                    ink_min = min(_contrast(ink, px + (1.0,)) for px in pixels)
                    observations.append((theme, width, round(ph_min, 2), round(ink_min, 2)))
                    page.close()
        finally:
            browser.close()
    print(observations, flush=True)
    failing = [row for row in observations if row[2] < TEXT_AA]
    assert not failing, failing
    not_lighter = [row for row in observations if row[2] >= row[3]]
    assert not not_lighter, not_lighter
