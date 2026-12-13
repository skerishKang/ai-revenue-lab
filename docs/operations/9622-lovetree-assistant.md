# #9622 lovetree_assistant 1단계

## 목적과 권한

러브트리 AI 도우미의 `capture` 대화만 제공합니다. B14는 답변 본문과 칸 제안을
만들 뿐, 트리·순간을 저장하거나 수정하지 않습니다. 호출자는 사용자가 제안을 검토한
뒤에만 칸에 반영해야 합니다. `tree_tidy`와 `intro`는 이 단계에서 HTTP 400으로 거부합니다.

## 창구와 인증

- `POST /api/pilot/v1/tasks/lovetree_assistant`
- `x-padiem-app-id: lovetree`
- `x-padiem-app-key`: 스카우트와 같은 비공개 러브트리 앱 키
- 키 설정 이름은 기존 `PADIEM_LOVETREE_SCOUT_CLIENT_KEY`를 그대로 씁니다.
  새 앱 키나 전용 공급자 키를 추가하지 않습니다.

## 요청

최상위 필드는 `mode`, `capture`, `messages`, `user_hash` 네 개뿐입니다.

- `capture.video`: `url`, `id`, `title`, `channel`, `start_seconds`, `end_seconds`
- `capture.draft`: `title`, `tags`, `memo`, `tree_id`
- `capture.trees`: 최대 20개. 각 항목은 `id`, `name`, `tags`, `moment_count`이며
  태그는 상위 5개까지입니다.
- `messages`: 최근 8턴까지, 턴당 2,000자까지. 각 항목은 `role`과 `content`만 가집니다.
- `user_hash`: 32~128자의 16진 해시 id 하나. 사용량 계산에만 쓰고 모델 프롬프트와
  대화 장부에는 넣지 않습니다.

허용 목록 밖 필드와 이메일·연락처·다른 사람 자료 등 개인정보 칸은 HTTP 400으로
거부합니다. 거부 응답에는 제출한 값을 다시 적지 않습니다.

## 응답 길

| 길 | 선택법 | 성공 응답 | 순위 시도 |
|---|---|---|---|
| SSE(기본) | query 없이 POST | `delta` 글자 조각 뒤 `complete` | 무료 등급 순서대로 각 순위 한 번 |
| 한 번에 받기 | `?format=json` | `text`, `status`, `rank`, `elapsed_ms`, `proposals` | 같은 공통 서비스와 같은 순위 시도 |

공급자 응답은 구조 검사를 마친 뒤 본문만 SSE `delta`로 나누어 보냅니다. 따라서
검증 전 JSON이 호출자 화면에 흐르지 않습니다. 두 응답 길이 다른 순위 정책을 갖지
않습니다.

`complete` 이벤트는 다음 필드를 가집니다.

- `status`: `ok`, `partial`, `unavailable`, `limited`
- `rank`: 답한 순위 번호. 대답하지 못했거나 한도 초과면 `null`
- `elapsed_ms`: 걸린 시간
- `proposals`: 선택 필드 `title`, `tags`, `memo`, `tree_id`

`tree_id`는 요청의 `capture.trees`에 있는 id만 남기고, 그 밖의 id는 버립니다.
모델이 준 임의 필드도 응답에 남기지 않습니다.

하루 한도를 넘으면 공급자를 다시 부르지 않고 `status=limited`와
`text="오늘은 여기까지예요."`를 반환합니다.

## 기다림과 연결 유지

스카우트와 같은 상수를 그대로 공유합니다.

- 첫 글자: 10초
- 순위 한 번의 전체 시도: 25초
- 전체 순위 탐색: 40초

각 순위는 한 번만 시도합니다. 첫 글자 지연·오류·빈 응답·끝 표시 없음·구조 검사
실패면 다음 순위로 넘어갑니다. 전체 40초는 모든 대기와 순위 이동을 합친 상한입니다.

SSE 응답 헤더는 다음과 같습니다.

- `Content-Type: text/event-stream`
- `Cache-Control: no-cache, no-transform`
- `X-Accel-Buffering: no`
- `Connection: keep-alive`

모델 대답을 기다리는 동안 12초마다 `: ping` 주석 줄을 보냅니다. Worker와 로컬
응답 정책도 SSE의 캐시 헤더를 덮어쓰지 않습니다.

## 설정 이름

