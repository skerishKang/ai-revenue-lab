"""#9615 보정: the turn-status footer is machine-readable only.

The [turn-status: …] line the model writes at the end of an answer never
reaches the rendered surface — not while streaming, not on reopen of a
stored conversation. The browser proves the shipped modules behave this
way; the parser and the server-side store-write contract are pinned in
test_9615_harness_tool_rules.py.
"""
from __future__ import annotations

import http.server
import threading
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"


class _StaticHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC.parent), **kwargs)

    def log_message(self, *args):
        pass


HARNESS = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"></head>
<body>
<div id="messageList"></div>
<template id="assistantMessageTemplate">
  <article class="assistant-message">
    <div class="assistant-body">
      <span data-assistant-product>Padiem Chat</span>
      <span data-runtime-label></span>
      <div class="assistant-content"></div>
    </div>
  </article>
</template>
<script src="/static/message-lifecycle.js"></script>
</body></html>
"""


@pytest.fixture(scope="module")
def page_url(tmp_path_factory):
    harness_path = STATIC / "_9615_turn_status_hiding_harness.html"
    harness_path.write_text(HARNESS, encoding="utf-8", newline="\n")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/static/_9615_turn_status_hiding_harness.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        harness_path.unlink(missing_ok=True)


@pytest.fixture(scope="module")
def browser_page(page_url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(page_url)
        yield page
        browser.close()


def _add_article(page) -> None:
    page.evaluate("""() => {
      const template = document.getElementById('assistantMessageTemplate');
      const article = template.content.cloneNode(true).querySelector('.assistant-message');
      document.getElementById('messageList').appendChild(article);
    }""")


def test_streamed_answer_never_shows_the_turn_status_line(browser_page) -> None:
    """(a) streaming: the footer never lands in the visible answer."""

    page = browser_page
    _add_article(page)
    result = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      if (!lifecycle || !lifecycle.showStreamText || !lifecycle.appendStreamDelta) {
        return { skipped: true };
      }
      const content = document.querySelector('.assistant-message .assistant-content');
      content.replaceChildren();
      const paragraph = document.createElement('p');
      const textNode = document.createTextNode('');
      paragraph.appendChild(textNode);
      content.appendChild(paragraph);
      // The model streams the answer body and then the footer line.
      const chunks = ['한 것: 수정\\n', '확인 결과: 다시 읽음\\n', '남은 일: 없음\\n', '[turn-status: complete]'];
      let full = '';
      for (const chunk of chunks) {
        full += chunk;
        lifecycle.appendStreamDelta(textNode, chunk);
        lifecycle.showStreamText(textNode, full);
      }
      const visibleText = document.querySelector('.assistant-message .assistant-content').textContent;
      return { skipped: false, visibleText, shownLen: textNode.data.length };
    }""")
    assert result["skipped"] is False, result
    # The footer never appears in the visible surface, even mid-stream.
    assert "[turn-status:" not in result["visibleText"], result
    assert "[턴상태:" not in result["visibleText"], result
    assert "남은 일: 없음" in result["visibleText"], result
    # The view is authoritative for display: it carries no footer at all.
    assert result["visibleText"] == "한 것: 수정\n확인 결과: 다시 읽음\n남은 일: 없음", result


