# #7811 C4 사이드바 통합 계획

## 첫 묶음의 작업 범위

| 항목 | 기준 |
| --- | --- |
| 저장소 · 기준 리비전 | `ai-revenue-lab` · `a28e479f3d26c4aa57efbec8cfe4fef957e53eeb` |
| 작업 브랜치 | `refactor/7811-c4-sidebar-261205` |
| 작업 유형 | CSS 구조 정리. 새 화면 설계 없음 |
| 첫 묶음 허용 경로 | `apps/padiem-chat/static/{index.html,sidebar-utility.css,sidebar-util-expanded-scroll.css,sidebar.css,padiem-tokens.css}`, React의 `src/styles/operational.css`, 관련 로더·회귀 가드의 시트 참조, 이 계획과 검증 증거 |
| 제외 | `styles.css`, 관리자·단독 페이지 시트, 서버·JS 동작·운영 배포, 두 번째 구현 |
| 수락 조건 | 한 시트에서 최대 60개 선언 처리. 다섯 테마 두 폭의 해당 화면에서 원시·보정 픽셀 차이 각각 0, 대조쌍 0, 변경 규칙 변조 검출, 구조 래칫과 관련 시험·CI 통과 후 Ready |
| 실행 상태 | 여덟 번째 묶음 #9567이 `731093ba`에 병합됐다. 아홉 번째 묶음은 남은 unified 행·아이콘·메뉴 앵커·토글·초점 규칙을 sidebar와 섹션 시트로 흡수하고 unified 시트를 삭제한다. |

## 로드 순서와 현재 규모

| 순서 | 시트 | index.html 시트 번호 / 줄 | React import 줄 | 규칙 | 선언 | 테마 규칙 | !important | 숫자 색 선언 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | `history.css` | 6 / 25 | 25 | 87 | 381 | 2 | 3 | 2 |
| 2 | `sidebar-utility.css` | 29 / 52 | 43 | 93 | 319 | 9 | 0 | 5 |
| 3 | `sidebar-unified.css` | 78 / 109 | 93 | 24 | 122 | 0 | 2 | 0 |
| 4 | `sidebar-section-polish.css` | 80 / 117 | 97 | 30 | 129 | 1 | 5 | 0 |
| 5 | `sidebar-history-scroll.css` | 81 / 118 | 99 | 22 | 84 | 0 | 0 | 0 |
| 6 | `sidebar-util-expanded-scroll.css` | 82 / 119 | — | 1 | 4 | 0 | 0 | 0 |

- `tools/chat_structure_audit.py`의 파서와 `--file … --list colors|important|themed` 수치다. 규칙·선언 합계에서 `@media` 컨테이너 및 키프레임은 제외된다. 이 기준에서 여섯 시트는 257규칙, 1,039선언이다.
- 저장소 HTML 중 여섯 시트를 직접 링크하는 곳은 Chat `index.html` 한 곳이다. 여섯 시트 내부에 로컬 import가 없고, 런타임 JS가 여섯 시트를 추가하는 경로도 없다.
- React `src/styles/operational.css`가 순서대로 시트 1~5를 가져온다. React의 `Sidebar.tsx`는 `#workspaceNav`를 가지며 `#utilSubmenu`가 없어서 6번 시트의 선택자는 일치하지 않는다. 통합할 때 React import 순서와 CSS 의존 경로를 보존한다.
- 공용 시트와의 순서가 중요하다. `sidebar-utility.css` 앞은 `accessibility-polish.css`다. `sidebar-unified.css`와 `sidebar-section-polish.css` 사이에는 `padiem-dark-contrast.css`가 있다. 5·6번 다음에는 `interaction-polish.css`, `mobile-header-collapse.css`, `chat-screen-polish.css`, `mobile-target-legibility.css`가 차례로 온다.
- `theme-init.js` 및 `theme.js`의 Glass 코어·인물 시트는 `index.html` 앞부분의 링크를 재사용한다. Glass 읽기 시트와 모드 시트는 실행 중 head 뒤쪽에 붙는다. `message-lifecycle.js`의 기능 표시 CSS와 유틸·파일 화면의 `pc-file-exchange.css`도 기능 활성에 따라 추가된다. `interaction-polish.js`의 삽입 경로는 이미 있는 정적 링크를 확인한다. 이 경로들이 공급하는 다른 선택자도 이동 전에 비교한다.

## 겹침과 현재 승자

전체 선택자·속성이 동일한 대상은 **37개**다. 쉼표로 연결된 선택자를 각각 세고 공백을 정규화했다. 속성이 같고 끝 복합 선택자가 같은 넓은 후보는 65개다. 넓은 후보 수는 앞 문맥을 제외한 조사 범위이며 상태나 조상 조건이 달라 같이 적용되지 않는 규칙도 포함한다. 축약 속성에 의한 경쟁은 별도로 확인한다.

| 시트 쌍 | 전체 선택자+속성 | 끝 복합 선택자+속성 |
| --- | ---: | ---: |
| `sidebar-unified` ↔ `sidebar-section-polish` | 25 | 36 |
| `sidebar-section-polish` ↔ `sidebar-history-scroll` | 7 | 12 |
| `sidebar-unified` ↔ `sidebar-history-scroll` | 3 | 8 |
| `sidebar-utility` ↔ `sidebar-history-scroll` | 2 | 7 |
| `history` ↔ `sidebar-unified` | 0 | 6 |
| `history` ↔ `sidebar-utility` | 0 | 5 |
| `history` ↔ `sidebar-section-polish` | 0 | 4 |
| `sidebar-utility` ↔ `sidebar-unified` | 0 | 4 |
| `sidebar-utility` ↔ `sidebar-section-polish` | 0 | 3 |

