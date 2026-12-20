// #6471 후속 계약: 서버 기록 병합 이벤트가 읽기 위치 키를 담고 오면 서재 카드를 다시 그린다.
import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';

const html = readFileSync(new URL('../public/index.html', import.meta.url), 'utf8');

function remoteListenerBody() {
  const start = html.indexOf("window.addEventListener('bookai-storage-remote'");
  assert.ok(start >= 0, 'bookai-storage-remote listener is missing');
  const end = html.indexOf('</script>', start);
  assert.ok(end > start, 'bookai-storage-remote listener end is missing');
  return html.slice(start, end);
}

test('#6471 후속: 원격 읽기 위치 병합은 서재 카드 다시 그리기를 호출한다', () => {
  const body = remoteListenerBody();
  assert.match(body, /storymemory\.readingProgress\.v1/, 'readingProgress key is not watched');
  assert.match(body, /storymemory\.readerProgress\./, 'readerProgress key is not watched');
  assert.match(body, /storymemory\.readerResume\./, 'readerResume key is not watched');
  assert.match(body, /storyMemorySyncLibraryContinueCard\(\)/, 'library card refresh is not called');
});