def test_stored_answer_reopen_never_shows_the_turn_status_line(browser_page) -> None:
    """(a) reopen: a stored answer never shows the footer line."""

    page = browser_page
    _add_article(page)
    result = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      if (!lifecycle || !lifecycle.stripTurnStatusFooter) return { skipped: true };
      const stored = '한 것: 수정\\n확인 결과: 다시 읽음\\n남은 일: 없음\\n[turn-status: in-progress] next: 출력 확인';
      const stripped = lifecycle.stripTurnStatusFooter(stored);
      const content = document.querySelector('.assistant-message .assistant-content');
      content.replaceChildren();
      const paragraph = document.createElement('p');
      paragraph.textContent = stripped;
      content.appendChild(paragraph);
      const visibleText = document.querySelector('.assistant-message .assistant-content').textContent;
      return { skipped: false, stripped, visibleText };
    }""")
    assert result["skipped"] is False, result
    assert "[turn-status:" not in result["stripped"], result
    assert "[turn-status:" not in result["visibleText"], result
    assert "남은 일: 없음" in result["visibleText"], result


def test_done_state_chip_shows_state_without_footer_text(browser_page) -> None:
    """#9615 2차: done 필드로 상태 칩을 그리고, 본문에는 푸터를 남기지 않는다."""
    page = browser_page
    _add_article(page)
    result = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      if (!lifecycle || !lifecycle.renderTurnStateChip) return { skipped: true };
      const article = document.querySelector('.assistant-message');
      const content = article.querySelector('.assistant-content');
      content.replaceChildren();
      const paragraph = document.createElement('p');
      paragraph.textContent = '한 것: 수정';
      content.appendChild(paragraph);
      const card = document.createElement('section');
      card.className = 'capability-kit';
      card.dataset.orchestrationUi = 'kit';
      const header = document.createElement('div');
      header.className = 'capability-kit-header';
      card.appendChild(header);
      article.querySelector('.assistant-body').prepend(card);
      const ok = lifecycle.renderTurnStateChip(article, {
        turn_status: 'in_progress', turn_status_detail: 'next: 출력 확인',
      });
      const chip = article.querySelector('[data-turn-status-chip]');
      return {
        skipped: false, ok,
        state: chip ? chip.dataset.turnStatus : null,
        text: chip ? chip.textContent : null,
        bodyHasFooter: article.textContent.includes('[turn-status:'),
      };
    }""")
    assert result["skipped"] is False, result
    assert result["ok"] is True, result
    assert result["state"] == "in_progress", result
    assert "진행 중" in result["text"], result
    assert "출력 확인" in result["text"], result
    assert result["bodyHasFooter"] is False, result


def test_unknown_state_chip_says_no_final_report(browser_page) -> None:
    """#9615 2차: 보고가 없으면 '결과 보고 없음' 칩으로 정직하게 보인다."""
    page = browser_page
    _add_article(page)
    result = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      if (!lifecycle || !lifecycle.renderTurnStateChip) return { skipped: true };
      const article = document.querySelector('.assistant-message');
      const card = document.createElement('section');
      card.className = 'capability-kit';
      card.dataset.orchestrationUi = 'kit';
      const header = document.createElement('div');
      header.className = 'capability-kit-header';
      card.appendChild(header);
      article.querySelector('.assistant-body').prepend(card);
      const ok = lifecycle.renderTurnStateChip(article, {});
      const chip = article.querySelector('[data-turn-status-chip]');
      return { skipped: false, ok, state: chip ? chip.dataset.turnStatus : null,
               text: chip ? chip.textContent : null };
    }""")
    assert result["skipped"] is False, result
    assert result["ok"] is True, result
    assert result["state"] == "unknown", result
    assert "결과 보고 없음" in result["text"], result


def test_done_answer_without_report_defaults_to_complete_but_empty_report_stays_unknown(browser_page) -> None:
    page = browser_page
    result = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      const make = () => {
        const article = document.createElement('article');
        article.className = 'assistant-message';
        article.innerHTML = '<div class="assistant-body"><section data-orchestration-ui="kit" class="capability-kit"><div class="capability-kit-header"></div></section></div>';
        document.body.appendChild(article);
        return article;
      };
      const normal = make();
      lifecycle.renderTurnStateChip(normal, {done: true, answer: '정상 응답'});
      const missing = make();
      lifecycle.renderTurnStateChip(missing, {done: true});
      const delegated = make();
      lifecycle.renderTurnStateChip(delegated, {done: true, answer: '맡겼습니다.', pending_run_id: 'run-1'});
      const result = make();
      lifecycle.renderTurnStateChip(result, {done: true, answer: '작업 결과', pending_run_id: 'run-1', turn_status: 'complete'});
      const failed = make();
      lifecycle.renderTurnStateChip(failed, {done: true, answer: '작업 실패', turn_status: 'failed'});
      return {
        normal: normal.querySelector('[data-turn-status-chip]')?.dataset.turnStatus,
        missing: missing.querySelector('[data-turn-status-chip]')?.dataset.turnStatus,
        delegated: delegated.querySelector('[data-turn-status-chip]')?.dataset.turnStatus,
        result: result.querySelector('[data-turn-status-chip]')?.dataset.turnStatus,
        failed: failed.querySelector('[data-turn-status-chip]')?.dataset.turnStatus,
      };
    }""")
    assert result["normal"] == "complete", result
    assert result["missing"] == "unknown", result
    assert result["delegated"] == "unknown", result
    assert result["result"] == "complete", result
    assert result["failed"] == "failed", result
    page.reload()
    refreshed = page.evaluate("""() => {
      const lifecycle = window.PadiemChatLifecycle;
      const article = document.createElement('article');
      article.className = 'assistant-message';
      article.innerHTML = '<div class="assistant-body"><section data-orchestration-ui="kit" class="capability-kit"><div class="capability-kit-header"></div></section></div>';
      document.body.appendChild(article);
      lifecycle.renderTurnStateChip(article, {done: true, answer: '정상 응답'});
      const normal = article.querySelector('[data-turn-status-chip]').dataset.turnStatus;
      article.remove();
      const empty = document.createElement('article');
      empty.className = 'assistant-message';
      empty.innerHTML = '<div class="assistant-body"><section data-orchestration-ui="kit" class="capability-kit"><div class="capability-kit-header"></div></section></div>';
      document.body.appendChild(empty);
      lifecycle.renderTurnStateChip(empty, {done: true});
      const delegated = document.createElement('article');
      delegated.className = 'assistant-message';
      delegated.innerHTML = '<div class="assistant-body"><section data-orchestration-ui="kit" class="capability-kit"><div class="capability-kit-header"></div></section></div>';
      document.body.appendChild(delegated);
      lifecycle.renderTurnStateChip(delegated, {done: true, answer: '맡겼습니다.', pending_run_id: 'run-1'});
      const result = document.createElement('article');
      result.className = 'assistant-message';
      result.innerHTML = '<div class="assistant-body"><section data-orchestration-ui="kit" class="capability-kit"><div class="capability-kit-header"></div></section></div>';
      document.body.appendChild(result);
      lifecycle.renderTurnStateChip(result, {done: true, answer: '작업 결과', turn_status: 'complete'});
      const failed = document.createElement('article');
      failed.className = 'assistant-message';
      failed.innerHTML = '<div class="assistant-body"><section data-orchestration-ui="kit" class="capability-kit"><div class="capability-kit-header"></div></section></div>';
      document.body.appendChild(failed);
      lifecycle.renderTurnStateChip(failed, {done: true, answer: '작업 실패', turn_status: 'failed'});
      return {normal, missing: empty.querySelector('[data-turn-status-chip]').dataset.turnStatus,
        delegated: delegated.querySelector('[data-turn-status-chip]').dataset.turnStatus,
        result: result.querySelector('[data-turn-status-chip]').dataset.turnStatus,
        failed: failed.querySelector('[data-turn-status-chip]').dataset.turnStatus};
    }""")
    assert refreshed == result, refreshed