- 기존 `B14_CALL_LEDGER_D1`: 모든 isolate가 공유하는 한도·장부 저장소. 새 binding은
  만들지 않고, 요청 범위의 기존 binding을 작업마다 다시 찾습니다. 로컬은 기존
  `B14_CALL_LEDGER_PATH`의 `SqliteLedger`를 그대로 씁니다.
- `migrations/0008_lovetree_assistant.sql`: 두 전용 테이블은 기존 D1 provision
  gate 또는 로컬 startup migration으로만 만듭니다. 요청 중 DDL은 실행하지 않습니다.
- `PADIEM_LOVETREE_ASSISTANT_DAILY_LIMIT`: 해시 id·UTC 날짜 기준 일일 횟수.
  모든 회원이 같은 값을 쓰며 기본값은 20입니다. 공급자 실패를 포함해 공급자 호출을
  시작한 요청은 한 번 소비하고, 한도를 넘어 거부된 요청은 사용량을 더하지 않습니다.
  확인·증가는 `SELECT` 없이 단일 조건부 UPSERT로 처리해 여러 isolate·프로세스가
  경쟁해도 한도를 넘기지 않습니다. 사용량 저장소 오류는 공급자 호출 없이
  `unavailable`로 닫고, 완성된 답변의 장부 쓰기 오류는 경고만 남기고 답변을 유지합니다.

무료 등급 순서·모델·공급자·자격 해석은 기존 레지스트리와 정식 실행 경로를 그대로
사용합니다. 별도 모델 목록이나 새 운영 모델 설정을 두지 않습니다.

## 장부

`lovetree_assistant_calls`에는 앱 id, 작업 이름, 기록 시간, 걸린 시간, 답한 순위,
status, 응답 글자 수만 저장합니다. 요청·대화·메모·프롬프트·모델 응답 본문은 저장하지
않습니다. 사용자 사용량은 별도 `lovetree_assistant_usage`의 해시 id·날짜·횟수에만
둡니다. 공유 저장소가 없으면 isolate별 임시 한도로 대체하지 않고 공급자 호출 전
`unavailable`로 닫습니다.

## 시험

`apps/korean-ai-platform/tests/test_9622_lovetree_assistant.py`는 실제 앱 창구와
공통 서비스를 조립해 가짜 공급자만으로 다음을 확인합니다.

- SSE·JSON 정상 응답, 완료 이벤트와 proposals
- 첫 글자 지연 시 다음 순위, 시도당 상한, 전체 상한
- 두 응답 길의 한도 초과와 `unavailable` 상태
- 장부·SQLite에 본문이 없음, 일일 사용량 날짜 분리
- 개인정보 칸 거부, 입력 상한, capture 외 mode 거부
- 요청에 없는 tree_id 제거, 하트비트와 최종 SSE 헤더
- 본문 저장 금지·tree_id 거르기·개인정보 거부 제거 변이가 각각 검출됨

외부 공급자나 운영 서버는 시험에서 호출하지 않습니다.

## 러브트리 #2538: ask 모드 (화면 대상 자유 질문)

- 요청: `mode: "ask"`, `user_hash`, `item{type,id,title,text}`, `question`, `history[{role,content}]`. 선택 필드 `locale`, `user_tier`.
- 상한: question 500자, history 10턴·턴당 1000자, item.type 32자, item.id 128자, item.title 200자, item.text 2000자.
- 응답: capture와 같은 SSE(`delta` 다음 `complete`). `?format=json`이면 한 번에 JSON. `proposals`는 항상 빈 객체이며 모델이 칸 제안을 보내도 버리고 `partial`로 표시한다.
- ask의 `next_action`은 `null` 또는 `{mode, scope}`다. mode는 `tree_tidy`, `tree_review`, `find`, scope는 현재 지원하는 `tree`다. 모아둔 순간 대상의 별도 모드는 계약 전이므로 허용하지 않는다. 잘못된 값은 상태를 바꾸지 않고 `null`로 버린다. 이 값은 실행 지시나 자료 변경 권한이 아니다.
- 하루 횟수: capture·tree_tidy·intro·import_sort와 같은 계수기를 쓴다. free만 센다.
- 장부: `feature = 'ask'`, 운영 값만 남긴다(질문·대화·화면 글·user_hash는 남기지 않는다). 0015 마이그레이션이 feature CHECK에 `ask`를 더한다.
