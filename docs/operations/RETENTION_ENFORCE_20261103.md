# 보관 기간을 실제로 지키는 정리 코드 (2026-11-03)

배경: `docs/legal/drafts/`(브랜치 `docs/legal-retention-261103`, `54bf1e7`)에서
공통 약관·개인정보처리방침의 보관 기간을 확정했고, 그 브랜치의 README
"운영 반영 필요" 표가 문서와 실제가 다른 곳 10행을 남겼다. 이 문서는 그 10행을
**저장소 코드로 고칠 수 있는 것 / 서버 설정(배포 때 적용) / 대표 결정이 남은 것**으로
나누고, 코드로 고친 것의 구현과 시험을 적는다.

운영 서버는 건드리지 않았다. 배포·설치·타이머 활성화도 하지 않았다.

## 1. 10행 분류

| # | 대상 | 확정 기간 | 이번 작업의 분류 | 처리 |
|---|---|---|---|---|
| 1 | Chat 접속 기록(journald) | 3개월 | **서버 설정** | `deploy/host-com2/journald/99-padiem-retention.conf.example`(MaxRetentionSec=90d) — 배포 때 적용 |
| 2 | B14 파일 로그 | 7일 | **서버 설정** | `deploy/host-com2/b14/logrotate.conf.example`의 `rotate 90` → `rotate 7` — 배포 때 적용 |
| 3 | B14 모델 호출 원장 | 90일 | **코드로 해결** | `apps/korean-ai-platform/app/pilot/call_ledger_retention.py` |
| 4 | 탈퇴 기록 | 1년 | **코드로 해결** | `apps/padiem-chat/app/retention_purge.py`(`account_deletion_audit`) |
| 5 | 러브트리 서버 접속 기록 | 3개월 | **대표 결정·다른 저장소** | 러브트리 저장소·Cloudflare 측 설정. 이 저장소에서 지울 표가 없다 |
| 6 | CGI 쇼핑몰 로그·백업 | 3개월 / 28일 | **대표 결정·다른 저장소** | 쇼핑몰 저장소·Cloudflare 대시보드 |
| 7 | 북AI 계정 기록의 탈퇴 삭제 | 즉시 파기 | **대표 결정** | Chat 계정 탈퇴(#6734)의 삭제 표에 북AI 기록 표가 들어가는지 컴2에서 확인해야 한다 |
| 8 | MCP 감사 기록 | 90일 | **코드로 해결** | `retention_purge.py`(`padiem_mcp_audit`) |
| 9 | PC 화면 캡처 | 90일 | **코드 대상 아님** | 서버 표가 없다: 캡처는 이용자 PC에 저장되고 서버에는 표가 없다(`pc_browser_tools.py`, `claw_pc_browser_routes.py`) |
| 10 | PC 작업 기록(카운터) | 90일 | **코드 대상 아님** | 서버 표가 아니라 지표다(`pc_work_metrics.py`에 CREATE TABLE·INSERT 0건) |

5·6·7번은 다른 저장소나 운영 설정이고, 9·10번은 지울 서버 표가 없다. 표를
새로 만들어 지우는 것은 "지킬 대상"이 아니라 "없는 데이터"이므로 만들지 않았다.

## 2. 코드로 고친 것

### 2.1 `apps/padiem-chat/app/retention_purge.py` (새 파일)

`app.expired_purge`의 1단계(기한이 지나면 의미가 없어지는 일회성 행)에 이어,
**기간이 확정된 기록**을 지우는 2단계다. 대상은 코드에 명시된 3개 표뿐이다.

| 표 | 컬럼 | 기간 | 왜 여기인가 |
|---|---|---|---|
| `account_deletion_audit` | `deleted_at` | 365일 | 탈퇴 기록은 옛 세션을 거부하는 근거라 확정된 1년을 채워야 하고, 그 뒤에는 남길 이유가 없다. 저장값은 사용자 id 해시·시각뿐 |
| `padiem_mcp_audit` | `created_at` | 90일 | 확정된 "서비스 로그(오류·감사) 90일" |
| `claw_task_alert` | `created_at` | 90일 | 혼합 표에서 `kind='alert' AND status='dismissed'`인 행만 만료한다. 사용자 작업과 활성 알림은 보존 |

지우지 않는 것과 이유:

- 대화·메시지·첨부·프로젝트 파일·북AI 기록·동의 표: 기간이 "이용자가 삭제할 때까지"라
  타이머가 자를 수 있는 컷오프가 아니다. 사용자 행동의 몫이다.
- 시각을 읽을 수 없는 행(NULL·형식 오류): 나이를 모르는 것은 만료의 증거가 아니다.
  `WHERE` 절이 `>= '1000-01-01'`을 요구해 이런 행은 남는다.
- 표가 없는 환경(마이그레이션 전): 0행으로 건너뛴다. DELETE가 실패하면 실제
  저장소 장애이므로 그대로 예외로 올려 타이머가 실패로 기록한다.

한 번에 표당 1배치(기본 1000행)만 지워 쌓인 잔량이 여러 날에 걸쳐 줄어든다.
결과 줄은 `CHAT_RETENTION_PURGE=ok detail={"account_deletion_audit":0,...}`처럼
**표 이름과 건수만** 담고 행 내용·식별자는 담지 않는다.

### 2.2 `apps/korean-ai-platform/app/pilot/call_ledger_retention.py` (새 파일)

B14 호출 원장(`/opt/padiem/b14/ledger/b14-call-ledger.db`, SQLite)에서 90일이 지난
호출을 지운다. 원장에는 지금까지 삭제 경로가 0건이었다.

- 시도(`b14_model_call_attempt`)는 `log_id`로만 호출에 매달려 있으므로 부모와 함께
  한 트랜잭션에서 지운다. 남는 호출의 시도는 그대로 둔다.
- `started_at`이 NULL이거나 읽을 수 없는 호출은 남긴다(원장 실측에서 시도 행의
  `started_at`이 전부 NULL이었다).
- 상태 줄은 `B14_LEDGER_RETENTION=ok b14_model_call=38 b14_model_call_attempt=43`
  처럼 표 이름과 건수만 담는다.
- DB 파일이 없으면 `SKIPPED reason=database_missing`(exit 2), SQLite 오류는
  `STORAGE_ERROR`(exit 1)로 실패를 성공으로 보고하지 않는다.

### 2.3 기존 03:00 타이머에 붙임

`deploy/host-com2/cron/run-expired-purge.sh`가 1단계(`app.expired_purge`)에 이어
2단계(`app.retention_purge`)를 같은 실행에서 돌리고, B14 원장 정리는 설정이 갖춰진
경우에만 세 번째로 돈다.

- 3단계는 `B14_LEDGER_PYTHON`과 `B14_LEDGER_APP_ROOT`가 둘 다 있을 때만 실행하고,
  없으면 `B14_LEDGER_RETENTION=SKIPPED reason=not_configured` 한 줄을 남긴다.
  (배포 때 env에 두 값을 넣는 것이 "적용"이다.)
- 어느 단계든 실패하면 스크립트 종료 코드는 실패(≠0)다. 앞 단계가 성공해도 실패를
  덮지 않는다.
- 한 단계가 실패해도 뒤 단계는 계속 돈다: 남은 정리를 굶기지 않기 위해서다.

## 3. 서버 설정 (배포 때 적용 — 이번에는 설치하지 않음)

| 대상 | 파일 | 값 | 적용 방법 |
|---|---|---|---|
| journald 보관 | `deploy/host-com2/journald/99-padiem-retention.conf.example` | `MaxRetentionSec=90d`, `SystemMaxUse=2G`, `SystemMaxFileSize=128M` | 컴2에서 `/etc/systemd/journald.conf.d/`에 복사 후 `systemctl restart systemd-journald` |
| B14 파일 로그 회전 | `deploy/host-com2/b14/logrotate.conf.example` | `daily`, `rotate 7`(7일), `maxsize 50M` | `install.sh`로 스테이징 후 승인된 설치 |

두 파일 모두 "template; not installed by this repo" 성격을 유지했다. 실제 설치·재시작은
운영 승인 절차의 몫이다.

접속 기록 3개월과 서비스 로그 90일이 한 파일에 같이 걸리는 이유: journald는 전역
보관 창을 하나만 둔다. 더 긴 쪽(90일)을 상한으로 두고, 접속 기록을 3개월로 더 짧게
가져가려면 별도 파일 싱크가 필요하다. 그 설계는 이번에 만들지 않았고, 이 사실을
템플릿 주석에 남겼다.

## 4. 남은 것 (이번 작업 밖)

1. **journald·logrotate 설치**: 위 두 파일을 컴2에 적용하고 `journalctl --disk-usage`로
   상한이 걸렸는지 확인한다.
2. **B14 원장 정리 연결**: `B14_LEDGER_PYTHON`·`B14_LEDGER_APP_ROOT`를 컴2 env에 넣고
   첫 실행에서 `B14_LEDGER_RETENTION=ok`가 찍히는지 확인한다.
3. **북AI 기록 표가 탈퇴 삭제 대상인지** 컴2에서 확인한다(7번 행).
4. **러브트리·쇼핑몰·Cloudflare 로그**(5·6번)는 각 저장소·대시보드의 몫이다.
5. **1단계 정리의 남은 판단**: `expired_purge`가 남긴 영수증 인용 쌍과
   `expires_at` 자동 정리 경로는 `docs/operations/EXPIRED_PURGE_20261103.md`를 따른다.

## 5. 시험

| 시험 | 확인하는 것 |
|---|---|
| `apps/padiem-chat/tests/test_retention_purge.py` | 1년·90일 경계 하루 전/후, 읽을 수 없는 시각 보존, 사용자 내용·신원 표 불변, 배치 상한, dry-run 무삭제, 표 없음 건너뛰기, 상태 줄에 건수만, exit 0/1/2 |
| `apps/korean-ai-platform/tests/test_b14_call_ledger_retention.py` | 90일 경계, 시도가 부모와 함께만 삭제, 시각 없는 호출 보존, dry-run, 반복 실행 멱등, DB 없음 SKIPPED, 상태 줄에 식별자 없음 |

두 시험 모두 임시 SQLite 파일만 사용한다. 운영 DB·호스트에 접속하지 않는다.

## 6. Claw 작업 표 분류와 90일 적용

Chat migrations와 앱 실행 코드의 DDL을 확인했다. Claw 전용 `CREATE TABLE`은 migration에서 관리하며 Chat 앱 실행 중 Claw 표를 동적으로 만들지 않는다. 별도 Claw `*_events`나 `*_steps` 표는 없다. migration 081의 `_next`/backup 테이블은 마이그레이션 중 재구성용 객체라 런타임 표 목록에서 제외했다. `claw_task_alert`만 작업 정의와 알림 상태 기록이 함께 있는 혼합 표다.

### (a) 사용자 내용·결과·권한 자료: 보관

아래 표는 사용자가 만든 정의·결과·대화·파일, 또는 이를 안전하게 조회·승인·중복 방지하는 권한 자료다. 이 정리 작업에서 지우지 않는다.

| 표 | 분류 근거 |
|---|---|
| `claw_document_metadata` | 사용자가 보관하는 문서의 저장·소유 메타데이터. 문서 삭제와 기존 파일 정리 수명주기를 따른다. |
| `claw_run_history` | 사용자 실행 이력과 결과 요약·대화 연결·산출물 이름을 제공한다. 결과 보존 대상이며 `claw_conversation_artifact_index`의 참조 부모다. |
| `claw_task_alert` (`kind='task'`) | 사용자가 만든 작업 정의와 상태다. open/done/cancelled를 포함해 사용자 삭제까지 보관한다. |
| `claw_task_alert` (`kind='alert' AND status='active'`) | 아직 사용자가 닫지 않은 알림이다. 기간이 지나도 삭제하지 않는다. |
| `claw_approved_memory`, `claw_rules`, `claw_proposals` | 승인된 사용자 메모, 자동화 작업 정의, 사용자 검토가 필요한 제안이다. |
| `claw_runs` | 스케줄 실행의 canonical 결과·오류·상태가 한 행에 함께 있다. 사용자 결과를 잃지 않도록 표 전체를 지우지 않는다. `started_at`만 있고 공통 `created_at`은 없어 이번 purge 기준에도 맞지 않는다. |
| `claw_occurrences`, `claw_local_task_correlation` | 실행 dedup 권위와 사용자 결과/로컬 작업 연결 참조다. 지우면 재실행 방지 또는 결과 조회가 깨질 수 있다. |
| `claw_conversation_artifact_index` | 대화에서 결과 파일을 다시 여는 참조다. `claw_run_history`의 실행 이력과 함께 보존한다. |
| `claw_approval_handoff` | 사용자 승인 전달과 소비 상태를 묶는 보안·재생 방지 자료다. |
| `claw_web_xlsx_selections`, `claw_web_xlsx_p01_requests`, `claw_web_xlsx_p01_decision_receipts`, `claw_web_xlsx_quote_edit_receipts`, `claw_web_xlsx_quote_write_decisions`, `claw_web_xlsx_quote_write_pauses` | 사용자 파일 선택과 승인·쓰기 흐름에 필요한 연결 및 중복 방지 자료다. |
| `claw_artifact_delivery_receipts` | 외부 산출물 전송의 중복 발송을 막는 unique receipt다. 삭제하면 같은 전송을 다시 시도할 수 있어 보존한다. |
| `claw_coding_conversation_grant` | 대화 접근 권한 자료다. |
| `claw_github_oauth_states`, `claw_github_connections`, `claw_pc_device_selection`, `claw_push_subscription` | OAuth·기기 선택·알림 구독 등 접근 및 설정 자료다. 사용자 파일·실행 로그 90일 정리 대상과 역할이 다르다. |
| `claw_meetings`, `claw_meeting_artifacts`, `claw_meeting_actions` | 사용자가 보관하는 회의 내용·산출물·후속 조치다. |
| `document_convert_jobs`, `document_convert_items`, `document_convert_scan_pages` | 일반 문서 변환의 상태·파일 키·검증 결과와 쪽별 진행 상태다. 쪽 본문은 R2에 있고 표에는 포인터만 두며, 계정 삭제 경로에서 함께 지운다. |

### (b) 실행 상태 기록: 90일 뒤 삭제

`claw_task_alert`에서 `kind='alert' AND status='dismissed'`인 행만 `created_at < now - 90 days`일 때 삭제한다. 이 범위는 사용자가 닫은 알림 상태 기록이다. alert가 active이면 나이와 관계없이 남고, 같은 표의 `kind='task'`는 어떤 상태든 남는다. `claw_runs`의 PENDING/RUNNING 기록도 target 목록에 없으므로 삭제되지 않는다.

Claw 결과 이력과 알림 목록은 서로 다른 저장소 표면이다. purge가 `claw_task_alert`에서 만료된 dismissed 행만 지우며, run history, result artifact index, task 정의를 건드리지 않는다. `claw_task_alert`에는 해당 표의 부모를 cascade 삭제하는 외래 키가 없고 다른 migration에도 이를 참조하는 외래 키가 없다. 회귀 시험은 purge 뒤 실제 `D1ClawTaskAlertStore`의 task/alert 조회와 PENDING/RUNNING 행 보존을 확인한다.

90일 만료 조회는 workspace 전체에서 `kind`, `status`, `created_at` 범위로 실행된다. 기존 inbox 인덱스는 workspace로 시작해 이 조회를 지원하지 않으므로 migration `098_claw_task_alert_retention_index.sql`에서 `(kind, status, created_at)` 인덱스를 추가했다. 매 실행은 표당 최대 한 배치만 지우고, 표가 없으면 0으로 보고하며, 결과 줄에는 표 이름과 건수만 남긴다.

## 7. 커넥터(외부 AI)가 남기는 것: 서버가 정하는 기간 (2026-12-02, #9315)

대표 결정(2026-12-02): 개발 기간에는 커넥터가 만든 대화, 그 안의 PC 도구 결과 원문,
커넥터 호출 기록을 서버가 정한 기간만 보관하고 지운다. Chat 화면에서 사람이 나눈
대화는 대상이 아니다.

구현은 `apps/padiem-chat/app/connector_retention.py`이다. 2단계 명령
(`python -m app.retention_purge --once`)이 자기 일을 끝낸 뒤 이어서 돌린다. 타이머와
실행 스크립트는 그대로다.

| 설정 값 (단위: 일) | 지우는 것 |
|---|---|
| `PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS` | 커넥터 대화: 메시지, 그 대화의 실행 행(`claw_run_history`)에 든 글, 대화 행, 저장된 원문, 큐에 남은 그 실행의 PC 작업 기록 |
| `PADIEM_CHAT_CONNECTOR_ORIGINAL_RETENTION_DAYS` | 커넥터 대화의 저장된 원문만. 행은 화면이 보여 주는 미리보기로 남는다 |
| `PADIEM_CHAT_CONNECTOR_CALL_RECORD_RETENTION_DAYS` | 커넥터 호출 기록(`padiem_mcp_audit`). 2.1의 90일은 그대로이고, 이 값이 더 짧으면 먼저 적용된다 |

지키는 조건:

- 값이 없거나 1 이상의 정수가 아니면 그 종류는 지우지 않는다. 세 값이 모두 없으면
  명령의 출력과 동작은 이전과 같다.
- 커넥터 대화인지는 제목만으로 정하지 않는다. 제목이 커넥터 문구로 시작하고, 실행이
  하나 이상 있고, 모든 실행이 커넥터가 만든 것이고, 모든 사용자 차례가 커넥터의 요청
  표시일 때만 커넥터 대화다. 사람이 제목을 같은 문구로 바꾼 대화는 남는다.
- 기간은 마지막 활동부터 센다: 대화 행의 `updated_at`, 가장 새 메시지, 실행 행의
  마지막 변경이 모두 기간보다 오래되어야 한다. 시각을 읽을 수 없는 행은 남긴다.
- 사용자가 지운 대화는 건드리지 않는다(30일 뒤 `app.conversation_purge`가 지운다).
  사람이 고정했거나 프로젝트에 넣은 대화도 남긴다.
- 끝나지 않은 실행이 있는 대화는 남긴다. PC 작업 행을 가진 저장소(큐를 쓰는 호스트에서는
  큐)에 "이 계정의 끝나지 않은 작업"을 묻는다(`oracle_mesh_owner_in_flight`). 답을 받지
  못하면 실행 행이 `pending`·`running`인 대화를 남기고, 작업 영수증이 달린 호출 기록도
  모두 남긴다.
- 한 트랜잭션은 400행까지 지우고, 지우는 문장마다 위 조건을 다시 확인한다. 한 대화의
  실행 행은 대화 행을 지우는 트랜잭션에서 한꺼번에 비운다. 한 번
  실행은 120초까지 일하고 남은 것은 다음 실행이 이어서 지운다(`left`가 1).
- 결과 줄은 `CHAT_CONNECTOR_RETENTION=ok detail={...}`이고 건수만 담는다.
  `PADIEM_CHAT_RETENTION_PURGE_DISABLED`는 이 단계도 함께 멈춘다.

6절 (a)의 `claw_run_history` 보관은 그대로다. 위 조건으로 지워지는 커넥터 대화의 실행
행도 글만 비우고 남긴다. 사용자가 영구 삭제한 대화와 같은 표시를 달고, 큐에 그 실행의
작업 기록을 비워 달라고 부탁한다. 큐가 답하지 못했거나 아직 끝나지 않은 작업은 다음 날
다시 묻는다. 표시가 없는 예전 기록과 PC 에 있는 파일은 건드리지 않는다.

DB 파일을 줄이는 일(VACUUM)은 코드에 없다. 지운 자리는 뒤의 쓰기가 다시 쓴다. 파일
크기를 줄이려면 운영 절차로 한 번 돌린다.

| 시험 | 확인하는 것 |
|---|---|
| `apps/padiem-chat/tests/test_connector_retention_261202.py` | 기간이 지난 커넥터 대화·원문·호출 기록 삭제, 사람이 나눈 대화 보존, 진행 중인 대화와 끝나지 않은 실행 보존, 설정 값이 없으면 무삭제, 사용자 삭제 30일 규칙 불변 |
| `apps/padiem-chat/tests/test_connector_retention_run_261202.py` | 짧은 트랜잭션, 읽은 뒤에 생긴 활동, 시간 한도, 동시에 두 번 실행, dry-run, 매일 도는 명령의 출력과 종료 코드 |
| `apps/padiem-chat/tests/test_mesh_owner_in_flight_261202.py`, `apps/padiem-mesh-queue/tests/test_owner_in_flight_261202.py` | 끝나지 않은 작업 읽기: 상태별 판정, 계정 범위, 큐 경계 |

### 7.1 PC 의 작업 폴더 (2026-12-03)

실행기가 작업마다 PC 에 만드는 작업 폴더(`Padiem-Shell-dsp_<16진수>`, 명령 콘솔을 돌리는 계정의 로컬 앱 데이터 아래)에는
출력 사본(`partial.bin`, `running.bin`, `stdout.txt`)이 남는다. 지우는 코드가 없어 작업이 쌓일수록 PC 디스크를 차지했다.
같은 PC 에서 다음 작업을 시작하는 스크립트가 오래된 끝난 폴더를 지운다. PC 업데이트는 필요 없다(스크립트는 작업마다 실행기가 보낸다).

기간은 위 표의 값을 그대로 쓴다. 실행기 프로세스가 읽으므로 **실행기 환경 파일에도** 같은 이름이 있어야 켜진다.

| 설정 값 (단위: 일) | 이 청소에서 하는 일 |
|---|---|
| `PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS` | 작업 폴더를 이 일수 뒤 지운다 |
| `PADIEM_CHAT_CONNECTOR_ORIGINAL_RETENTION_DAYS` | 작업 폴더는 저장된 원문의 PC 쪽 사본이라, 둘 다 있으면 더 짧은 값을 쓴다 |

값이 없거나 1 이상의 정수가 아니면 지우지 않는다(이전과 같은 스크립트가 PC 로 간다).

지우는 조건은 모두 맞아야 한다.

- 로컬 앱 데이터 바로 아래의 `Padiem-Shell-dsp_<16~64자리 16진수>` 이름(대소문자 구분, 이름 전체 일치)인 디렉터리.
- 링크(심볼릭 링크·정션)가 아니고, 안에 일반 파일만 있다(디렉터리·링크·읽기 전용 파일이 있으면 우리 폴더가 아니라고 보고 둔다).
- 작업이 끝났다: `stdout.txt`(작업자가 마지막에 만든다)나 `stopped`가 있거나, 영수증(`process.json`)의 pid·시작 시각과 같은 프로세스가 없다.
  영수증의 프로세스가 돌고 있으면 며칠이 지났어도 두고, 끝났다는 표시가 없거나 영수증을 읽을 수 없으면 둔다.
- 가장 새 파일이 기간보다 오래되었다.

지우기는 최선을 다하는 일이다. 끝났다는 표시 파일을 마지막에 지우므로 일부만 지워진 폴더도 다음 시작 때 이어서 지운다.
지우기가 실패하거나 시간 한도(작업 시작 한 번에 2초)가 차면 그 폴더는 두고 작업은 그대로 시작한다. 밀린 폴더는 다음 시작들이 나누어 지운다.
작업이 시작되지 않는 PC 의 폴더는 그대로 남는다.

| 시험 | 확인하는 것 |
|---|---|
| `apps/korean-ai-code-agent/tests/test_pc_job_folder_retention_261203.py` | 기간이 지난 끝난 폴더만 삭제(끝난 방식 셋과 빈 폴더), 기간 안·실행 중·끝 표시 없음·이름이 다른 폴더·링크·디렉터리나 읽기 전용 파일이 든 폴더는 그대로, 링크 대상 보존, 지우기가 실패해도 작업 성공과 이어서 지우기, 값이 없으면 무삭제, 시간 한도, 실행기 경로 |
