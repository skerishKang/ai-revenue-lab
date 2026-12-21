# 키 파일로 브라우저 프로필 로그인 (#9377, #9374)

AI 고객 계정의 키 파일(`persona_key_issue.py` 가 만든 것)로 그 고객의 브라우저 프로필을 로그인시킨다. 페르소나 회차를 도는 담당이 회차 시작 때 한 번 부른다. 도구: `apps/padiem-chat/tools/persona_key_browser_login.py`.

## 회차 시작 한 줄

```
python apps/padiem-chat/tools/persona_key_browser_login.py --key-file <키 파일> --site-url https://chat.padiem.net --space persona-<제품>-<영문이름>
```

ego 를 못 쓰는 환경은 지속 프로필로 같은 일을 한다.

```
python apps/padiem-chat/tools/persona_key_browser_login.py --key-file <키 파일> --site-url <주소> --profile-dir <프로필 폴더> --driver playwright
```

## 하는 일
- 그 Space(또는 프로필)에서 사이트를 열고, 같은 출처의 페이지 안에서 `POST /api/auth/persona-key` {"key"} 를 보낸다. 세션 쿠키는 브라우저가 서버 응답으로 직접 받는다(밖에서 만들어 넣지 않는다).
- 이미 같은 키로 로그인돼 있으면 아무것도 하지 않는다. 다른 로그인이면 멈추고 아무것도 덮어쓰지 않는다.
- 키는 키 파일에서만 읽는다(명령줄 인자 없음). 브라우저에는 표준입력·자동화 통로로만 넘기고 임시 파일을 만들지 않는다.

## 출력과 종료 코드
출력은 한 줄 `persona-login: <결과>` 뿐이다. 키·쿠키 값·이메일은 어디에도 남기지 않는다.

| 결과 | 종료 코드 |
|---|---|
| 로그인됨 / 이미 로그인 | 0 |
| 키 거절(401) | 1 |
| 잠시 막힘(429) | 2 |
| 사이트 오류 | 3 |
| 다른 계정(멈춤) | 4 |
| 입력 오류 | 64 |

## 같은 키 판별
- 서버의 `/api/auth/status` 는 키로 연 세션일 때만 `persona_key_id`(키 식별자. 키 원본도 해시도 아님)를 알려 준다. 보통 로그인(비밀번호 등)에는 이 칸이 없다.
- 발급 도구(`persona_key_issue.py --apply`)는 키 파일 `<이름>.key` 옆에 `<이름>.key.id`(키 식별자 한 줄, 권한 600)를 함께 쓴다. 도구는 이 값과 상태 응답의 식별자를 비교한다.
- 같으면 "이미 로그인", 다르거나(다른 키·보통 로그인) `.id` 파일이 없으면 "다른 계정(멈춤)"이다. 아무것도 덮어쓰지 않는다. 이 변경 앞에 발급한 키는 `.id` 가 없으니, 이미 로그인된 프로필에서 멈춘다(로그아웃한 프로필은 그대로 로그인된다).

## ego 쪽
- 실행 파일은 PATH 에서 먼저, 없으면 기본 설치 폴더의 가장 새 버전 폴더에서 찾는다.
- `ego-browser nodejs` 에 스크립트를 표준입력으로 넘긴다(키가 명령줄에 오르지 않는다). 지정한 Space 이름 하나만 열고, 끝에 `finish({keep:"all"})` 로 둔다(다음 회차가 이어 쓴다). 그 밖의 Space 는 건드리지 않는다.
- `--close-space` 는 시험용 Space 를 끝에 닫는 옵션이다. 회차 실행에는 쓰지 않는다.
- 실제 ego 확인 시험은 `PERSONA_LOGIN_REAL_EGO=1` 일 때만 돈다(시험용 Space `test-persona-login-a` 하나, 끝에 닫음).

## Playwright
`--driver playwright --profile-dir <폴더>` 는 지속 프로필에서 같은 일을 한다. Python Playwright 가 있어야 하며(전역 설치 대신 작업 폴더의 venv 권장) 가짜 사이트로 로그인됨 → 이미 로그인 순서를 확인했다. 세션 쿠키에 수명(Max-Age)이 없으면 브라우저를 닫을 때 사라지므로, 실제 사이트처럼 수명이 있는 쿠키여야 다음 회차에 "이미 로그인"이 된다.

## 다른 사이트
사이트별 차이는 `SITES` 의 한 줄(키 로그인 경로, 상태 경로, 키 식별자 필드)이다. 같은 경로·응답 모양(#9374 규격)을 따르는 사이트는 한 줄을 더해 `--site <이름>` 으로 쓴다.

## 북AI (#9374)
같은 키 파일로 북AI 도 로그인한다: `--site bookai --site-url https://bookai.padiem.net`. 북AI 는 같은 로그인 경로(`POST /api/auth/persona-key`)를 열고, 세션 확인(`GET /auth/session`)이 키 세션일 때만 `persona_key_id` 를 알려 준다. 키 한 개로 Chat 과 북AI 가 모두 열리며(AI 고객 한 명 = 키 하나), 키를 끊으면 두 곳의 세션이 모두 끊긴다. 키 발급·목록·끊기는 Chat 관리자 경로(`/api/admin/persona-keys`)와 `persona_key_issue.py` 를 그대로 쓴다.
