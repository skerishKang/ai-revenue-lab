# 화면 보기와 조작을 PC 도우미가 직접 하는 부품

2026-12-24. 큰 그림은 `PADIEM_PC_HELPER_DIRECT_9124.md`에 있다. 이 문서는 도우미 쪽 부품과 주고받는 형식, 그리고 5절에 큐·Chat과 이은 길을 적는다. 기본은 꺼짐이다.

## 1. 동작 표

서버가 지금 보낼 수 있는 화면 동작은 네 개다(`oracle_mesh_contract._DESKTOP_OPS`). 끌기, 스크롤, 오른쪽 누르기, 두 번 누르기는 지금도 없으므로 만들지 않았다.

| 동작 | 지금 서버가 보내는 글 | 도우미가 받는 값 (`v`는 1) | 한계 | 성공 결과 |
| --- | --- | --- | --- | --- |
| 화면 찍기 `capture` | `desktop:capture` | `op` | 값 없음 | `captured` + JPEG 한 장 |
| 누르기 `click` | `desktop:click\nx,y` | `op`, `x`, `y`, `screen` | 좌표는 정수 0~65535, 모니터가 있는 자리만. 왼쪽 단추 한 번 | `acted` |
| 글쓰기 `type` | `desktop:type\n#길이:해시 앞자리:참조` | `op`, `chars`, `sha256` + 작업 옆 칸 `desktop_text` | 1~20,000자. 탭과 줄바꿈 말고 다른 제어 문자는 거절 | `acted` |
| 키 조합 `keys` | `desktop:keys\nctrl+s` | `op`, `combo` | 64자, 보조 키 3개와 키 1개까지. 정해진 이름만. Ctrl+Alt+Delete는 거절 | `acted` |

- 키 이름: a~z, 0~9, f1~f12, enter, esc(escape), tab, backspace, delete, space, insert, home, end, pageup, pagedown, 화살표 넷, win(meta). 보조 키: ctrl(control), alt, shift, win(meta). 서버·실행기의 목록과 같은지 시험이 비교한다.
- 새 값은 `screen` 하나다. 찍기 결과가 준 모니터 배치 확인값(SHA-256)이고, 누르기에 그대로 돌려보낸다. 이것이 없으면 찍은 뒤 배치가 바뀌었는지 알 수 없어서 꼭 있어야 한다.
- 모르는 동작, 모르는 칸, 빠진 칸, 범위를 벗어난 값은 화면을 보기 전에 거절한다(`helper_desktop_wire.desktop_request`가 `None`).

### 결과 모양

지금 결과 경로가 화면 그림에 쓰는 것과 같은 묶음이다: 머리말 길이 4바이트(큰 쪽 먼저), UTF-8 JSON 머리말, JPEG. 머리말의 `result` 안이 결과 경로가 읽는 칸(`termination`, `exit_code`, `content_*`, `content_blob_*`)이고, 바깥의 `state`, `reason`, `screen`, `width`, `height`는 도우미가 더한 칸이다. `dispatch_id`, `nonce`, `node_ref`는 결과를 올리는 쪽이 채운다.

| `state` | 뜻 | `termination` |
| --- | --- | --- |
| `captured` | 그림이 있다 | `captured` |
| `acted` | 윈도우가 입력을 모두 받았다. 화면에 나타난 효과는 확인하지 않았다 | `acted` |
| `not_executed` | 단추와 키를 하나도 누르지 않은 것이 확실하다 | `not_executed` |
| `unknown` | 했는지 모른다. 다시 하지 않는다 | `timed_out` (Chat 문구: 모름) |
| `desktop_unavailable` | 화면을 찍지 못했다 | `desktop_unavailable` |
| `output_too_large` | 화질을 낮춰도 그림이 너무 크다 | `output_too_large` |
| `cancelled` | 시작 전에 멈췄다 | `not_executed` (작업 보고는 `cancelled`) |

