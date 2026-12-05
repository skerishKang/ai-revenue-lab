# #7811 C6 1차 · 설정 화면 시트 정리

## 범위와 분할

감사 도구가 `padiem-settings.css`에서 세는 대상 선언은 62개다(테마 선언 62, 색 리터럴 34, `!important` 4. 색 리터럴은 모두 테마 규칙 안에 있다). PR 상한 60개를 넘으므로 목록 순서대로 앞 52개만 이번에 처리했다. 뒤에 남은 10개(glass `.settings-action` 4개, glass `.settings-panel` 6개)는 다음 몫으로 남겼다.

## 처리 분류

| 분류 | 선언 수 | 내용 |
|---|---:|---|
| 토큰으로 옮김 | 10 | glass 대화상자 딤, 선택 칸 잉크, 변형 라벨 잉크·칸 테두리·칸 바탕, 네 테마의 비선택 칸 잉크 |
| 삭제 | 32 | 실제로 칠해지지 않던 16개 테마 규칙(선택 칸 5, 비선택 칸 4, glass 변형·판 테두리 7) |
| 배치로 남김 | 20 | glass 전용 여백·격자·크기 등 테마 배치 값. 별도 테마 배치 시트 이관 몫으로 남겼다. |

`!important` 4개는 모두 이 시트에서 사라졌다. 숨은 조작 2개는 `[hidden]` 기본 규칙이 이미 같은 값을 주므로 규칙 자체를 지웠고, 비선택 칸 색 2개는 이기는 쪽 규칙의 값을 역할 토큰으로 바꾼 뒤 덮개 규칙을 지워 뗐다.

## 이기는 규칙 확인

- 비선택 칸: `html[data-theme="…"] .theme-option:not([aria-pressed="true"])`는 특이성 (0,3,0)으로 `#settingsDialog .settings-choice` (1,1,0)에 지고 있었다. 두 `!important`가 그 차이를 메우고 있었다.바탕 규칙의 `color`를 `--c3-small-copy-ink`로 바꿔 다섯 테마에서 같은 값이 칠해지게 한 뒤 네 테마 덮개를 지웠다.
- 선택 칸: `#settingsDialog .settings-choice[aria-pressed="true"]`가 모든 테마에서 실제로 칠한다. theme별 선택 칸 덮개는 모두 죽은 값이었다. 규칙을 지우고 이 규칙이 읽는 `--accent-soft`·`--accent-strong`의 dark/cinematic 값을 시험으로 고정했다.
- glass 변형 칸: 같은 ID 특이성 규칙이 배경·테두리·선택 상태를 모두 이기고 있었다. 배치·크기 선언은 화면에 영향을 주지 않는 범위에서 남겼다.

## 토큰

다섯 역할 토큰을 glass 블록에만 새로 정의했다. 값은 치환 전 리터럴 그대로다.

| 토큰 | glass 값 | 쓰는 곳 |
|---|---|---:|
| `--settings-glass-dialog-dim` | `rgba(22, 30, 38, .32)` | 1 |
| `--settings-glass-choice-ink` | `#24313b` | 2 |
| `--settings-glass-variant-label-ink` | `#53606c` | 1 |
| `--settings-glass-variant-option-edge` | `rgba(29, 39, 48, .14)` | 1 |
| `--settings-glass-variant-option-surface` | `rgba(255,255,255,.54)` | 1 |

기존 토큰 재사용: `--c3-small-copy-ink`는 light `#565e69`, dark `rgba(255, 255, 255, .72)`, cinematic `rgba(255, 255, 255, .72)`, padiem-home `#4e5968`, glass `#394955`로 다섯 테마에서 이번에 옮긴 값과 정확히 같다. 설정 시트에서 새로 읽는 곳은 1개다. 테마마다 다른 뜻을 갖는 토큰은 없다.

## 시험 단언 이동

네 개 시험 파일의 단언이 지워진 규칙의 글자를 읽고 있었다. `test_padiem_dark_cinematic_distinction.py`는 실제로 칠하는 규칙이 토큰을 읽는지와 두 테마 블록의 값이 치환 전 실제 칠 값(`rgba(159,192,221,.08)`/`#d1ebfb`, `rgba(136,201,255,.10)`/`#d7ebfa`)과 같은지를 검사하도록 옮겼다. `test_261118_deep_ink_tokens_7187.py`, `test_261118_mist_veil_tokens_7187.py`, `test_261118_white_veil_tokens_7187.py`는 사라진 소비처 대신 토큰의 원래 값이 `:root`에 그대로 있고 어떤 테마 블록도 덮지 않는지, 실제로 칠하는 규칙이 각 테마의 정확한 값을 읽는지를 검사하도록 옮겼다. 기대값을 약하게 만들지 않았고 허용 목록도 늘리지 않았다. 관련 시험과 구조 래칫·파일 크기·tier 가드를 한 번에 돌려 285개가 통과했다.

## 경계

화면 모양을 바꾸지 않는다. `styles.css`, 관리자·단독 페이지 시트, 사이드바 시트, `padiem-themes.css`는 건드리지 않았다. 새 `!important`를 붙이지 않았다. UTF-8로 저장했고 따옴표 안의 깨진 문자가 없다. 임계값·허용 목록 변경 없음.