표에 없는 여섯 쌍은 두 집계 모두 0이다. `sidebar-util-expanded-scroll.css`의 `:has()`는 `#workspaceNav`를 조건부로 선택한다. 같은 대상임을 판단할 때 `:is(#projectsSection, #workspaceNav)`의 가지와 `overflow`의 두 축까지 함께 확인했다.

| 대상 | 앞선 값 | 이기는 선언 또는 조건 |
| --- | --- | --- |
| 데스크톱 `#workspaceNav` | history-scroll의 `:is()`가 `flex: 0 1 auto`, `min-height: 90px`, `max-height: min(32dvh, 290px)`, 축별 `hidden/auto` 지정 | 유틸 펼침이면 expanded-scroll `:has()`의 `0 0 auto / 0 / none / visible`. 구체도 `(2,3,2)`가 `(1,2,2)`보다 높다. 닫힌 상태는 801px 이상에서 history-scroll의 상호 배타적인 `:not(:has())`가 같은 값을 준다. 800px 이하는 바탕 제한을 사용한다. |
| 모바일 `#workspaceNav` | 데스크톱 미디어 규칙의 적용 범위 밖 | 열린 서랍에서 유틸 접힘·펼침 모두 `flex: 0 1 auto / min-height: auto / max-height: none / visible`을 확인했다. 네비 높이는 185px에서 461px로 바뀐다. |
| `.sidebar-bottom` 위치와 하단 | utility `sticky / 0` | 921px 이상은 같은 구체도의 뒤 history-scroll이 `static / auto`. 390px은 utility의 `sticky / 0px`. |
| 비Glass 프로젝트·기록 행 배경과 테두리 | unified와 section-polish의 셀 배경·테두리 | history-scroll의 `html:not([data-glass-mode])`가 일반 셀을 투명·무테로 지정한다. 선택/호버 상태는 각 상태의 history-scroll 규칙이 우선한다. |
| 일반 행의 최소 높이 | unified `44px` | section-polish `46px`. 구체도 동률의 뒤 규칙. |
| `.project-row > .project-manage` 표시 | unified `display: grid` | section-polish `display: flex !important`. 다섯 테마 두 폭에서 `flex`. |
| 행 내부 버튼 테두리 | unified·history-scroll `border: 0` | section-polish의 `border: 0 !important`. `.history-row .history-actions > .history-more`의 구체도도 더 높다. |
| 기록 행의 열린 메뉴 배경 | section-polish와 history-scroll `var(--sidebar)` | Glass에서는 `shared-six-panel-frame.css`의 테마·행·메뉴 문맥 구체도가 높아 `rgba(248,250,252,.98)`가 이긴다. 다른 테마는 `var(--sidebar)`로 렌더링된다. |
| 로그인한 계정 아바타 | utility `.sidebar-account .account-avatar`의 `background-color: var(--calendar-paper)` | signed-in 선택자 `(0,3,0)`의 `background: color-mix(in srgb, var(--accent) 12%, transparent)`가 `(0,2,0)`의 뒤 longhand를 이긴다. 글자색은 `--sidebar-utility-avatar-ink`의 `#17324a`다. |

`tools/chat_structure_audit.py --overrides '#workspaceNav' flex`, `--overrides '.history-actions-menu' background`와 `--overrides '.account-avatar' background` 같은 조회로 로드 순서를 확인했다. 감사 도구는 복합 선택자의 인자 목록, 미디어 일치, 축약 선언의 longhand 경쟁을 브라우저처럼 해석하지 않는다. 이 경우 실제 선택자와 CSS의 원문을 함께 대조했다.

### 5테마 × 2폭 계산값

`tools/chat_pixel_compare.py --computed '#workspaceNav' overflow-y`는 기본 1440px에서 다섯 테마 모두 `visible`을 출력했다. 이 명령의 현재 구현은 폭을 1440px으로 고정한다. 같은 도구의 정적 서버·Chromium·합성 응답을 재사용해 1440×950과 390×844에서 브라우저 계산값을 읽었다. 기록 펼침, 섹션 토글 포커스, 기록 메뉴, 계정 메뉴, 유틸 펼침을 표본으로 삼았다. 기본 비교의 대화 화면은 #9454에서 `home`으로 잡혔으므로 추가 표본에서는 `chat` 상태와 기록 26행 및 메시지 4개를 확인했다.

| 테마 | 기록 행 글자 RGB · 두 폭 동일 | 기록 메뉴 배경 · 두 폭 동일 | 푸터 위치 · 데스크톱 / 모바일 |
| --- | --- | --- | --- |
| light | `25,25,29` | `rgb(241,241,245)` | `static / sticky` |
| dark | `237,244,250` | `rgb(14,20,27)` | `static / sticky` |
| padiem-glass | `247,249,251` | `rgba(248,250,252,.98)` | `static / sticky` |
| cinematic | `247,248,250` | `rgba(6,9,15,.88)` | `static / sticky` |
| padiem-home | `26,34,48` | `rgba(255,255,255,.62)` | `static / sticky` |

다섯 테마 두 폭에서 약관은 `13px`, 프로젝트 관리 버튼은 `flex`였다. 짧은 데스크톱을 추가로 검증하는 `test_9407_05_sidebar_util_expanded_scroll.py`는 PR 1의 대상 규칙이 동작하는지 확인한다.

