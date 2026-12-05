# #7811 C3 · `padiem-themes.css` 해체 계획

기준 `main`은 `ddbdfdd4b133c80a3e7ab819de25de181bdee7b9`이다. 선언별 절차와 기존 토큰 단언 이동, 배치 분류, 대화 상태 검증을 재사용한다. [#7811 C3](https://github.com/skerishKang/ai-revenue-lab/issues/7811) [#9448](https://github.com/skerishKang/ai-revenue-lab/pull/9448) [#9454](https://github.com/skerishKang/ai-revenue-lab/pull/9454)

## 범위와 감사 결과

`chat_structure_audit.py`의 `parse_css`와 `--list colors`, `--list important` 기준으로 규칙 87개, 테마 규칙 85개, `data-theme` 참조 140개, 선언 230개다. 색 리터럴을 포함한 선언은 53개이며 한 선언 안의 여러 색을 각각 세면 67곳이다. `!important`는 2개다. 주석을 빼고 계산했다. 설정·모달을 직접 지정하는 선언은 0개다. 바탕색 상속을 확인할 수 있도록 해당 화면도 픽셀 비교에 포함한다.

열린 PR 중 `padiem-tokens.css`의 `:root`에서 사이드바 토큰 지문 주석을 바꾸는 PR이 하나 있었다. 답변 준비 배지는 `light`와 `padiem-home` 블록을 사용한다. `padiem-themes.css`와 배지 부품 시트를 수정하는 열린 PR은 조회 시점에 없었다. [#9464](https://github.com/skerishKang/ai-revenue-lab/pull/9464)

PR 준비 중에는 C6 설정 작업이 `padiem-tokens.css`의 Glass 설정 역할과 흰색 베일 시험의 설정 단언을 편집하고 있음을 확인했다. 배지가 쓰는 테마 블록과 해당 시험의 배지 단언은 수정 구간이 구분된다. [#9470](https://github.com/skerishKang/ai-revenue-lab/pull/9470)

| 분류 | 선언 | 처리 |
| --- | ---: | --- |
| (a) 칠 | 172 | 색·배경·테두리·그림자를 역할 토큰으로 옮긴다. 테두리 축약의 폭·스타일을 보존한다. |
| (b) 공용 부품의 형상·효과 | 45 | 글자 간격·굵기, 흐림·불투명도, 색 모드 등을 같은 역할로 표현한다. 모든 테마에 적용되는 작은 화면 상단 바 규칙은 동일한 미디어 조건으로 부품 시트에 옮긴다. |
| (c) 테마 전용 배치 | 3 | Light에서 장식 상자 숨김 2개와 Home 격자 간격 1개다. 해당 테마의 승인된 배치 파일과 범위가 맞는 경우 그곳으로 이동한다. 현재 Light/Home용으로 승인된 배치 파일이 없어 5차에서 이동 여부를 결정한다. 새 허용 항목 없이 동일한 공용 장식 역할로 표현할 수 있는지도 계산값으로 확인한다. |
| (d) 가려진 선언 | 10 | 더 강한 적용 규칙과 선언 제거 전후 계산값이 확인된 삭제 후보다. 쉼표로 묶인 선택자 전체와 상태·폭을 확인한 뒤 해당 PR에서 삭제한다. |

빈 `:root` 규칙 1개는 선언 0개의 별도 삭제 후보다. `#77`, `#81`, `#83`은 앞쪽에 같은 토큰을 읽는 선언이 있어도 Chat에서 빼면 색·그림자 또는 배경이 바뀐다. 메시지는 `padiem-editorial.css`, 입력창은 `padiem-rich.css`의 Chat 상태 규칙이 대신 적용된다. 이 선언들은 부품 시트에 흡수할 때까지 (a)에 둔다.

### 적용 우선순위와 삭제 후보 증거

| 대상 | 이기는 데 필요한 상대 | 계산된 글자색, 원래 값 → 우선순위만 낮춘 값 |
| --- | --- | --- |
| `#9` Light `.sidebar .history-empty` | `padiem-cinematic-workspace.css`의 `.history-empty` 그룹 `color: var(--ws-control-muted-text) !important` | `rgb(25, 25, 29)` → `rgba(255, 255, 255, 0.52)` |
| `#84` Light/Home 응답 하위 요소 그룹 | 같은 시트의 `html:not([data-glass-mode]) .answer-action` 및 `.reference-note`의 같은 `!important` | 두 노드 모두 Light `rgb(30, 30, 34)`, Home `rgb(30, 42, 58)` → `rgba(255, 255, 255, 0.52)`. `.rich-response-paragraph` 계산값은 동일했다. |

`--overrides`를 마지막 복합 선택자와 속성으로 실행했다. `:is()` 안의 쉼표와 `border-color` 축약은 검색만으로 판정할 수 없어 로드된 CSSOM과 계산값을 함께 확인했다. Chromium에서 실제 템플릿에 대표 응답 노드를 넣고 `!important`만 낮췄다. 두 선언은 해당 부품의 기존 상대 규칙을 정리하는 차례까지 유지한다.

(d)는 Dark의 공용 규칙을 속성별로 제거하고 같은 요소의 값을 다시 읽어 확인했다. `padiem-dark-contrast.css`의 범위는 실제 요소가 들어 있는 `.app-shell`로, 여기에 더 구체적인 선택자를 적용한다. 작은 화면 상단 바 일부는 `interaction-polish.css`에서 이어서 적용한다. 아래 값은 데스크톱 Chat 캡처의 대표 계산값이며, 후보마다 Chat/Claw × 두 폭에서 제거 전과 후가 같았다.

| 대상 규칙 | 속성 | 제거 전 = 제거 후 |
| --- | --- | --- |
| #26 | `background` | `rgb(16, 27, 38) none repeat scroll 0% 0% / auto padding-box border-box` |
| #29 | `color` | `rgb(237, 244, 250)` |
| #30 | `background` | `rgb(20, 30, 40) none repeat scroll 0% 0% / auto padding-box border-box` |
| #30 | `border-bottom-color` | `rgb(53, 78, 98)` |
| #31 | `border-color` | `rgb(67, 93, 114)` |
| #31 | `color` | `rgb(237, 246, 254)` |
| #32 | `color` | `rgb(189, 205, 218)` |
| #34 | `color` | `rgb(240, 246, 251)` |
| #37 | `border-color` | `rgb(67, 93, 114)` |
| #37 | `color` | `rgb(237, 246, 254)` |

### PR 순서

6개 몫이다. 각 PR은 원본 덮어쓰기 시트 하나에서 해당 부품의 선언을 처리하고 필요한 소비 부품과 토큰 시트만 같이 바꾼다. 표의 예산은 원본에서 다룰 선언 수다. 바탕 변경과 분기로 범위가 60선을 넘으면 검토 전에 같은 부품 단위로 나눈다. 첫 PR은 배지 한 부품을 끝까지 검증한다.

| 순번 | 부품 | 규칙 / 선언 | 주요 위험과 확인 |
| ---: | --- | ---: | --- |
| 1 | 답변 준비 배지 | 2 / 6 | 공용 `.demo-label`의 색·배경·테두리만 변경. Chat과 Claw 일반 대화에서 검증 |
| 2 | 메시지·첨부 결과 | 16 / 47 | 말풍선·응답 본문·카드·메타와 대화 전용 아바타. `#84`를 낮추기 전에 접근성 글자색의 소유를 정리 |
| 3 | 첫 화면·스타터 | 18 / 45 | 이미 옮긴 스타터 역할을 재사용. 기본·호버·비활성 및 첫 화면 제목과 설명을 검증 |
| 4 | 상단 바·공용 마크 | 15 / 49 | 620·640·920px 주변과 두 기본 폭에서 확인. `.brand-mark` 분기와 마크 공유 규칙은 C4 소유 경계를 확인 |
| 5 | 바탕·입력창 | 23 / 36 | 배경·장식·브라우저 색 모드와 입력창 상태를 비교. 입력창에 이미 있는 역할과 나머지 실제 계산값을 대조 |
| 6 | 사이드바 인수인계 | 13 / 47 | C4가 사이드바 소유를 확정한 뒤 한 번에 인수. `#9`와 `#59`의 접근성 색이 메뉴 밖으로 퍼지지 않는지 검증 |

사이드바 묶음은 C4 인수인계다. `#59`의 `--ws-control-muted-text`는 사이드바 하위에서만 해석되므로 소비 범위를 보존한다. `sidebar-*`, `history.css`, `styles.css`, 관리자·단독 페이지 시트는 이 범위에서 편집하지 않는다. C4가 사이드바를 인수하고 마지막 유효 규칙까지 없어진 시점에 빈 파일과 `index.html`의 해당 링크를 함께 제거한다.

### 첫 PR의 계산값과 시험

배지에서 옮기는 값은 배경색·테두리 색·글자색이다. 테마 값을 기존 팔레트 역할로 연결할 수 있는 Light와 Home에만 새 배지 역할을 선언한다. 바탕인 `padiem-editorial.css`의 Chat/Claw 공용 선택자에서 쓰고 그 선언의 기존 값을 fallback으로 둔다. 어떤 부품과 상태에서도 역할의 의미가 달라지면 작업을 중지한다.

| 테마 | 배경색 | 테두리 색 | 글자색 |
| --- | --- | --- | --- |
| `light` | `rgb(239, 237, 255)` | `rgb(227, 227, 233)` | `rgb(111, 112, 121)` |
| `dark` | `rgba(255, 255, 255, 0.05)` | `rgba(255, 255, 255, 0.1)` | `rgba(255, 255, 255, 0.54)` |
| `padiem-glass` | `rgba(72, 84, 94, 0.08)` | `rgba(54, 68, 79, 0.1)` | `rgb(120, 131, 140)` |
| `cinematic` | `rgba(255, 255, 255, 0.05)` | `rgba(255, 255, 255, 0.1)` | `rgba(255, 255, 255, 0.54)` |
| `padiem-home` | `rgba(255, 255, 255, 0.62)` | `rgba(26, 34, 48, 0.1)` | `rgb(90, 101, 120)` |

기준판 Glass의 데스크톱 배지는 글자 크기 `11px`이며, 글자색 `#78838c`와 글자 주변 합성 배경 `#e1e5e7`의 대비는 `3.05:1`이다. 별도 대비 검토용으로 기준판 배지만 저장했다. [Glass 배지 캡처](glass-baseline-badge.png)

위는 소스 변경 전 계산값이다. 두 폭과 Chat/Claw 일반 대화 모두에서 배지가 보이는지 확인했다. 픽셀 비교는 도구 기본 조합의 `conversation`에 `force=("chat", None)`을 주고, `#padiem-claw`에 `force=("claw", None)`과 `data-view="general"`을 주는 대화 화면을 더한다. 두 화면에 도구의 `messages` 템플릿 4통을 채우고 `#emptyState`를 숨긴다. 캡처마다 해당 상태와 배지 표시를 검증한다. 5테마 × 15화면 × 2폭을 같은 조건으로 찍어 원본 픽셀 차이 0을 요구한다. 같은 소스로 찍은 대조쌍은 0, 새 배경 역할 1개를 바꾼 대조는 0보다 커야 한다. 새 토큰 값, 범위, 소비 선언을 소스 시험으로 고정하고 구조 래칫과 파일 크기, tier 가드를 확인한다.

## 규칙별 분류

번호는 기준 시트에서 감사 파서가 읽은 순서다. `L`은 Light, `D`는 Dark, `C`는 Cinematic, `H`는 Padiem Home이다. `[대화]`는 Chat/Claw 공용 앱 상태, `[Chat]`은 Chat 상태다. 한 규칙의 속성은 서로 다른 분류에 속할 수 있다.

### 1. 답변 준비 배지

| 번호 | 대상 | (a) | (b) | (c) | (d) |
| ---: | --- | --- | --- | --- | --- |
| 14 | `L [대화] .demo-label` | `background` · `border-color` · `color` | — | — | — |
| 80 | `H [대화] .demo-label` | `background` · `border-color` · `color` | — | — | — |

### 2. 메시지·첨부 결과

| 번호 | 대상 | (a) | (b) | (c) | (d) |
| ---: | --- | --- | --- | --- | --- |
| 12 | `L [Chat] .message-bubble` | `background` · `color` · `border-color` · `box-shadow` | `backdrop-filter` | — | — |
| 13 | `L [Chat] .assistant-avatar` | `background` · `color` · `box-shadow` | `border` | — | — |
| 23 | `L .message-bubble` | `background` · `color` · `border-color` | — | — | — |
| 24 | `L .source-card, L .rich-block, L .output-card` | `background` · `border-color` · `color` | — | — | — |
| 37 | `D .message-bubble` | `background` · `box-shadow` | `backdrop-filter` | — | `color` · `border-color` |
| 50 | `C .message-bubble` | `background` · `color` · `border-color` · `box-shadow` | `backdrop-filter` | — | — |
| 72 | `H .message-bubble` | `background` · `color` · `border-color` · `box-shadow` | — | — | — |
| 73 | `:is(L,H) .assistant-content` | `color` | — | — | — |
| 74 | `H .assistant-meta` | `color` | — | — | — |
| 77 | `H [Chat] .message-bubble` | `background` · `color` · `border-color` · `box-shadow` | — | — | — |
| 78 | `H [Chat] .assistant-avatar` | `background` · `border` · `color` · `box-shadow` | — | — | — |
| 79 | `:is(L,H) [Chat] .assistant-meta` | `color` | — | — | — |
| 81 | `:is(L,H) [Chat] .assistant-content` | `color` | — | — | — |
| 82 | `:is(L,H) [Chat] .assistant-message::before` | `background` | — | — | — |
| 84 | L/H · 대화 응답 하위 요소 7개와 `.answer-action`, `.reference-note` | `color !important` | — | — | — |
| 86 | `H .source-card, H .rich-block, H .output-card` | `background` · `border-color` · `color` | `backdrop-filter` | — | — |

### 3. 첫 화면·스타터

| 번호 | 대상 | (a) | (b) | (c) | (d) |
| ---: | --- | --- | --- | --- | --- |
| 17 | `L .starter` | `border` · `border-color` · `color` · `background` · `box-shadow` | `backdrop-filter` | — | — |
| 18 | `L .starter:hover` | `border-color` · `box-shadow` | — | — | — |
| 19 | `L .starter-icon` | `color` · `background` · `border` | — | — | — |
| 20 | `L .empty-state h1` | `color` · `text-shadow` | `letter-spacing` | — | — |
| 32 | `D .eyebrow` | — | — | — | `color` |
| 33 | `D .preview-dot` | `background` · `box-shadow` | — | — | — |
| 34 | `D .empty-state h1` | `text-shadow` | — | — | `color` |
| 35 | `D .starter` | `background` · `box-shadow` | `backdrop-filter` | — | — |
| 36 | `D .starter:not(:disabled):hover` | `border-color` · `box-shadow` | — | — | — |
| 47 | `C .eyebrow` | `color` | — | — | — |
| 48 | `C .preview-dot` | `box-shadow` | — | — | — |
| 49 | `C .empty-state h1` | `color` · `text-shadow` | `letter-spacing` | — | — |
| 66 | `:is(L,H) .eyebrow` | `color` | `letter-spacing` | — | — |
| 67 | `:is(L,D,C,H) .eyebrow::before` | `background` · `box-shadow` | — | — | — |
| 68 | `H .empty-state h1` | `color` · `text-shadow` | — | — | — |
| 69 | `:is(L,D,C,H) .empty-copy` | `color` | — | — | — |
| 70 | `H .starter` | `background` · `border` · `border-top` · `color` · `box-shadow` | `backdrop-filter` | — | — |
| 71 | `H .starter-icon` | `background` · `border` · `color` | — | — | — |

### 4. 상단 바·공용 마크

| 번호 | 대상 | (a) | (b) | (c) | (d) |
| ---: | --- | --- | --- | --- | --- |
| 5 | `L .brand-mark, L .assistant-avatar` | `background` · `box-shadow` | `border` | — | — |
| 7 | `L .topbar` | `background` · `border-bottom` | `backdrop-filter` | — | — |
| 8 | `L .model-pill, L .login-button` | `background` · `border` · `color` | — | — | — |
| 27 | `D .brand-mark, D .assistant-avatar` | `background` · `border-color` · `box-shadow` | `backdrop-filter` | — | — |
| 28 | `:is(L,D) :is(.brand-mark,.assistant-avatar)::after` | — | `display` | — | — |
| 30 | `D .topbar` | `box-shadow` | `backdrop-filter` | — | `background` · `border-bottom-color` |
| 31 | `D .model-pill, D .login-button` | `background` · `box-shadow` | `backdrop-filter` | — | `border-color` · `color` |
| 43 | `C .brand-mark, C .assistant-avatar` | `background` · `border-color` · `box-shadow` | — | — | — |
| 45 | `C .topbar` | `background` · `border-bottom-color` · `box-shadow` | — | — | — |
| 46 | `C .model-pill, C .login-button` | `background` · `border-color` · `color` | `backdrop-filter` | — | — |
| 61 | `H .brand-mark, H .assistant-avatar` | `background` · `border` · `color` · `box-shadow` | — | — | — |
| 62 | `H .brand-mark::after, H .assistant-avatar::after` | `background` | — | — | — |
| 64 | `H .topbar` | `background` · `border-bottom` · `box-shadow` | `backdrop-filter` | — | — |
| 65 | `H .model-pill, H .login-button` | `background` · `border-color` · `color` | — | — | — |
| 87 | `@media (max-width: 640px)` · `.topbar` | — | `flex-wrap` · `gap` · `min-height` · `padding-block` | — | — |

### 5. 바탕·입력창

| 번호 | 대상 | (a) | (b) | (c) | (d) |
| ---: | --- | --- | --- | --- | --- |
| 1 | `:root` | — | — | — | 빈 규칙 |
| 2 | `L body::before, L body::after` | — | — | `display` | — |
| 3 | `L .app-shell::before` | — | — | `display` | — |
| 10 | `L .composer` | `background` · `border` · `box-shadow` | — | — | — |
| 11 | `L .composer-wrap` | `background` | — | — | — |
| 15 | `L [Chat] .composer` | `background` | `backdrop-filter` | — | — |
| 22 | `L .composer textarea::placeholder` | `color` | — | — | — |
| 25 | `D .app-shell::before` | `background` · `box-shadow` | `opacity` | — | — |
| 38 | `D .composer` | — | `backdrop-filter` | — | — |
| 39 | `:is(D,C)` | — | `color-scheme` | — | — |
| 40 | `C .app-shell::before` | `background` · `box-shadow` | `opacity` | — | — |
| 51 | `C .composer` | — | `backdrop-filter` | — | — |
| 52 | `:is(L,H)` | — | `color-scheme` | — | — |
| 53 | `:is(L,D,C,H) body` | `background` | — | — | — |
| 54 | `:is(L,D,H) body` | `color` | — | — | — |
| 55 | `:is(D,C,H) body::before` | `background` · `box-shadow` | — | — | — |
| 56 | `:is(D,C,H) body::after` | — | `opacity` | — | — |
| 57 | `H body::after` | `background-image` | — | `background-size` | — |
| 58 | `H .app-shell::before` | `background` | `opacity` | — | — |
| 75 | `H .composer` | `background` · `border-color` · `border-top` · `box-shadow` | `backdrop-filter` | — | — |
| 76 | `H .composer-wrap` | `background` | — | — | — |
| 83 | `H [Chat] .composer` | `background` | — | — | — |
| 85 | `H .composer textarea::placeholder` | `color` | — | — | — |

### 6. 사이드바 인수인계

| 번호 | 대상 | (a) | (b) | (c) | (d) |
| ---: | --- | --- | --- | --- | --- |
| 4 | `L .brand` | `color` | `letter-spacing` · `font-weight` | — | — |
| 6 | `L .new-chat` | `background` · `border` · `color` · `box-shadow` | — | — | — |
| 9 | `L .sidebar .history-empty` | `color !important` | — | — | — |
| 16 | `L .sidebar` | `background` · `border-right` · `border-right-color` · `box-shadow` | `backdrop-filter` | — | — |
| 21 | `L .sidebar-footer` | `border-top` | — | — | — |
| 26 | `D .sidebar` | `border-right` · `box-shadow` | `backdrop-filter` | — | `background` |
| 29 | `D .new-chat` | `background` · `border-color` · `box-shadow` | `backdrop-filter` | — | `color` |
| 41 | `C .sidebar` | `background` · `border-right-color` · `box-shadow` | — | — | — |
| 42 | `:is(D,C) .brand` | `color` | `letter-spacing` · `white-space` | — | — |
| 44 | `C .new-chat` | `background` · `border-color` · `color` | `backdrop-filter` | — | — |
| 59 | `H .sidebar` | `background` · `border-right` · `border-top` · `box-shadow` · `--ws-control-muted-text` | `backdrop-filter` | — | — |
| 60 | `H .brand` | `color` | `letter-spacing` · `font-weight` | — | — |
| 63 | `H .new-chat` | `background` · `border-color` · `color` · `box-shadow` | `backdrop-filter` | — | — |