그림은 실제 픽셀 1개가 그림 픽셀 1개인 JPEG이고 화질은 85다. 받는 쪽 한계(6,000,000바이트)를 넘으면 크기는 그대로 두고 화질만 70, 50으로 낮춘다. 디스크에 쓰지 않는다.

## 2. 파일

| 파일 (`apps/claw-connect/claw_connect/`) | 하는 일 |
| --- | --- |
| `helper_desktop_wire.py` | 형식 검사와 결과 묶음 |
| `helper_desktop_layout.py` | 모니터 배치, 배치 확인값, 그림 좌표를 실제 화면 좌표로 바꾸는 계산(이 한 곳) |
| `helper_desktop_capture.py` | 찍기 |
| `helper_desktop_input.py` | 누르기, 글쓰기, 키 조합 |
| `helper_desktop_step.py` | 한 번만 실행, 단계마다 멈춤 확인, 작업 보고 |
| `helper_desktop_win32.py` | 윈도우 함수를 부르는 얇은 층. 판단은 없다. 표준 라이브러리와 윈도우에 든 부품만 쓴다 |

## 3. 지키는 것

- **좌표**: 한 번의 찍기는 앞 창이 가장 많이 걸친 모니터 하나(앞 창이 없거나 확인할 수 없으면 주 모니터)만 담는다. 그림의 (0, 0)은 그 모니터의 왼쪽 위다. `screen`은 전체 모니터 배치와 찍은 모니터의 자리·크기·배율을 함께 해시한다. 누를 때 지금 배치의 모니터마다 같은 값을 만들어 일치하는 모니터의 왼쪽 위를 더한다. 그림 경계 밖, 바뀐 배치, 일치하는 모니터가 없으면 누르지 않는다. 좌표는 실제 픽셀이라 배율은 더하지 않지만 확인값에는 포함된다.
- **누르기**: 포인터를 먼저 옮기고, 그 자리에 도착했는지 본 뒤, 받을 창과 배치를 한 번 더 보고 누른다. 좌우 단추를 바꿔 쓰는 PC에서도 주 단추가 눌린다.
- **글쓰기**: 유니코드 문자로 넣는다. 클립보드와 자판 배열을 쓰지 않는다. 줄바꿈은 지금 길과 같이 Enter 키다. 그래서 Enter가 보내기인 채팅 창에서는 줄마다 보내진다. 글자마다 같은 창이 앞에 있는지 확인한다.
- **키 떼기**: 윈도우가 받은 누름을 기억했다가 어떻게 끝나든 뗀다. 떼기는 세 번까지 해 보고, 그래도 남으면 `release_failed`로 알린다.
- **한 번만**: 입력을 시작하기 전에 작업 id와 만료 시각만 적은 표시 파일을 남긴다. 같은 작업이 다시 오면 도우미가 다시 시작한 뒤라도 하지 않고 `unknown`(`already_started`)이다. 아무것도 누르지 않은 것이 확실할 때만 표시를 지운다. 찍기는 표시가 없고 다시 해도 된다.
- **멈춤**: 단계마다 `confirm`을 부르고 `running`일 때만 시작한다(`JobsDoor.cancel_state`의 엄격한 답). 여러 단계는 `run_desktop_steps`가 단계마다 다시 묻고, 성공하지 못한 단계에서 끝낸다. 단계마다 작업 id가 달라야 한다.
- **기록**: 동작, 상태, 까닭 이름, 글 길이만 남긴다. 친 글, 그림, 키 조합, 좌표, 창 제목은 로그와 오류 글에 없다. 창 제목은 읽지도 않는다.

## 4. 거절 까닭

