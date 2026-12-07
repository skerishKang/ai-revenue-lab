# #9556 PR1 — 사이드바 약관 줄 바탕 · 최근 대화 칸 폭 · 기본 접힘

## 바꾼 것

1. **약관 줄 배경**: `sidebar.css`의 공통 하단 규칙이 하던
   `background-color: var(--sidebar-solid)` + `background-image: inherit`를
   데스크톱에서 빼고, 서랍(921px 이하)의 sticky 규칙으로 옮겼다. 데스크톱에서는
   하단 칸이 흐름 안에 있어 다시 칠할 필요가 없고, 다시 칠하면 계정 단추 아래
   "개인정보처리방침 · 이용약관" 줄만 사이드바 바탕과 다른 덩어리로 보였다.
   글자 색·크기·24px 누름 영역 규칙은 그대로다.
2. **최근 대화 칸 폭**: `#historyList`가 목록의 유일 스크롤 통로(#3234)라서
   클래식 스크롤 막대 두께만큼 행이 위아래 칸보다 좁아졌다. 새 시트
   `sidebar-history-scroll-edge.css`가 구역(#historySection)을 실측 두께
   (`--history-scrollbar-w`)만큼 오른쪽으로 넓혀 막대가 사이드바 오른쪽 여백
   위에 겹쳐 보이게 하고, 제목·안내 글은 원래 폭을 유지한다. 구역의
   border-top(구분선)은 제목 행 `::before`로 옮겨 같은 위치·원래 폭에 그린다.
   두께 실측은 새 모듈 `sidebar-history-scrollbar.js`가
   `offsetWidth - clientWidth`로 하고 오버레이 막대·막대 없음은 0px라서 아무것도
   옮기지 않는다. 서버 API·저장은 없다(표시 전용).
3. **최근 대화 기본 접힘(#9304)**: 코드와 실측 모두 기억 동작이었다 —
   `sidebar-memory.js`의 `padiem.chat.sidebar.historyExpanded` 한 칸(기억 "1"이면
   펼침, 기억이 없으면 접힘). 기억이 없는 처음 방문에서 접힘으로 시작하는 것을
   브라우저 시험으로 고정했다(`test_history_starts_folded_without_memory…`).
   기본값이 바뀐 것이 아니므로 코드를 바꾸지 않았다.

## 확인 기준 실측 (머리 없는 Chromium, 오버레이 스크롤 막대)

- 5테마 × 1440·768·390 × 접힘·펼침 전후 화면: `sidebar-column-before/`,
  `sidebar-column-after/` (사이드바 열 잘라내기). 전체 화면 원본은 커밋하지
  않았다(용량).
- `pixel-diff.json`: 전후 픽셀 차이. 1440에서는 차이가 전부 사이드바 하단
  (계정·약관) 칸 안에 있다(외부 0). 390·768과 일부 접힘 쌍의 남은 차이는
  같은 코드 두 번 캡처로 잰 시작 비동기 잡음(입력창 위 네이티브 select 래스터와
  1px 그라데이션 선, 쌍당 0~92px)과 같은 자리·크기다.
- `measurements-before.json` / `measurements-after.json`: 최근 대화 행과
  위·아래 칸의 x·폭(모든 테마·폭에서 같음), 약관 줄 배경(데스크톱 투명),
  `historyExpanded` 기본값.
- 클래식 스크롤 막대는 머리 없는 브라우저에서 재현되지 않으므로,
  `test_measured_scrollbar_thickness_moves_the_rows_not_their_width`가 목록에
  투명 오른쪽 테두리 9px(스크롤 막대와 같은 방식으로 content 폭을 줄인다)를
  넣고 실측 변수가 구역을 9px 넓혀 행 x·폭이 그대로인지 확인한다.

## 시험

- 새 `tests/test_9556_sidebar_history_scroll_and_legal.py` 4건
- `test_7961_sidebar_glass_cell_and_legal.py` 하단 바탕 계약을 #9556 대로 갱신
- 영향 사이드바 시험 57건 · 구조 래칫 13건 · 첫 화면 대비·예산·모바일 바닥·
  #9346 작곡가 시험 33건 통과

강제 push·rebase·배포·머지는 하지 않았다.
