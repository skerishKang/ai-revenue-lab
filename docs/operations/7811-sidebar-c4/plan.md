# #7811 C4 사이드바 통합 계획

## 작업 범위

| 항목 | 기준 |
| --- | --- |
| 저장소 · 기준 리비전 | `ai-revenue-lab` · `a28e479f3d26c4aa57efbec8cfe4fef957e53eeb` |
| 작업 브랜치 | `refactor/7811-c4-sidebar-261205` |
| 작업 유형 | CSS 구조 정리. 새 화면 설계 없음 |
| 첫 묶음 허용 경로 | `apps/padiem-chat/static/{index.html,sidebar-history-scroll.css,sidebar-util-expanded-scroll.css,sidebar.css}`, React의 `src/styles/operational.css`, 관련 로더·회귀 가드의 시트 참조, 이 계획과 검증 증거 |
| 제외 | `styles.css`, 관리자·단독 페이지 시트, 서버·JS 동작·운영 배포, 두 번째 구현 |
| 수락 조건 | 한 시트에서 최대 60개 선언 처리. 다섯 테마 두 폭의 해당 화면에서 원시·보정 픽셀 차이 각각 0, 대조쌍 0, 변경 규칙 변조 검출, 구조 래칫과 관련 시험·CI 통과 후 Ready |
| 실행 상태 | 기준 화면 대비 결함을 재현해 CSS 구현을 보류했다. |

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

| 선택자 | 속성 | 앞 값 → 승자 | 승리 이유 |
| --- | --- | --- | --- |