### 전체 선택자가 일치하는 37개

아래 승자는 여섯 시트 안에서의 동일 대상 경쟁 결과다. 상태·구체도가 다른 선언이나 다른 시트가 이기는 경우는 위 표에 따로 적었다.

| 선택자 | 속성 | 앞 값 → 승자 | 승리 이유 | 정리 PR |
| --- | --- | --- | --- | --- |

| `html body .app-shell .sidebar .history-actions > .history-more` | `background` | sidebar-unified.css:143 `transparent` → sidebar-history-scroll.css:112 `transparent` | 같은 구체도의 뒤 시트 | 9 |
| `html body .app-shell .sidebar .history-actions > .history-more` | `border` | sidebar-unified.css:141 `0` → sidebar-history-scroll.css:114 `0` | 같은 구체도의 뒤 시트 | 9 |
| `html body .app-shell .sidebar .history-actions > .history-more` | `box-shadow` | sidebar-unified.css:144 `none` → sidebar-history-scroll.css:115 `none` | 같은 구체도의 뒤 시트 | 9 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `display` | sidebar-unified.css:132 `block` → sidebar-section-polish.css:145 `block` | 같은 구체도의 뒤 시트 | 9 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `flex` | sidebar-unified.css:133 `0 0 19px` → sidebar-section-polish.css:146 `0 0 19px` | 같은 구체도의 뒤 시트 | 9 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `height` | sidebar-unified.css:131 `19px` → sidebar-section-polish.css:148 `19px` | 같은 구체도의 뒤 시트 | 9 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `width` | sidebar-unified.css:130 `19px` → sidebar-section-polish.css:147 `19px` | 같은 구체도의 뒤 시트 | 9 |
| `html body .app-shell .sidebar .project-row > .project-manage` | `display` | sidebar-unified.css:126 `grid` → sidebar-section-polish.css:138 `flex !important` | !important | 8 |
| `html body .app-shell .sidebar .project-row > .project-manage` | `font-size` | sidebar-unified.css:125 `0` → sidebar-section-polish.css:142 `0` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar .sidebar-bottom` | `bottom` | sidebar-utility.css:609 `0` → sidebar-history-scroll.css:71 `auto` | 921px 이상 뒤 시트. 모바일은 앞 선언 | 2 |
| `html body .app-shell .sidebar .sidebar-bottom` | `position` | sidebar-utility.css:608 `sticky` → sidebar-history-scroll.css:70 `static` | 921px 이상 뒤 시트. 모바일은 앞 선언 | 2 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `flex` | sidebar-unified.css:91 `1 1 0` → sidebar-section-polish.css:123 `1 1 0` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `height` | sidebar-unified.css:94 `44px` → sidebar-section-polish.css:124 `44px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `min-height` | sidebar-unified.css:95 `44px` → sidebar-section-polish.css:125 `44px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `padding` | sidebar-unified.css:96 `0 10px` → sidebar-section-polish.css:126 `0 10px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `background` | sidebar-section-polish.css:18 `transparent` · sidebar-section-polish.css:114 `transparent` → sidebar-history-scroll.css:112 `transparent` | 같은 구체도의 뒤 시트 | 4 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `background-color` | sidebar-section-polish.css:19 `transparent` · sidebar-section-polish.css:115 `transparent` → sidebar-history-scroll.css:113 `transparent` | 같은 구체도의 뒤 시트 | 4 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `border` | sidebar-history-scroll.css:114 `0` → sidebar-section-polish.css:116 `0 !important` | !important | 4 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `box-shadow` | sidebar-section-polish.css:21 `none` · sidebar-section-polish.css:118 `none` → sidebar-history-scroll.css:115 `none` | 같은 구체도의 뒤 시트 | 4 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `border-radius` | sidebar-unified.css:119 `0 10px 10px 0` → sidebar-section-polish.css:135 `0 10px 10px 0` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `color` | sidebar-unified.css:122 `inherit` → sidebar-section-polish.css:171 `inherit` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `flex` | sidebar-unified.css:111 `0 0 44px` → sidebar-section-polish.css:129 `0 0 44px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `height` | sidebar-unified.css:113 `44px` → sidebar-section-polish.css:132 `44px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `min-height` | sidebar-unified.css:115 `44px` → sidebar-section-polish.css:133 `44px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `min-width` | sidebar-unified.css:114 `44px` → sidebar-section-polish.css:130 `44px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `padding` | sidebar-unified.css:116 `0` → sidebar-section-polish.css:134 `0` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `width` | sidebar-unified.css:112 `44px` → sidebar-section-polish.css:131 `44px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `align-items` | sidebar-unified.css:73 `center` → sidebar-section-polish.css:101 `center` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `background` | sidebar-unified.css:80 `var(--sidebar-unified-row-wash)` → sidebar-section-polish.css:105 `var(--sidebar-section-polish-row-bg)` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `border` | sidebar-unified.css:78 `1px solid transparent` → sidebar-section-polish.css:106 `1px solid var(--line)` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `border-radius` | sidebar-unified.css:79 `var(--radius-sm)` → sidebar-section-polish.css:107 `11px` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `display` | sidebar-unified.css:72 `flex` → sidebar-section-polish.css:100 `flex` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `gap` | sidebar-unified.css:74 `0` → sidebar-section-polish.css:102 `0` | 같은 구체도의 뒤 시트 | 8 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `min-height` | sidebar-unified.css:77 `44px` → sidebar-section-polish.css:103 `46px` | 같은 구체도의 뒤 시트 | 8 |
| `html:not([data-glass-mode]) body .app-shell .sidebar .project-row:has(.project-item[aria-current="true"])` | `background` | sidebar-section-polish.css:13 `var(--sidebar-section-polish-row-current-bg)` → sidebar-history-scroll.css:106 `var(--sidebar-history-scroll-row-active-bg)` | 같은 구체도의 뒤 시트 | 4 |
| `html:not([data-glass-mode]) body .app-shell .sidebar :is(.project-row, .history-row)` | `background` | sidebar-section-polish.css:4 `var(--sidebar-section-polish-row-bg)` → sidebar-history-scroll.css:93 `transparent` | 같은 구체도의 뒤 시트 | 4 |
| `html:not([data-glass-mode]) body .app-shell .sidebar :is(.project-row, .history-row)` | `border` | sidebar-section-polish.css:5 `1px solid var(--line)` → sidebar-history-scroll.css:95 `0` | 같은 구체도의 뒤 시트 | 4 |

## 최종 시트와 13개 PR

기존 `sidebar-utility.css`를 같은 링크 위치에서 `sidebar.css`로 이름을 바꿔 받는 시트로 삼는다. 계획 기준은 319선언이며, 두 수리를 병합한 기준에는 321선언이 있다. 이 선언의 내용과 소스 순서를 유지한다. 첫 묶음에서 옮기는 선언은 유틸 펼침 예외 4개다. 해당 선택자의 구체도 `(2,3,2)`는 바탕의 `(1,2,2)`보다 높고 닫힌 분기와 상호 배타적이다. React의 사이드바에는 `#utilSubmenu`가 없어 이 예외가 적용되지 않는다.