def test_only_plain_finished_answers_release_the_work_card(browser_page) -> None:
    page = browser_page
    page.add_script_tag(url="/static/stage-timeline.js")
    _add_article(page)
    result = page.evaluate("""() => {
      const api = window.PadiemChatLifecycle;
      const template = document.querySelector('.assistant-message');
      function finish(extra = {}, stage = '', state = 'completed') {
        const article = template.cloneNode(true);
        template.after(article);
        article.querySelector('.assistant-content').textContent = '본문';
        api.set(article, 'streaming');
        api.renderTaskStatus(article);
        api.recordTaskEvent(article, 'request_sent');
        api.recordTaskEvent(article, 'request_accepted');
        if (stage === 'progress') {
          api.recordProgressFrame(article, {type: 'progress', kind: 'tool_completed',
            label: 'PC 작업을 마쳤어요', sequence: 1});
        } else if (stage) api.recordTaskEvent(article, stage);
        const card = () => !!article.querySelector('.capability-kit')?.getClientRects().length;
        const live = card();
        api.renderTurnStateChip(article, {done: true, ...extra});
        api.set(article, state);
        if (article.querySelector('.assistant-content').textContent !== '본문') throw Error('body');
        return {live, card: card(), chip: article.querySelector('[data-turn-status-chip]')?.textContent};
      }
      const plain = finish();
      const tool = finish({}, 'tool_started');
      const session = finish({decision_status: 'pc_session', pc_session: {status: 'completed'},
                              turn_status: 'complete'});
      const confirmation = finish({decision_status: 'pc_session_confirm',
        pc_session: {status: 'waiting_approval', confirmation_required: true}});
      const calendarStream = finish({native_calendar: true});
      const calendarJson = finish({done: undefined, answer: '본문',
        native_calendar: {ok: true, operation: 'read', items: []}});
      const connector = finish({tool: {id: 'connector'}});
      const ordinaryTool = finish({done: true, answer: '검색 결과를 정리했습니다.', tool: {id: 'web_search'}});
      const work = {session, confirmation, calendarStream, calendarJson, connector};
      const missing = Object.keys(work).filter(key => !work[key].card ||
        work[key].chip !== (key === 'session' ? '완료' : '결과 보고 없음'));
      if (missing.length) throw Error('Missing card or chip: ' + missing.join(', '));
      return {
        live: plain.live,
        normal: [plain.card, finish({turn_status: 'complete'}, 'answer_started').card,
                 finish({done: undefined, answer: '본문'}, 'tool_check').card],
        retained: [tool, finish({}, 'pc_work'), finish({}, 'progress'), finish({pc_pending: true}),
                   finish({tool: {id: 'web_search'}}), finish({}, 'retry_completed'),
                   finish({}, '', 'failed'), finish({}, '', 'timed_out'), finish({turn_status: 'failed'}),
                   finish({answer_incomplete: true}), finish({turn_status: 'incomplete'}),
                   finish({turn_status: 'in_progress'}), finish({turn_status: 'needs_confirmation'})]
                  .map(turn => turn.card),
        toolUnknown: tool.chip === '결과 보고 없음',
        ordinaryToolComplete: ordinaryTool.chip === '완료',
        ordinaryToolCard: ordinaryTool.card,
      };
    }""")
    # 기대값: 진행 중에는 보이고 보통 답만 완료 뒤 상자 전체가 사라진다.
    assert result["live"] is True
    assert result["retained"] == [True] * 13
    assert result["toolUnknown"] is True
    assert result["ordinaryToolComplete"] is True
    assert result["ordinaryToolCard"] is True
    assert result["normal"] == [False, False, False]