| `html body .app-shell .sidebar .history-actions > .history-more` | `background` | sidebar-unified.css:143 `transparent` → sidebar-history-scroll.css:112 `transparent` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .history-actions > .history-more` | `border` | sidebar-unified.css:141 `0` → sidebar-history-scroll.css:114 `0` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .history-actions > .history-more` | `box-shadow` | sidebar-unified.css:144 `none` → sidebar-history-scroll.css:115 `none` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `display` | sidebar-unified.css:132 `block` → sidebar-section-polish.css:145 `block` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `flex` | sidebar-unified.css:133 `0 0 19px` → sidebar-section-polish.css:146 `0 0 19px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `height` | sidebar-unified.css:131 `19px` → sidebar-section-polish.css:148 `19px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .project-row > .project-manage svg` | `width` | sidebar-unified.css:130 `19px` → sidebar-section-polish.css:147 `19px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .project-row > .project-manage` | `display` | sidebar-unified.css:126 `grid` → sidebar-section-polish.css:138 `flex !important` | !important |
| `html body .app-shell .sidebar .project-row > .project-manage` | `font-size` | sidebar-unified.css:125 `0` → sidebar-section-polish.css:142 `0` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar .sidebar-bottom` | `bottom` | sidebar-utility.css:609 `0` → sidebar-history-scroll.css:71 `auto` | 921px 이상 뒤 시트. 모바일은 앞 선언 |
| `html body .app-shell .sidebar .sidebar-bottom` | `position` | sidebar-utility.css:608 `sticky` → sidebar-history-scroll.css:70 `static` | 921px 이상 뒤 시트. 모바일은 앞 선언 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `flex` | sidebar-unified.css:91 `1 1 0` → sidebar-section-polish.css:123 `1 1 0` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `height` | sidebar-unified.css:94 `44px` → sidebar-section-polish.css:124 `44px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `min-height` | sidebar-unified.css:95 `44px` → sidebar-section-polish.css:125 `44px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item)` | `padding` | sidebar-unified.css:96 `0 10px` → sidebar-section-polish.css:126 `0 10px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `background` | sidebar-section-polish.css:18 `transparent` · sidebar-section-polish.css:114 `transparent` → sidebar-history-scroll.css:112 `transparent` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `background-color` | sidebar-section-polish.css:19 `transparent` · sidebar-section-polish.css:115 `transparent` → sidebar-history-scroll.css:113 `transparent` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `border` | sidebar-history-scroll.css:114 `0` → sidebar-section-polish.css:116 `0 !important` | !important |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-item, .history-item, .project-manage, .history-actions)` | `box-shadow` | sidebar-section-polish.css:21 `none` · sidebar-section-polish.css:118 `none` → sidebar-history-scroll.css:115 `none` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `border-radius` | sidebar-unified.css:119 `0 10px 10px 0` → sidebar-section-polish.css:135 `0 10px 10px 0` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `color` | sidebar-unified.css:122 `inherit` → sidebar-section-polish.css:171 `inherit` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `flex` | sidebar-unified.css:111 `0 0 44px` → sidebar-section-polish.css:129 `0 0 44px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `height` | sidebar-unified.css:113 `44px` → sidebar-section-polish.css:132 `44px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `min-height` | sidebar-unified.css:115 `44px` → sidebar-section-polish.css:133 `44px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `min-width` | sidebar-unified.css:114 `44px` → sidebar-section-polish.css:130 `44px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `padding` | sidebar-unified.css:116 `0` → sidebar-section-polish.css:134 `0` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row) > :is(.project-manage, .history-actions)` | `width` | sidebar-unified.css:112 `44px` → sidebar-section-polish.css:131 `44px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `align-items` | sidebar-unified.css:73 `center` → sidebar-section-polish.css:101 `center` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `background` | sidebar-unified.css:80 `var(--sidebar-unified-row-wash)` → sidebar-section-polish.css:105 `var(--sidebar-section-polish-row-bg)` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `border` | sidebar-unified.css:78 `1px solid transparent` → sidebar-section-polish.css:106 `1px solid var(--line)` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `border-radius` | sidebar-unified.css:79 `var(--radius-sm)` → sidebar-section-polish.css:107 `11px` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `display` | sidebar-unified.css:72 `flex` → sidebar-section-polish.css:100 `flex` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `gap` | sidebar-unified.css:74 `0` → sidebar-section-polish.css:102 `0` | 같은 구체도의 뒤 시트 |
| `html body .app-shell .sidebar :is(.project-row, .history-row)` | `min-height` | sidebar-unified.css:77 `44px` → sidebar-section-polish.css:103 `46px` | 같은 구체도의 뒤 시트 |
| `html:not([data-glass-mode]) body .app-shell .sidebar .project-row:has(.project-item[aria-current="true"])` | `background` | sidebar-section-polish.css:13 `var(--sidebar-section-polish-row-current-bg)` → sidebar-history-scroll.css:106 `var(--sidebar-history-scroll-row-active-bg)` | 같은 구체도의 뒤 시트 |
| `html:not([data-glass-mode]) body .app-shell .sidebar :is(.project-row, .history-row)` | `background` | sidebar-section-polish.css:4 `var(--sidebar-section-polish-row-bg)` → sidebar-history-scroll.css:93 `transparent` | 같은 구체도의 뒤 시트 |
| `html:not([data-glass-mode]) body .app-shell .sidebar :is(.project-row, .history-row)` | `border` | sidebar-section-polish.css:5 `1px solid var(--line)` → sidebar-history-scroll.css:95 `0` | 같은 구체도의 뒤 시트 |

## 최종 시트와 PR 순서

`sidebar-history-scroll.css`와 `sidebar-util-expanded-scroll.css`가 연속된 자리에서 `sidebar.css`를 새 부품 진입점으로 연다. 기존 스크롤 22규칙의 상대 순서와 유틸 펼침 4선언의 조건을 그대로 보존한다. 남은 덮어쓰기는 뒤 시트부터 역순으로 해결한다. 이 위치는 다른 시트를 가로질러 4선언을 이동하는 위험을 없앤다. 초기 확인 범위를 스크롤로 제한하고 계정·접기·프로필 메뉴는 각 원본의 순번에서 검증한다.

각 행의 선언 수는 기준 트리 원본에서 확인한 작업량이다. 실제 diff에서 이전·합침·삭제 및 토큰 정의까지 합쳐 60개를 넘기기 전에 분할한다. 하나의 원본 시트를 대상으로 하며, 받는 시트와 그 참조는 같은 PR에서 맞춘다.

| PR 순번 | 대상 시트 | 원본 선언 | 옮김 · 합침 · 삭제 | 확인할 위험 |
| ---: | --- | ---: | --- | --- |
| 1 | `sidebar-util-expanded-scroll.css` | 4 | 데스크톱 유틸 펼침의 스크롤 예외 4개를 마지막 스크롤 슬롯의 sidebar.css에 배치. 기존 history-scroll 22규칙은 원문 순서를 보존. 두 소비자의 옛 링크·import를 정리. | 짧은 데스크톱에서 네비가 다시 잘리거나 모바일에 예외가 적용되는지 확인 |
| 2 | `sidebar-section-polish.css` | 54 | 행 공통 배경·테두리·내부 셀·프로젝트 톱니를 바탕과 합치고 중복 선언 제거. 행 경계 및 톱니 display 우선순위 해소. | Glass와 비Glass의 행 페인트, active·focus-within, 톱니 구체도 |
| 3 | `sidebar-section-polish.css` | 53 | 섹션 제목·+/접기 표시·닫힘 규칙을 통합. 기존 초점 하한을 accessibility-floor.css로 이관. +의 border·color·background 우선순위 해소. | 줄바꿈, 타깃 크기, aria-expanded, 포커스 링 |
| 4 | `sidebar-section-polish.css` | 22 | 홈 카드는 padiem-first-use.css의 스타터 규칙과 합치고 기록 더보기 셀·Glass 행의 필터를 역할 토큰으로 정리. 비면 링크 제거. | 145px 카드 높이와 모바일, Glass 블러, 더보기 메뉴 열림 |
| 5 | `sidebar-unified.css` | 43 | 새 채팅+검색 복합 셀과 숨김 라벨을 옮겨 기본 선택자와 통합. 하위 셀 box-shadow 우선순위 해소. | 게스트 비활성 검색, 키보드, 공유 테마 시트의 shadow |
| 6 | `sidebar-unified.css` | 57 | 프로젝트·기록 행과 하위 버튼을 합치고 뒤 시트에 중복된 값 제거. 관리 셀 배경 우선순위 해소. | Glass·비Glass 일반/호버/선택 셀, 44px 행동 영역 |
| 7 | `sidebar-unified.css` | 22 | 행 메뉴 앵커·제목·섹션 토글을 합치고 초점 하한을 이관. 비면 링크 제거. | 팝업 위치·z-index·포커스 |
| 8 | `sidebar-utility.css` | 40 | 사이드바 바깥 틀·푸터·도구 버튼·하단 스택을 합침. sticky는 모바일에서 유지. Glass 구분선은 값과 배치 용도를 확인해 이관. | 모바일 하단 고정과 데스크톱 flex 흐름, 전역 사이드 링크 |
| 9 | `sidebar-utility.css` | 45 | 계정 바탕·상태별 표시·640px 규칙을 병합. 뒤 계정 상태의 값을 우선 확인. | pending/guest/expired/signed-in 및 좁은 폭 |
| 10 | `sidebar-utility.css` | 46 | 접기/복원 공통부를 통합. Glass 전용 브랜드·접힌 Chat/Claw의 폭과 여백은 padiem-glass-panel-layout.css에서 배치. 실제 초점 하한 이관. | 920/921px, 접힌 Chat/Claw, 닫기·복원 후 포커스 |
| 11 | `sidebar-utility.css` | 57 | 계정 아바타·게스트 버튼·프로필 펼침 버튼 규칙을 병합. | 표시/숨김, 사진 없는 아바타와 화살표 |
| 12 | `sidebar-utility.css` | 55 | Claw 힌트와 프로필 메뉴 바탕의 크기·배치 병합. 역할 토큰과 초점 하한을 연결. | 화면 경계 메뉴, 호버·포커스, 항목 순서 |
| 13 | `sidebar-utility.css` | 27 | 약관 링크·화살표·Glass 프로필 색을 합침. 테마별 그라디언트·글자·테두리·그림자 토큰의 실제 값 보존. | Glass 로그인/게스트 메뉴 색과 backdrop, 다른 테마의 상속 |
| 14 | `sidebar-utility.css` | 49 | 로그인 계정 메뉴/패널·마지막 아바타/이름 덮어쓰기를 합침. 비면 링크 제거. | 계정 상태 전환, 동적 버튼, 문구의 말줄임 |
| 15 | `history.css` | 38 | 계정 바탕과 최근 대화 행·삭제 동작을 합침. | 가려진 행과 실제 버튼, 반응형 이름 말줄임 |
| 16 | `history.css` | 37 | 대화 검색창과 결과 규칙을 검색 부품 시트로 독립. 같은 순서 슬롯에서 로드. | 검색창 입력/결과/빈 상태 |
| 17 | `history.css` | 39 | 대화상자 바탕·Glass backdrop·제목을 인증 부품 시트로 이관. 프로젝트 backdrop은 프로젝트 부품 소유. 실제 색 토큰화. | 두 대화상자 backdrop과 Glass 패널의 실제 합성색 |
| 18 | `history.css` | 50 | 로그인 버튼과 첫 화면 로그인 안내를 각각 인증·첫 화면 부품의 기존 값과 병합. | 활성/비활성 버튼과 게스트 진입 |
| 19 | `history.css` | 43 | 링크, 로그아웃 복구, 재설정·상태·인계 레이아웃을 인증 부품 시트로 이관. | 포커스·숨김, 비정상 상태 및 안내 본문 |
| 20 | `history.css` | 51 | 인계 코드·구분선·가입 폼을 인증 부품으로 옮김. CSS 원문 시험의 소유 시트 변경. | 폼 입력·포커스·좁은 폭·가입 접힘 |
| 21 | `history.css` | 49 + 키프레임 2 | 스켈레톤·실패/재시도·도구 요청 그룹을 옮김. 세 개의 스켈레톤 우선순위는 실제 행 경쟁 규칙을 정리해 제거. | 스켈레톤 애니메이션과 reduced motion, 오류와 접힌 기록 |
| 22 | `history.css` | 45 | 기록 메뉴 동작·이름 변경 입력·상태를 합침. 기존 초점 하한 보존. | 메뉴와 이름 편집의 focus·invalid·disabled |
| 23 | `history.css` | 29 | 기록 메뉴 열림·삭제의 위치와 시각 규칙을 병합하고 빈 history.css와 두 로더 참조 제거. | 삭제 동작 표시, 마지막 CSS/React 참조와 자산 로드 |
| 24 | `sidebar.css` | ≤60 | 앵커에 남은 투명 페인트·마스크·스크롤바를 역할 토큰으로 통일하고 기존 초점·터치·글자 하한 잔여를 floor 시트로 이관. 여섯 시트 최종 흔적 확인. | 토큰 역할 동일성, 기존 mobile floor·공용 로더와의 우선순위 |

`sidebar.css`에 남길 페인트는 역할 토큰으로 연결한다. 같은 의미와 다섯 테마의 적용값이 맞을 때 기존 토큰을 재사용한다. Glass 접힘 배치나 다른 테마에 존재하지 않는 배치는 기존 테마 전용 배치 시트를 사용한다. 적용 조건이 다른 두 토큰 역할을 같은 이름으로 합쳐야 할 경우 중단한다. `accessibility-floor.css`에는 기존 최소 글자 크기·터치 크기·초점 하한과 적용 이유를 기록한다. `!important`는 해당 하한에 필요한 경우의 기존 의미를 보존하며 행 페인트·스켈레톤·표시를 맞추기 위해 늘리지 않는다. 이번 여섯 시트의 우선순위 10개는 모두 페인트 또는 배치에 해당한다.

## 구조 래칫과 검증

`test_structure_ratchet.py`는 기준 트리에 이미 있는 파일의 규칙 수가 늘면 실패한다. 기존 `sidebar.css`가 생긴 뒤에는 중복 규칙을 실제로 줄여 그 검사를 통과할 수 있는 묶음부터 적용한다. 순수 이동에 필요한 새 규칙이 여전히 막히는 묶음은 선행 검토가 필요하다. 동일 선택자·미디어 문맥·선언의 제공 시트 감소와 수신 시트 증가를 1:1로 증명할 때만 이동으로 인정하는 래칫 개선이 후보이며, 전체 우선순위·색 수치와 미상쇄 규칙 증가는 계속 검사해야 한다. 첫 묶음은 기존 가드와 허용 목록을 사용한다.

PR 1에서 원본 유틸 시트의 1규칙·4선언을 옮긴다. 합침 0, 삭제는 빈 유틸 시트 1개 및 직접 링크 1개다. 수신 스크롤 시트의 22규칙은 같은 로드 위치에서 유지한다. CSS 시트 수는 106→105로 예상한다. 기준 `css_important` 91, `css_themed_important` 16, `css_color_literals_unthemed` 4와 CSS 규칙 수 4,396은 그대로일 것으로 예상한다.

PR 1 검증은 공식 픽셀 조합과 강제 상태 조합을 사용한다. 데스크톱 사이드바 열림·접힘, 26개 기록이 있는 목록, 유틸을 연 네비, 마지막 유틸 항목까지 스크롤, 모바일 서랍 열림을 확인한다. 원시·보정 픽셀 차이 0과 상태 표식을 각각 확인한다. 대조쌍에서는 같은 리비전을 다시 캡처한다. 변조는 대상 규칙의 `max-height: none`을 인메모리 응답에서 `52px`로 바꾸고 데스크톱 유틸 화면에서 차이를 검출한다.

영향받는 CSS 계약의 시트 참조를 교체하고 단언을 유지한다. #9420 스크롤 브라우저 시험, 구조 감사·래칫, R5/R6와 테스트 파일 크기 가드, tier 가드 및 React 번들 검사를 실행한다. 실제 변경은 Ready 전 정확한 HEAD의 관련 CI를 확인한다.

## 구현 보류 증거

별도 대비 수리가 필요한 현재 화면을 먼저 발견했다. 합성 로그인 상태에서 사진이 없는 계정의 이니셜이 Dark와 Cinematic 배경에 묻힌다. 유틸 스크롤 규칙이 활성화되기 전의 기본 화면에서도 재현된다. 원인은 위 표의 아바타 `background` 축약 규칙이다. 기존 주석이 의도한 불투명 아바타 바탕은 낮은 우선순위 때문에 적용되지 않는다.

다음 값은 화면에 그려진 아바타 면의 픽셀과 계산된 글자색을 사용한 대비 표본이다. 측정은 CSS의 원래 블러·색·배치를 유지한 기본 화면에서 수행했다. 390px에서는 메뉴 버튼으로 서랍을 열고 위치가 수렴한 뒤 측정했다. Dark와 Cinematic의 문제는 두 폭에서 동일하게 보였으며 Glass도 기존 코드 주석의 4.5:1 목표 아래였다.

| 테마 | 1440×950 | 390×844 |
| --- | ---: | ---: |
| light | 9.88:1 | 9.88:1 |
| dark | 1.11:1 | 1.11:1 |
| padiem-glass | 3.53:1 | 2.47:1 |
| cinematic | 1.24:1 | 1.26:1 |
| padiem-home | 10.98:1 | 10.95:1 |

제품 CSS 변경은 0건이다. 기준 화면 20개를 캡처했고, 공식 도구 제어쌍 1개는 원시·보정 픽셀 모두 0이었다. 구현 전후 비교, 변조, 변경 검증과 PR CI는 실행 전 상태다. 별도 대비 수리 이후 새 `main`에서 이 계획의 기준을 갱신한다.

[기준 화면 캡처](baseline-avatar-contrast.png) · [구조 기준값](structure_baseline.json)