`history.css`의 사이드바 부분은 161선언과 키프레임 2선언이다. 검색·로그인·복구 등 220선언은 같은 로드 자리의 `chat-dialogs.css`에 보존한다. 원본 집계에서 유틸 펼침만 60선언 이내의 독립 시트다. `sidebar-history-scroll.css` 84, `sidebar-section-polish.css` 129, `sidebar-unified.css` 122선언은 한도에 맞춰 나눈다. 표의 원본 선언은 실제로 처리할 구간의 수이며, 수신 시트에서 함께 바꾸거나 삭제하는 선언과 토큰 정의도 60개 한도에 포함한다.

| PR | 대상 시트 | 원본 선언 | 작업 | 확인할 위험 |
| ---: | --- | ---: | --- | --- |
| 1 | `sidebar-util-expanded-scroll.css` | 4 | utility 시트는 같은 위치에서 `sidebar.css`로 이름을 바꾼다. 펼침 규칙을 옮기고 빈 시트와 링크를 지운다. | 낮은 데스크톱에서 네비가 잘리는지, 모바일 920/921px, React import와 파일 참조 |
| 2 | `sidebar-history-scroll.css` | 42 | 데스크톱 스크롤·프로젝트/기록 목록·닫힌 유틸 규칙을 옮긴다. 하단 `position/bottom` 겹침 2개를 폭별로 정리한다. | 계정·약관과 내부 스크롤, 높이 801px 경계 |
| 3 | `sidebar-history-scroll.css` | 42 | 행 페인트와 팝업·모바일 서랍·그룹 경계를 옮긴다. 빈 시트와 참조를 지운다. | Glass 행, 메뉴 z-index, 모바일 스크롤 도달 |
| 4 | `sidebar-section-polish.css` | 47 | 행·동작 셀·프로젝트 관리 버튼을 합친다. history-scroll과 겹치는 7개를 제거한다. | 행 선택/호버/포커스, 테두리와 관리 버튼 표시 |
| 5 | `sidebar-section-polish.css` | 53 | 섹션 제목·프로젝트 추가·접기를 합치고 초점 하한을 옮긴다. 추가 버튼 페인트의 우선순위를 해소한다. | 더하기 버튼과 제목, 초점 링, 펼침 표식 |
| 6 | `sidebar-section-polish.css` | 29 | 남은 아이콘·더보기·Glass 필터를 합친다. 홈 카드 145px 규칙은 `padiem-first-use.css`로 옮기고 빈 링크를 지운다. | 모바일 홈 카드, 블러, 더보기 |
| 7 | `sidebar-unified.css` | 43 | 새 채팅+검색 셀과 숨김 라벨을 합친다. 하위 셀 그림자의 우선순위를 해소한다. | 비활성 검색, 키보드, 셀 그림자 |
| 8 | `sidebar-unified.css` + `sidebar-history-scroll-edge.css` (#9558) | 42 + 12 | 프로젝트·기록 행과 하위 버튼을 합치고 스크롤 막대 구역 확장·제목 구분선 규칙도 sidebar로 옮긴다. 빈 경계 시트와 링크를 지운다. | 행 상태, 44px 동작 영역, 관리 셀 배경, 스크롤 막대 두께별 칸 폭 |
| 9 | `sidebar-unified.css` | 37 | 아이콘·메뉴 앵커·섹션 토글과 초점 표시를 합친다. section-polish 4개와 history-scroll 3개 겹침, 빈 링크를 지운다. | 더보기·메뉴 위치·포커스·섹션 제목 |
| 10 | `history.css` | 57 | 계정·기록 행·삭제·분류·도구 그룹을 합친다. | 로그인 상태, 기록 행과 접힘 |
| 11 | `history.css` | 55 | 스켈레톤·실패·재시도와 메뉴 동작을 옮긴다. 키프레임 2선언을 포함하고 스켈레톤 우선순위 3개를 해소한다. | reduced motion과 실제 스켈레톤·실패 표시 |
| 12 | `history.css` | 51 | 기록 편집과 남은 메뉴를 합친다. 비사이드바 220선언은 같은 위치의 `chat-dialogs.css`에 남긴다. | 이름 편집, 검색·인증·프로젝트 backdrop |
| 13 | `sidebar.css`의 기존 utility 부분 | ≤60 | Glass 전용 배치를 기존 테마 배치 시트로 보낸다. 테마별 계정 메뉴 페인트를 역할 토큰으로 연결하고 남은 접근성 하한을 옮긴다. | 데스크톱 접기, Glass 메뉴, 키보드와 계정 상태 |

최근 작은 시트의 배정은 PR 1의 `sidebar-util-expanded-scroll.css`(#9420)와 PR 8의 `sidebar-history-scroll-edge.css`(#9558)다. `conversation-model-chip.css`(#9561)는 입력창의 모델 선택 칩이므로 **C4 밖**이며, 이 계획의 어떤 단계에서도 옮기거나 고치지 않는다.

`sidebar.css`는 같은 역할의 색 토큰을 읽는다. Glass 전용 배치는 기존 테마 배치 시트에, 글자·터치·초점 하한은 이유와 함께 `accessibility-floor.css`에 둔다. 여섯 시트의 기존 `!important` 10개는 행 페인트·스켈레톤·표시의 경쟁 규칙을 합쳐 해소한다. 아바타 대비 수리에서 확정한 팔레트는 C4의 기준 화면으로 포함한다.


## 구조 래칫과 검증

`test_structure_ratchet.py`는 기준 트리에 이미 있는 파일의 규칙 수가 늘면 실패한다. 기존 `sidebar.css`가 생긴 뒤에는 중복 규칙을 실제로 줄여 그 검사를 통과할 수 있는 묶음부터 적용한다. 순수 이동에 필요한 새 규칙이 여전히 막히는 묶음은 선행 검토가 필요하다. 동일 선택자·미디어 문맥·선언의 제공 시트 감소와 수신 시트 증가를 1:1로 증명할 때만 이동으로 인정하는 래칫 개선이 후보이며, 전체 우선순위·색 수치와 미상쇄 규칙 증가는 계속 검사해야 한다. 첫 묶음은 기존 가드와 허용 목록을 사용한다.

PR 1은 펼침 시트 1규칙·4선언을 옮기고 빈 시트와 직접 링크를 각각 1개 지운다. 받는 utility 시트의 선언과 위치는 유지한다. 파일 경로를 확인하는 기존 회귀 계약과 `--sidebar-utility`의 토큰 가족 지문도 새 이름의 실제 그룹에 맞춘다. CSS 시트 수는 1개 줄어들며 다른 구조 수치는 수리 병합 후 기준과 대조한다.

PR 1 검증은 공식 픽셀 조합과 강제 상태 조합을 사용한다. 데스크톱 사이드바 열림·접힘, 26개 기록이 있는 목록, 유틸을 연 네비, 마지막 유틸 항목까지 스크롤, 모바일 서랍 열림을 확인한다. 원시·보정 픽셀 차이 0과 상태 표식을 각각 확인한다. 대조쌍에서는 같은 리비전을 다시 캡처한다. 변조는 대상 규칙의 `max-height: none`을 인메모리 응답에서 `52px`로 바꾸고 데스크톱 유틸 화면에서 차이를 검출한다.

영향받는 CSS 계약의 시트 참조를 교체하고 단언을 유지한다. #9420 스크롤 브라우저 시험, 구조 감사·래칫, R5/R6와 테스트 파일 크기 가드, tier 가드 및 React 번들 검사를 실행한다. 실제 변경은 Ready 전 정확한 HEAD의 관련 CI를 확인한다.

### 두 번째 묶음 구현

데스크톱 기록·프로젝트 스크롤 규칙 8개와 선언 40개를 `sidebar.css`로 옮겼다. 접힌 기록 섹션과 기록 제목 행의 같은 flex 값을 합쳤다. 접힌 목록의 `display: none`은 `sidebar-section-polish.css`가 같은 요소에 이미 적용한다. 서랍 하단은 921px 조건의 여집합에서 `sticky / 0`, 데스크톱은 `static / auto`다. 두 폭의 규칙은 경계에서 동시에 적용되지 않는다.

받는 시트의 계정 이름, 숨김 상태, 회전 표시, 만료 아바타와 접힌 입력창 너비에 반복된 규칙을 9개 줄였다. 받는 시트는 94규칙을 유지했다. 원본 42선언과 받는 시트의 18선언을 처리했다. 남은 모바일 스크롤과 행 페인트 규칙은 세 번째 묶음의 범위다.

최근 대화 26개를 넣은 뒤 목록 자체의 스크롤 위치, 화면에 보이는 기록 행, 기록 접힘을 확인한다. 로그인·로그아웃·만료 계정과 920/921px, 800/801px 경계도 검증했다. 후속 CI 규칙 #9476에 따라 로컬 검증을 마친 뒤 Ready로 전환해 무거운 두 검사를 시작한다. [구조 실측](structure_baseline.json) · [픽셀 결과](history-scroll-pixel-evidence.json) · [상태 캡처](history-scroll-state-evidence.png)

### 세 번째 묶음 구현

모바일 서랍·기록 목록의 두 스크롤 영역과 하단 여백을 `sidebar.css`로 옮겼다. 이 폭에서는 기록 목록 높이 한도 `min(44dvh, 360px)`를 유지한다. 기록 구분선과 비활성 도구를 옮기고, Chat·Claw 묶음은 기존 규칙에 `flex-shrink: 0`을 합쳤다.

행 바탕·호버·선택은 `sidebar-section-polish.css`의 같은 대상에 뒤 시트의 최종값을 반영했다. 팝업 바탕은 `sidebar-unified.css`의 같은 선택자에 합쳤다. 행 안쪽 버튼의 투명 배경·테두리·그림자는 기존 규칙이 유지한다. 두 구분선의 서로 다른 여백을 보존하고, 받는 시트에서 값이 같은 숨김·호버·초점·링크 규칙을 6개 줄였다. 기존 94규칙의 상한을 지켰다.

`sidebar-history-scroll.css`와 정적 HTML 링크, React import를 각각 하나 지웠다. 두 진입점 모두 `sidebar.css`를 한 번 로드한다. 이름과 값을 유지한 기록 역할 토큰 4개는 `--sidebar` 가족 지문에 포함했다. [구조 실측](structure_baseline.json) · [픽셀 결과](history-scroll-mobile-pixel-evidence.json) · [상태 캡처](history-scroll-mobile-state-evidence.png)

### 네 번째 묶음 구현

- [x] 프로젝트·기록 행의 46px 높이, 44px 제목·동작 셀, 프로젝트 관리 버튼과 기록 더보기의 최종 배치를 `sidebar-unified.css`로 옮겼다. 상대 위치와 팝업 배경·z-index도 같은 시트에 합쳤다.
- [x] 제공 시트에서 11규칙·50선언을 처리했다. 46선언은 옮기고 가려진 4선언은 지웠다. unified에서 항상 가려지는 행 상태 2규칙과 상속 기본값인 SVG 색 규칙 1개, 사용하지 않는 행 색 토큰 2개도 제거했다. 두 시트의 선언 합계는 255에서 210으로 줄고 규칙 상한은 unified 24개를 유지한다.
- [x] 옮긴 행 테두리·관리 버튼 표시의 `!important` 두 개는 실제 픽셀을 확인한 뒤 제거했다. unified 2, section-polish 5→3으로 두 시트 합계는 7→5, 전체는 86→84로 줄었다.
- [x] 원문 위치만 보던 단언을 파싱한 선택자·정확한 값 단언으로 바꿨다. 두 시트의 소유권과 합계, 제거한 토큰 목록, 키보드 초점 역할을 별도로 확인한다.
- [x] 5테마 × 1440·768·390폭 × 10상태 150쌍, 공식 홈 로그인 10쌍, 대조 2쌍의 원시·보정 픽셀 차이가 모두 0이다. 선택 행 역할 토큰 변조는 원시 10,022·보정 10,020픽셀 차이를 잡았다. [구조 실측](structure_baseline.json) · [픽셀 결과](section-polish-row-pixel-evidence.json)

### 다섯 번째 묶음 구현

- [x] 섹션 제목·추가 버튼·토글 초점·펼침/접힘 표식을 `sidebar-section-controls.css`에 7규칙·43선언으로 합쳤다. 정적 HTML과 React가 unified 뒤, 기존 polish 앞 순서로 한 번씩 부른다.
- [x] 제공 section-polish에서 처리한 53선언 중 초기 chevron의 숨은 5개, 제목 기본 padding, 덮인 margin, 전역 box-sizing, 공용 선언으로 대체한 2개를 제외했다. 최종 규칙 값은 유지하고 `!important` 3개는 실제 픽셀을 확인한 뒤 제거했다(전체 84→81).
- [x] 접힘 `display: none`은 sidebar의 기존 그룹에, reduced-motion `transition: none`은 interaction-polish의 기존 그룹에 합쳐 규칙·선언을 새로 만들지 않았다. unified 24, sidebar 94, interaction 39규칙을 그대로 유지한다.
- [x] 원문 단언을 선택자별 크기·색·초점·아이콘·HTML/React 로드 순서 단언으로 바꿨다. 5테마 × 3폭 × 11상태 165쌍, 공식 홈 로그인 10쌍, 대조 2쌍 모두 원시·보정 픽셀 차이 0이다. 토글 역할 토큰 변조는 원시 1,884·보정 1,882픽셀 차이를 잡았다. [구조 실측](structure_baseline.json) · [픽셀 결과](section-controls-pixel-evidence.json)

### 여섯 번째 묶음 구현

- [x] 비Glass 행 기본·호버·선택, 프로젝트 관리와 기록 더보기 SVG는 `sidebar-unified.css`로, Glass 제목 필터는 기존 `padiem-glass.css`의 같은 필터 해제 규칙으로 옮겼다. 홈 카드 145px 및 자식 높이 6선언은 `padiem-first-use.css`로 옮겼다. 제공 8규칙·29선언을 모두 처리하고 빈 시트와 HTML 링크·React import·CI 경로를 제거했다.
- [x] 뒤 section-controls가 덮는 제목 선언 3개를 제거했다. 기록 메뉴의 right/top은 history 공용 선언을 재사용하고 background/z-index도 그 규칙에 합쳤다. 부모 position 및 open z-index는 전체 비교의 차이 검출 후 원래 선택자와 값 그대로 복원했다. first-use의 같은 display:none 4규칙은 1규칙으로 묶었다.
- [x] 정리 결과 unified 24규칙·133선언·테마 규칙 0, first-use 13규칙·28선언, history 87규칙·383선언, padiem-glass 69규칙·213선언이다. 전체는 106→105시트, 4,343→4,334규칙이며 `!important`는 81개로 변화가 없다. 구조 래칫·허용 목록·파일 크기 상한은 늘리지 않았다.
- [x] 행 상태·SVG·Glass 필터·홈 카드·기록 메뉴의 원문 단언을 선택자별 정확한 값으로 옮기고 HTML/React 고유 로드와 순서를 고정했다. 토큰 이름과 값은 유지하면서 퇴역 시트의 4개 토큰을 sidebar 가족의 정확한 지문에 합류시켰다. React CI가 first-use 변경도 수집하도록 두 트리거 경로를 갱신했다.
- [x] 5테마 × 1440·768·390폭 × 11상태 165쌍, 공식 홈 로그인 10쌍, 대조 2쌍 모두 원시·보정·계산값 차이 0이다. 선택 행 역할 토큰 변조는 원시 10,022·보정 10,020픽셀 차이를 잡았다. [구조 실측](structure_baseline.json) · [픽셀 결과](section-polish-pixel-evidence.json)

### 일곱 번째 묶음 구현

- [x] 새 채팅+검색 셀·아이콘·hover/active·disabled·숨김 라벨의 8규칙·43선언을 `sidebar.css`로 옮겼다. 원 대상은 `sidebar-unified.css`에 16규칙·90선언을 남기고 받는 쪽은 94규칙·384선언을 유지한다. 하위 셀의 그림자 우선순위는 실제 포커스 비교를 유지하고, 두 버튼 ID의 명시도로 기존 우선도와 같은 `box-shadow: none`을 `!important` 없이 보장한다.
- [x] 새 선택자가 덮는 구버전 동작 행 3규칙, 같은 flex 결과의 로그인 2규칙, 공유 레이아웃의 프로필 로그아웃, 계정 flex/grid, 같은 배경의 Glass 호버·상속색을 제거하거나 공용 규칙으로 합쳤다. 제거한 7규칙과 이동한 8규칙 사이의 차이는 계정 공통 규칙 통합으로 상쇄했고, 받는 쪽 규칙 상한 94개를 넘지 않는다.
- [x] 검색 disabled의 `opacity:.78`, 셀 `gap:0`·44px·44px 너비, `box-shadow:none !important`, 아이콘 display/width와 접근성 숨김 라벨을 선택자별 정확한 값으로 고정한다. 로그인 버튼은 결합된 규칙의 항목 선택자와 기존 터치·초점 계약도 확인한다. 원문 위치 단언을 새 위치의 파싱 계약으로 대체했다.
- [x] `!important`는 81→80으로 줄였고 전체 구조는 105→105시트·4,334→4,326규칙·테마 규칙 695→694으로 낮췄다. 색 리터럴과 로컬 import, 구조 래칫·허용 목록·파일 크기 상한은 늘리지 않았다. 새 시트가 생기거나 없어지지 않아 HTML·React·CI 경로 변경은 없다.
- [x] 5테마 × 1440·768·390폭 × 14상태 210쌍, 공식 홈 로그인 10쌍, 대조 2쌍의 원시·보정·계산값 차이가 모두 0이다(210쌍 3,295초, 홈 로그인 140초, 대조 31초). 직전 144쌍 뒤 관찰된 62픽셀 차이는 조합이 기록되지 않아 같은 조합을 다시 돌릴 수 없었고, 전 210쌍이 0이었으며 흔들림이 의심된 글래스 포커스·히스토리 조합 3개를 각각 5회 반복해 모두 0이었다(허용 오차는 넓히지 않았다). 셀 배경 토큰 변조는 원시 9,720·보정 9,716픽셀 차이와 계산값 불일치로 검출했다. [구조 실측](structure_baseline.json) · [픽셀 결과](sidebar-unified-actions-pixel-evidence.json)

### 여덟 번째 묶음 구현

- [x] 프로젝트·기록 제목 셀, 공통 하위 셀, 44px 동작 셀, 프로젝트 관리 버튼, 기록 더보기, 동작 초점의 44선언을 `sidebar.css`로 옮겼다. 전체 규칙 5개와 더보기 규칙의 9선언을 옮기고, 60선언 상한을 지키기 위해 더보기 `cursor`만 9/13 대상으로 남겼다. #9558의 스크롤 경계 4규칙·12선언도 같은 최종값으로 흡수하고 빈 시트와 정적 HTML 링크를 삭제했다.
- [x] 받는 시트에서 전폭 미디어와 같은 overflow 규칙, 하단 항목 2규칙, 계정 크기·아바타·이름·토글·로그인의 중복 레이아웃 6규칙을 공용 규칙으로 합쳐 9규칙을 줄였다. 스크롤 구역의 음수 마진은 기존 동일 선택자에 합쳤다. 받는 쪽은 94규칙·435선언을 유지하고 unified는 11규칙·46선언으로 줄었다.
- [x] 원문 위치·자식 선택자 단언을 새 위치의 선택자별 44px 크기, 투명 배경, grid 배치, 제목 `::before`의 구분선 값으로 바꿨다. 시트 퇴역과 HTML/React 고유 로드도 확인한다. 구조 래칫과 관련 정적·브라우저 계약, R5/R6 파일 크기 가드를 통과했다.
- [x] 전체 구조는 108→107시트, 4,351→4,342규칙이고 `!important`는 80→79, 테마 규칙 694로 줄거나 같다. 이동 56선언과 받는 중복 삭제 3선언으로 처리 총량은 59개다. 색 리터럴·로컬 import·구조 래칫·허용 목록·파일 크기 상한은 늘리지 않았다.
- [x] 5테마 × 1440·768·390폭 × 14상태 210쌍(2,653.3초), 공식 홈 로그인 10쌍, 대조 2쌍의 원시·보정·계산값 차이가 모두 0이다. 검색 컨트롤러가 비활성 버튼을 다시 활성화한 초기 흔들림 3조합은 상태 고정과 `opacity: 0.78` 검증을 추가해 각각 5회 반복한 15쌍도 모두 0이다(허용 오차는 그대로). 제목 글자 토큰 변조는 원시 2,878·보정 2,827픽셀 차이와 계산값 불일치로 검출했다(최종 측정 합계 3,020.1초). [구조 실측](structure_baseline.json) · [픽셀 결과](sidebar-unified-rows-pixel-evidence.json)

### 아홉 번째 묶음 구현

- [x] 행 바탕·비Glass 행·호버·선택 행·SVG·행 호버 커서·열린 메뉴 앵커·행 초점의 33선언을 `sidebar.css`로 옮겼고, 히스토리 액션의 상대 위치는 기존 동작 셀 규칙에 합쳤다. 더보기 호버의 투명 배경 1선언은 공용 행 규칙이 이미 같은 값을 주어 중복으로 제거했다. #9574의 전체 행 토글 기본 규칙 15선언도 같은 시트로 옮겼고, 섹션 시트의 호버·포커스 배경과 포커스 외곽선은 이미 한 규칙으로 합쳐져 있다.
- [x] 받는 시트에서 프로필 항목 투명 배경, 링크 밑줄 없음, Glass 브랜드 행, 게스트 메뉴 버튼 표시, 토글 토큰 레이아웃, 게스트 메뉴 화살표, 만료·게스트 이름 색의 8규칙을 공용 규칙으로 합쳐 94규칙을 유지했다. 토글 기본 규칙은 sidebar가 받고 섹션 시트는 7규칙을 유지한다. 늘 숨김인 프로필 패널의 죽은 규칙 1개도 지웠다. unified 시트와 정적 HTML 링크, React import, React CI 경로를 함께 제거했다.
- [x] 원문 위치 단언을 새 위치의 선택자별 행 바탕·선택 배경·SVG 크기·메뉴 앵커·토글·포커스 선언으로 바꿨다. 토큰 가족 표식은 삭제된 unified에서 sidebar 가족으로 합치고 해시를 다시 계산했다. 구조 래칫과 관련 정적·브라우저 계약, R5/R6 파일 크기 가드를 통과했다.
- [x] 전체 구조는 108→107시트, 4,342→4,331규칙이고 `!important`는 79 유지, 테마 규칙은 692→691이다. 이동 48선언, 중복 삭제 1선언, 받는 시트 처리 11선언으로 총량은 60개다. 색 리터럴·로컬 import·구조 래칫·허용 목록·파일 크기 상한은 늘리지 않았다.
- [x] 5테마 × 1440·768·390폭 × 14상태 210쌍(2,905.0초), 공식 홈 로그인 10쌍, 대조 2쌍의 원시·보정·계산값 차이가 모두 0이다. #9574·#9572를 merge-forward한 최종 코드에서 테마×폭 15묶음으로 실행했고, 중간 브라우저 드라이버 종료는 픽셀 차이가 아니라 실행 중단으로만 처리했다(허용 오차는 그대로). 선택 행 토큰 변조는 원시 10,022·보정 10,020픽셀 차이와 계산값 불일치로 검출했다(최종 측정 합계 3,090.3초). [구조 실측](structure_baseline.json) · [픽셀 결과](sidebar-unified-final-pixel-evidence.json)

## 계획 당시 아바타 대비

계획 당시 합성 로그인 상태에서 사진이 없는 계정의 이니셜이 Dark와 Cinematic 배경에 묻혔다. #9460에서 Dark, Cinematic, Glass의 아바타 대비를 수리했다. 유틸 스크롤 규칙이 활성화되기 전의 기본 화면에서도 재현된다. 원인은 위 표의 아바타 `background` 축약 규칙이다. 기존 주석이 의도한 불투명 아바타 바탕은 낮은 우선순위 때문에 적용되지 않는다.

다음 값은 화면에 그려진 아바타 면의 픽셀과 계산된 글자색을 사용한 대비 표본이다. 측정은 CSS의 원래 블러·색·배치를 유지한 기본 화면에서 수행했다. 390px에서는 메뉴 버튼으로 서랍을 열고 위치가 수렴한 뒤 측정했다. Dark와 Cinematic의 문제는 두 폭에서 동일하게 보였으며 Glass도 기존 코드 주석의 4.5:1 목표 아래였다.

| 테마 | 1440×950 | 390×844 |
| --- | ---: | ---: |
| light | 9.88:1 | 9.88:1 |
| dark | 1.11:1 | 1.11:1 |
| padiem-glass | 3.53:1 | 2.47:1 |
| cinematic | 1.24:1 | 1.26:1 |
| padiem-home | 10.98:1 | 10.95:1 |

계획 단계에서 기준 화면 20개를 캡처했고 공식 도구 대조쌍 1개의 원시·보정 픽셀 차이는 0이었다. 첫 묶음의 비교는 #9460과 #9462를 포함한 구조 기준값을 사용한다.

[기준 화면 캡처](baseline-avatar-contrast.png) · [구조 기준값](structure_baseline.json)