| 까닭 | 뜻 | 나오는 곳 |
| --- | --- | --- |
| `screen_locked` | 화면이 잠겼다 | 모두 |
| `secure_desktop` | 관리자 확인 창이나 Ctrl+Alt+Del 화면이 떠 있다 | 모두 |
| `session_not_active` | 로그인 세션이 화면에 연결돼 있지 않다 | 모두 |
| `other_desktop` | 화면 보호기처럼 다른 데스크톱이 앞에 있다 | 모두 |
| `screen_black` | 그림에 검은색뿐이다 | 찍기 |
| `layout_changed` | 모니터 구성이나 배율이 바뀌었다 | 찍기, 누르기 |
| `capture_failed`, `picture_too_large` | 찍기 호출이 실패했다, 그림이 너무 크다 | 찍기 |
| `outside_screens` | 어느 모니터에도 없는 자리다 | 누르기 |
| `pointer_elsewhere` | 포인터가 그 자리에 가지 않았다 | 누르기 |
| `no_target_window` | 받을 창이 없다 | 입력 |
| `higher_rights_window` | 받을 창의 권한이 도우미보다 높거나 확인할 수 없다 | 입력 |
| `keys_held_by_user` | 회원이 보조 키나 마우스 단추를 누르고 있다 | 입력 |
| `focus_changed` | 글을 쓰는 중에 앞 창이 바뀌었다 | 글쓰기 |
| `input_blocked` | 윈도우가 입력을 다 받지 않았다 | 입력 |
| `input_failed` | 입력 호출이 실패했다 | 입력 |
| `release_failed` | 떼지 못한 키나 단추가 있을 수 있다 | 입력 |
| `stopped` | 멈춤 요청이 왔다 | 모두 |
| `already_started` | 이미 시작한 작업이다 | 입력 |
| `job_expired`, `start_mark_failed` | 만료된 작업이다, 시작 표시를 남길 수 없다 | 입력 |
| `cancel_query_unconfirmed` | 멈춤 확인을 받지 못했다 | 모두 |
| `not_user_session`, `not_windows` | 회원 세션이 아니다, 윈도우가 아니다 | 모두 |

입력에서 같은 까닭이라도 이미 무언가 눌렀으면 상태가 `not_executed`가 아니라 `unknown`이다.

## 5. 이은 길

스위치는 `MESH_QUEUE_PC_HELPER_DESKTOP` 하나다. 큐와 Chat 둘 다 `on`이어야 움직이고 기본은 꺼짐이다. `MESH_QUEUE_PC_HELPER_COMMANDS`와 `MESH_QUEUE_CANCEL_POLL` 위에서만 켜진다. 꺼져 있으면 화면 작업은 지금 길(실행기의 릴레이)로만 간다. 새 표와 칸은 없다.

올리는 순서: 실행기와 큐 먼저, Chat 다음, 도우미 새 판, 그 뒤 스위치. 옛 실행기는 화면 작업의 결과를 읽지 못해 그대로 남겨 두므로 스위치보다 먼저 올라가 있어야 한다.

| 순서 | 어디 | 하는 일 |
| --- | --- | --- |
| 1 | 도우미 `helper_direct_jobs.py`, `helper_desktop_jobs.py` | 받기 요청에 `X-Padiem-Device-Desktop: 1`을 더한다. 이 말이 없는 도우미에게는 아무것도 주지 않는다 |
| 2 | Chat `pc_helper_desktop_door.py` | 스위치가 켜져 있을 때만 그 말을 큐로 넘긴다 |
| 3 | 큐 `pc_helper_desktop_jobs.py` | 새 화면 작업을 그 회원, 그 PC의 도우미에게 맡긴다. 한 PC에서 화면 작업은 하나씩만 내준다 |
| 4 | 큐, 받을 때 | `desktop_op`를 만든다. 글은 이때 보관함에서 한 번 꺼내고 그 자리에서 지운다. 누르기에는 같은 실행의 마지막 찍기가 준 `screen`을 싣는다 |
| 5 | 도우미 `helper_desktop_step.py` | 멈춤을 확인하고 표시를 남긴 뒤 한 번 한다. 표시 폴더는 회원 자신의 `LOCALAPPDATA\Padiem\helper-desktop-started` |
| 6 | 저장하는 쪽(실행기 또는 Chat), `padiem_ai_core.pc_desktop_result` 한 곳 | 결과 묶음을 열어 지금의 화면 결과 길로 올린다. 읽을 수 없는 묶음은 "모름"이다 |
| 7 | Chat `oracle_mesh_desktop_words.py` | 까닭 이름을 회원이 읽는 문장으로 바꾼다 |

