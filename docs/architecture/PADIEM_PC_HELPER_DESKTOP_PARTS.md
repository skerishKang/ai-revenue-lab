# 화면 보기와 조작을 PC 도우미가 직접 하는 부품

2026-12-24. 큰 그림은 `PADIEM_PC_HELPER_DIRECT_9124.md`에 있다. 이 문서는 도우미 쪽 부품과 주고받는 형식만 적는다. **아직 어디에서도 부르지 않는다.** 큐와 Chat에 잇는 일은 5절의 자리에서 따로 한다.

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
| `unknown` | 했는지 모른다. 다시 하지 않는다 | `timed_out` (Chat 문구: PC 입력의 도달을 확인하지 못함) |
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

- **좌표**: 그림의 (0, 0)은 모든 모니터를 둘러싼 사각형의 왼쪽 위다. 주 모니터의 왼쪽이나 위에 모니터가 있으면 음수 화면 좌표가 된다. 모두 실제 픽셀로 재므로 배율은 계산에 들어가지 않고 배치 확인값에만 들어간다.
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

## 5. 이을 자리

| 어디 | 파일과 함수 | 할 일 |
| --- | --- | --- |
| 도우미 받기 | `helper_direct_jobs.py`: `JobsDoor.take`, `DirectHelper._start`, `start_direct_helper` | 받기 요청에 "화면 단계를 한다"는 표시를 더하고, `desktop_op`·`desktop_text` 칸이 있는 답을 `desktop_request` → `serve_desktop_step`으로 보낸다. `confirm`은 `cancel_state`, `expires`는 작업의 만료 시각, 표시 폴더는 회원 자신의 폴더. 한가할 때 받기 간격이 30초(`IDLE_TAKE`)라 화면 단계가 이어지는 동안은 `SOON_TAKE`처럼 짧아야 한다 |
| 큐 배정 | `pc_helper_command_store.py`: `PcHelperCommandStore._hand_over` / `pc_helper_job_store.py`: `assign_browser_job` 옆에 새 배정, `present`, `_note_asked`, `_job` | `kind='desktop'` 행을 스위치 뒤에서 배정한다. 시작한 입력은 다시 내주지 않는다 |
| 큐의 글 | `desktop_text_store.py`: `DesktopTextStore.take_desktop_text` | 도우미가 작업을 받을 때 한 번 꺼내 `desktop_text`로 싣고 전체 길이와 SHA-256을 `desktop_op`에 적는다. 5분이 지나거나 이미 꺼낸 글이면 내주지 않는다 |
| Chat 받기 문 | `pc_helper_jobs.py`: `pc_helper_take`, `_answer` | 도우미의 표시를 큐로 넘기고 답에 두 칸을 싣는다 |
| Chat 보내기 | `oracle_mesh_desktop_ops.py`: `_parse_desktop_op_text` / `oracle_mesh_dispatch.py`: `dispatch_oracle_mesh_desktop_intent` / `claw_general_pc_desktop.py`: `_dispatch_user_desktop_request` | `desktop:` 글을 `desktop_op`로 바꾸고 누르기에 마지막 찍기의 `screen`을 싣는다. 찍은 적이 없는 "100,200 눌러 줘"는 먼저 찍어야 한다 |
| 엔진 단계 | `oracle_mesh_engine_desktop.py`: `oracle_mesh_engine_desktop_call` / `claw_desktop_step_driver.py`: `_signed_desktop_capture`, `build_live_desktop_driver` | 찍기 결과의 `screen`을 들고 있다가 다음 누르기에 싣는다 |
| 결과 | `local_agent_helper_results.py`: `completed_helper_job` / `oracle_mesh_http.py`: `_read_result_body` / `oracle_mesh_result_projection.py` | 지금은 모든 도우미 결과를 명령 글로 읽는다. 화면 단계면 묶음을 열어 `result`와 JPEG를 화면 결과로 올리고, `screen`을 보관한다. "COM1 데스크톱 릴레이" 문구도 새 길에 맞게 바꾼다 |
| 도우미 묶음 | `padiem-user-helper.spec` | 받기 코드가 새 모듈을 부르면 함께 담긴다. 필수 목록(`HIDDEN_IMPORTS`)에 올려 빠지면 빌드가 멈추게 한다 |

옛 길과 다른 점: Alt+Ctrl+Delete처럼 순서만 바꾼 조합도 거절한다. 회원이 키를 누르고 있거나 글을 쓰는 중에 창을 바꾸면 이어서 쓰지 않는다. 배치가 바뀌면 누르지 않는다.

## 6. 아직 확인 못 함

시험은 대역으로 했다. 아래는 실제 PC에서만 확인할 수 있다.

1. 실제 찍기: 모니터 두 대 이상, 음수 좌표, 배율 100·125·150·200%를 섞었을 때 그림과 화면이 맞는지. 걸리는 시간과 메모리.
2. 실제 누르기: 위 배치에서 누른 자리가 픽셀까지 맞는지. 좌우 단추를 바꾼 PC.
3. 잠근 화면, 관리자 확인 창(화면을 어둡게 하는 설정과 하지 않는 설정), 화면 보호기, 원격 접속을 끊은 세션에서 까닭이 맞게 나오는지.
4. 관리자 권한으로 연 창에 누르기와 글쓰기가 거절되는지. 도우미는 보통 권한이어야 한다.
5. 한글, 이모지, 줄바꿈이 메모장, 브라우저, 문서 편집기, 메신저에 그대로 들어가는지. 한글 조합 중인 창, 20,000자의 속도와 빠진 글자.
6. 보호된 동영상처럼 일부만 검게 나오는 화면. 전체가 검을 때만 거절한다.
