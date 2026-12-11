"""사용자 화면 점검 폴리시(12-11) 브라우저 동작.

실제 앱을 목 서버로 띄운다. 확인하는 것:
- 멈춘 답: 제목 문장이 한 번만 나오고 본문은 짧은 안내 한 줄이며
  다시 시도 단추의 최소 높이가 44px다.
- 첫 화면 카드: 첫 턴 인라인 랜딩은 유지되고, 대화가 있는 다음 턴부터
  첫 화면(emptyState)이 숨겨진다.
- 입력창 칩 패널의 내 API 키 링크: 열쇠 아이콘이 붙고 높이가 44px다.
- 390의 유틸 모드 탭·양식 열기 칩 최소 높이가 44px이고, Claw 카드
  토글이 44px 이상이다.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")

CHAT_DIR = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def chat_server(tmp_path_factory):
    port = _free_port()
    work = tmp_path_factory.mktemp("polish1211")
    registry = work / "registry.json"
    shutil.copy(CHAT_DIR / "tests" / "fixtures" / "models_private_fixture.json", registry)
    registry.chmod(0o600)
    env = {**os.environ, "PADIEM_CHAT_RUNTIME_MODE": "mock", "PADIEM_CHAT_LIVE_ENABLED": "false",
           "PADIEM_MODELS_REGISTRY": str(work / "registry.json")}
    proc = subprocess.Popen(
        ["uv", "run", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(CHAT_DIR), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 120
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as res:
                    if res.status == 200:
                        break
            except Exception:
                time.sleep(1)
        else:
            raise AssertionError("mock chat server did not become healthy")
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


def _send(page, text: str) -> None:
    page.fill("#messageInput", text)
    page.click("#sendButton")
    page.wait_for_selector(".assistant-message", timeout=25000)


def test_stalled_copy_retry_height_and_first_screen_cards(chat_server):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_context(viewport={"width": 390, "height": 844}).new_page()
            page.goto(chat_server + "/", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#emptyState", timeout=20000)
            _send(page, "안녕하세요 테스트 1")
            page.wait_for_timeout(1200)
            # 첫 턴 인라인 랜딩은 유지된다(소유 결정).
            assert page.evaluate("document.getElementById('emptyState').hidden") is False
            _send(page, "안녕하세요 테스트 2")
            page.wait_for_function(
                "() => document.querySelectorAll('.assistant-message').length >= 2", timeout=25000)
            page.wait_for_timeout(800)
            # 대화가 있으면 첫 화면 카드는 숨겨진다.
            assert page.evaluate("document.getElementById('emptyState').hidden") is True

            # 멈춘 답 상자: 제목 한 번 + 짧은 안내, 다시 시도 44px.
            page.evaluate("""() => {
              const art = document.createElement('article');
              art.className = 'assistant-message';
              art.innerHTML = '<div class="assistant-content"><div class="error-box"><strong>제목 자리</strong>' +
                '<p>모델 응답이 멈췄습니다. 다시 시도해 주세요.</p>' +
                '<button type="button" class="retry-button">다시 시도</button></div></div>';
              document.getElementById('messageList').appendChild(art);
              art.dispatchEvent(new CustomEvent('padiem:message-lifecycle',
                {bubbles: true, detail: {state: 'timed_out'}}));
            }""")
            page.wait_for_timeout(400)
            stalled = page.evaluate("""() => {
              const boxes = document.querySelectorAll('.error-box');
              const last = boxes[boxes.length - 1];
              return {
                heading: last.querySelector('strong')?.textContent,
                body: last.querySelector('p')?.textContent,
                retryMinHeight: getComputedStyle(last.querySelector('.retry-button')).minHeight,
              };
            }""")
            assert stalled["heading"] == "모델 응답이 멈췄습니다."
            assert stalled["body"] == "다시 시도하면 이어서 받습니다."
            assert stalled["heading"] not in stalled["body"]
            assert int(stalled["retryMinHeight"].removesuffix("px")) >= 44

            # 내 API 키 링크: 열쇠 아이콘 + 44px.
            page.evaluate("""() => {
              const hit = [...document.querySelectorAll('button')].find(
                b => /Padiem (Free|Plus|Max)/.test(b.textContent || ''));
              hit?.click();
            }""")
            page.wait_for_selector("#modeByokSettingsLink", timeout=10000)
            page.wait_for_timeout(600)
            byok = page.evaluate("""() => {
              const e = document.getElementById('modeByokSettingsLink');
              return {height: Math.round(e.getBoundingClientRect().height),
                      svg: !!e.querySelector('svg'), text: e.textContent.trim()};
            }""")
            assert byok["height"] >= 44
            assert byok["svg"] is True
            assert "키" in byok["text"]
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)

            # 유틸 모드 탭·양식 열기 칩과 Claw 카드 토글 최소 높이.
            heights = page.evaluate("""() => {
              const bar = document.createElement('div');
              const tab = document.createElement('button');
              tab.className = 'util-mode-tab'; tab.textContent = '양식';
              const open = document.createElement('button');
              open.className = 'util-chat-open-form'; open.textContent = '양식 열기';
              bar.append(tab, open);
              document.body.appendChild(bar);
              const out = {
                tab: getComputedStyle(tab).minHeight,
                openForm: getComputedStyle(open).minHeight,
              };
              bar.remove();
              return out;
            }""")
            assert int(heights["tab"].removesuffix("px")) >= 44
            assert int(heights["openForm"].removesuffix("px")) >= 44

            page.evaluate("document.getElementById('clawNavButton')?.click()")
            page.wait_for_selector(".claw-connection-toggle", timeout=15000)
            page.wait_for_timeout(1200)
            toggle_heights = page.evaluate(
                "[...document.querySelectorAll('.claw-connection-toggle')]"
                ".map(e => Math.round(e.getBoundingClientRect().height))")
            assert toggle_heights and all(h >= 44 for h in toggle_heights), toggle_heights
        finally:
            browser.close()