### 한 번만 실행

| 어디서 끊기나 | 어떻게 끝나나 |
| --- | --- |
| 맡겼지만 아무도 가져가지 않았다 (도우미가 꺼짐, 연결을 멈춤, 큐가 다시 시작함) | `not_executed`. 옛 길로 보내지 않는다. 찍기만 옛 길로 돌아간다 |
| 가져간 답이 오는 길에 사라졌다 | 점유가 끝나면 `no_reply`(모름). 다시 내주지 않는다 |
| 누른 뒤 도우미가 꺼졌다 | `no_reply`(모름). 다음 도우미에게도 내주지 않고, 도우미의 표시도 남아 있다 |
| 결과를 보내다 끊겼다 | 결과만 다시 보낸다 |
| 누르기 전에 멈춤이 왔다 | 누르지 않는다 |
| 글을 쓰다가 끊겼다 | `timed_out`(모름) |

### 누르기와 `screen`

- 도우미가 찍은 그림에서 고른 자리는 도우미만 누른다. 옛 길이 찍은 그림에서 고른 자리는 옛 길이 누른다.
- 찍은 적이 없으면 누르지 않고 `not_executed`로 끝낸다. 엔진은 첫 단계와 입력 뒤마다 먼저 찍으므로 보통은 생기지 않는다.
- `screen`은 저장하는 쪽(실행기 또는 Chat)이 찍기의 답을 가져갈 때 큐가 기억한다. 큐의 메모리에만 있다. 큐가 다시 시작하면 다시 찍을 때까지 누르기는 `not_executed`다.

옛 길과 다른 점: Alt+Ctrl+Delete처럼 순서만 바꾼 조합도 거절한다. 회원이 키를 누르고 있거나 글을 쓰는 중에 창을 바꾸면 이어서 쓰지 않는다. 배치가 바뀌면 누르지 않는다.

### Chat이 바로 저장할 때

`MESH_QUEUE_PC_HELPER_RESULTS`가 켜져 있으면 화면 단계의 답도 Chat이 저장한다. 답 묶음을 여는 규칙과 보내는 모양은 실행기와 같은 한 곳(`padiem_ai_core.pc_desktop_result`)이다. 그림은 큐에서 저장이 끝나는 순간 지우고, 저장하지 못한 것은 하루 뒤 지운다. 누르기·글·키의 답은 저장될 때까지 두되 PC 출력 보관 기간(기본 7일)을 넘기지 않는다. 스위치가 켜진 채 올릴 때는 Chat을 먼저, 큐를 나중에 올린다. 큐가 먼저면 그 사이의 답은 60초 뒤에 실행기가 저장한다.

## 6. 아직 확인 못 함

시험은 대역으로 했다. 아래는 실제 PC에서만 확인할 수 있다.

1. 실제 찍기: 모니터 두 대 이상, 음수 좌표, 배율 100·125·150·200%를 섞었을 때 그림과 화면이 맞는지. 걸리는 시간과 메모리.
2. 실제 누르기: 위 배치에서 누른 자리가 픽셀까지 맞는지. 좌우 단추를 바꾼 PC.
3. 잠근 화면, 관리자 확인 창(화면을 어둡게 하는 설정과 하지 않는 설정), 화면 보호기, 원격 접속을 끊은 세션에서 까닭이 맞게 나오는지.
4. 관리자 권한으로 연 창에 누르기와 글쓰기가 거절되는지. 도우미는 보통 권한이어야 한다.
5. 한글, 이모지, 줄바꿈이 메모장, 브라우저, 문서 편집기, 메신저에 그대로 들어가는지. 한글 조합 중인 창, 20,000자의 속도와 빠진 글자.
6. 보호된 동영상처럼 일부만 검게 나오는 화면. 전체가 검을 때만 거절한다.
