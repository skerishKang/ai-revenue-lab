# PC 업데이터 자가 복구 (#9496)

연결된 PC에서 업데이터 예약 작업이 없거나, 업데이터 파일이 서버에 고정된 값과 다르면 서버가 사람 손 없이 그 PC를 바로잡는다.
일반 사용자 PC(관리 PC 표시가 없는 PC)도 대상이다. 서버가 보내는 것은 정해진 한 동작뿐이다.

## 1. 지금 구조

### 원격 갱신 (refresh-updaters)

- 진입: `POST /api/admin/ops-pc-versions/refresh-updaters`, `pc_helper_registration_routes.admin_refresh_updaters`. 중앙 관리자만 부른다. 미리 보기(`dry_run`)와 실행이 있고, 실행은 미리 본 고정 해시(`source_sha256`)와 같을 때만 받는다.
- PC로 가는 명령: `pc_helper_registration.registration_command()`. 저장소에 있는 고정 문자열이고 요청 값이 들어가지 않는다. 길이는 약 3.3천 자다.
  1. 실행 계정이 SYSTEM(`S-1-5-18`)이 아니면 `reinstall_required:system_denied`를 출력하고 끝낸다.
  2. 설치 기록 `helper-status.json`이 없으면 `reinstall_required:status_missing`.
  3. 예약 작업 `\Padiem\PadiemUserHelperUpdater`가 있고 SYSTEM 소유이며 `update.ps1`의 SHA-256이 고정 값(`UPDATER_SHA256`)과 같으면 `skipped:already_current`.
  4. 작업이 실행 중이면 `failed:updater_running`.
  5. 아니면 시작 부분(`pc_helper_update.render_helper_updater_command`)을 돌린다. 릴리스 호스트에서 내용이 주소에 박힌 `update.ps1`을 받아 SHA-256이 고정 값과 정확히 같을 때만 `-Register`로 실행한다. `C:\ProgramData\PadiemHelperUpdater`에 파일을 두고 기동·로그온·6시간 주기의 SYSTEM 작업 하나를 등록한다.
  6. 등록 뒤에 파일 해시와 작업 존재를 다시 읽어 맞을 때만 `updated:registered`, 어긋나면 `failed:digest_unverified`. 예외는 `failed:registration_failed`와 위치 토큰.
- 실행 경로: `dispatch_oracle_mesh_command_intent(user_mode=False)`가 큐에 SYSTEM 명령 행을 만들고, 실행기가 MeshCentral의 `runcommand --reply`로 PC의 Mesh Agent(SYSTEM 서비스)에 보낸다. 영수증은 PC가 출력한 한 줄이다.
- 실행 계정: Mesh Agent의 SYSTEM. `user_mode=True`는 사용자 세션 도우미(일반 권한)다.

### "SYSTEM 권한 없음"은 어디서 정해지나

PC를 재서 나온 값이 아니다. 서버의 정책 판정이다.

- `mcp_gateway_execution._pc_system_mode_allowed`: 호출자가 전역 관리자이고 이 PC의 연결에 관리 표시(`managed_at`)가 있어야 참이다.
- `pc_helper_registration.plan_registration(system_allowed=...)`는 이 값이 참이 아니면 PC 상태를 보기 전에 `reinstall_required/system_denied`를 돌려준다. 관리자 화면 `registration_view`가 이 판정을 그대로 "자동 갱신 제외 · SYSTEM 권한 없음"으로 보여 준다.
- 따라서 이 표시는 "관리 PC가 아니다"라는 뜻이다. 그 PC의 예약 작업이 SYSTEM인지, 업데이터가 낡았는지는 이 표시로 알 수 없다.
- PC의 실제 상태는 도우미 보고(`updater_task_present`, `updater_source_present`, `updater_source_sha256`)로 본다. 보고는 작업 파일의 존재만 읽는다. 작업 소유자(SYSTEM 여부)는 보고에 없다.

### SYSTEM 정책이 걸린 자리

| 자리 | 조건 |
| --- | --- |
| 관리자 화면 갱신(`_execute`) | `_pc_system_mode_allowed` |
| MCP `pc_shell` 등 SYSTEM 도구 | `_pc_system_mode_allowed` |
| 관리 PC 자동 유지보수(`pc_helper_maintenance_host`) | 관리 표시, 단일 소유자, 관리자 승인, 소유자의 자동 갱신 설정, 롤아웃 단계, 점검 스위치 |
| 디스패치 함수 | 정책을 모른다. 유지보수 훅이 있으면 고정 갱신·설치 명령의 바이트 일치만 받는다 |

### Mesh Agent 실행의 권한과 제약

- 한 PC의 에이전트는 명령 자식 프로세스를 하나만 돌린다. 앞 명령이 살아 있으면 뒤 명령은 "already busy"를 받는다. 실행기는 PC마다 콘솔 줄 잠금을 쓴다.
- 명령은 Windows 명령줄 한도(32,767자) 안이어야 한다. 갱신 명령은 시작 부분만 보내고 스크립트 본문은 PC가 내려받는다(#9293).
- 출력은 코드 페이지 문제로 Base64 봉투에 담겨 돌아온다. 종료 코드는 못 읽을 수 있다(`no_exit_code`). 영수증 한 줄이 판정 근거다.
- 에이전트 파일 전송은 쓰지 않는다. 끊긴 전송이 파일을 붙잡아 교체를 막은 적이 있어서, 읽기는 짧은 PowerShell 명령으로 한다.
- 서버는 PC에 먼저 묻지 않는다(2026-12-01 결정, `docs/operations/PC_PROBE_OFF_20261201.md`). 도우미 보고는 사람이 화면을 열 때만 읽는다.

### 설치 프로그램이 예약 작업을 등록하는 방법

`scripts/pc_pairing/install-padiem-pc.ps1`의 `Register-PadiemHelperUpdater`와 원클릭 프로그램(`PadiemPcConnect`)은 같은 고정 시작 부분을 관리자 권한(UAC)으로 돌린다. 시험이 서버의 고정 값과 설치 프로그램의 값이 같음을 묶어 둔다. 등록이 실패하면 `update_registration_error`가 설치 기록에 남는다. 사용자 세션 도우미 작업은 일반 권한으로 따로 등록한다.

## 2. 설계 결정에 쓴 사실

1. 관리 PC가 아닌 PC도 이미 같은 Mesh 경로로 SYSTEM 명령이 갈 수 있다. 막는 것은 호출하는 쪽의 정책이다. 예외는 호출자 한 곳과 디스패치 문 한 곳에 좁히면 된다.
2. 새 연결은 승인된 폴더 없이 시작한다(`roots_json='[]'`). 기존 대상 해석(`_engine_pc_files_target`)은 승인된 폴더가 있는 연결만 받으므로, 일반 PC에는 쓸 수 없다. 갱신 명령은 사용자 폴더를 건드리지 않는다. 대상은 소유자 자신의 활성 연결과 그 노드로 정한다.
3. 서버가 PC에 먼저 묻지 않는 정책 때문에, 보내기 전에 보고를 읽지 않는다. 명령이 멱등이고 PC가 스스로 읽어 보고한다. 마지막으로 저장된 보고(나이와 무관)는 보낼 가치가 있는 PC를 고르는 데만 쓴다.
4. 보고는 사람이 볼 때만 갱신되므로, 복구가 증명된 뒤에도 저장된 보고는 한동안 옛 값이다. 복구 증명보다 앞선 보고의 결함은 결함으로 치지 않는다.

## 3. 자가 복구 동작 (정해진 한 동작)

범위는 `pc_updater_self_heal.py`의 머리말에 있다.

- 명령: `registration_command()`의 바이트. 서버가 보내는 값은 이것뿐이다. 보고·요청·행의 어떤 값도 명령 문자열에 들어가지 않는다(시험이 적대적 값으로 확인).
- 파일: 서버 코드에 고정된 `UPDATER_SHA256`과 정확히 같은 `update.ps1`만 받아 `C:\ProgramData\PadiemHelperUpdater`에 둔다. 작업은 이름 하나, SYSTEM, 정해진 주기.
- SYSTEM이 아닌 계정 소유의 같은 이름 작업은 작업이 없는 것으로 보고 SYSTEM으로 다시 등록한다(SID로 판정).
- 통로: `dispatch_oracle_mesh_command_intent(updater_self_heal=True)`. 이 표지가 있으면 고정 갱신 명령의 바이트 일치, SYSTEM 모드, 소유자 요청, 확인 표시, 5분 유효, 유지보수 재확인 훅, 소유자 연결에서 만든 대상을 모두 요구하고, 도우미 설치 명령은 받지 않는다. 배포 지도로 대상을 찾는 길도 닫혀 있다.
- 보내는 조건(모두 서버가 정한 사실):
  - 스위치 `PADIEM_PC_UPDATER_SELF_HEAL_ENABLED`가 켜져 있다(기본 꺼짐, 다른 두 갱신 스위치와 독립).
  - 관리 표시가 없는 PC이고, 활성 연결의 계정이 하나이며, 그 연결의 자동 갱신 설정(#8204, 기본 켬)이 켜져 있다.
  - 연결 중이다(메시센트럴 연결 영수증, PC에 묻지 않음).
  - 저장된 보고가 "최신(고정 해시와 작업 있음)"도 "도우미 미설치"도 아니다. 결함이거나 아는 것이 없다.
  - 이 PC가 이 고정 값에 대해 복구를 증명한 적이 없거나, 증명 뒤의 보고가 결함을 다시 보인다.
  - 시도 한도 안이고 앞 시도에서 한 시간이 지났다.
- 증명: 명령이 PC 안에서 고정 파일과 SYSTEM 작업을 다시 읽고 `updated:registered` 또는 `skipped:already_current`를 출력한 영수증이 증명이다. 영수증은 유지보수 저널(`pc_helper_maintenance_jobs`)로 대조한다.
- 시도: PC와 고정 값마다 최대 5번. 시도 번호마다 시도 표(`pc_helper_auto_attempts`)의 키가 다르다(고정 값과 번호로 만든 해시). 접촉 뒤에는 같은 키를 다시 열지 않는 표의 규칙을 그대로 두고, 재시도를 다음 번호로 한다. 새 고정 값은 새 한도를 받는다. 마이그레이션은 없다.
- 동시에 진행하는 PC 수의 한도(3)는 관리 PC 유지보수와 같이 쓴다.

### 감사 기록

`ops_audit_log`에 행동 이름 `helper_self_heal_*`로 남는다. 상세에 `lane`, 고정 값 해시(`source_sha256`), 시도 번호가 들어간다. 대상은 PC 식별자의 끝 6자리다.

| 행동 | 때 |
| --- | --- |
| `helper_self_heal_evidence_defect` / `_evidence_unknown` | 보내기로 정한 근거(저장된 보고가 결함이었는지, 몰랐는지) |
| `helper_self_heal_selected` | 디스패치 직전 재확인까지 마친 뒤 |
| `helper_self_heal_dispatched` | 큐에 행이 만들어진 뒤 |
| `helper_self_heal_verified` 또는 실패 이유 | 영수증으로 정해진 결과 |

감사 기록을 못 쓰면 명령을 만들지 않는다.

### 실패 표시와 재시도

- 관리자 화면 "업데이터 갱신" 열: 관리 표시가 없는 PC가 스위치 켜짐에서 "자가 복구 대기 · 이유", "응답 대기 중", "갱신 완료", "실패 · 이유 · 다음 주기에 다시 시도", "실패 · 이유 · 재시도 한도 도달", "재설치 필요 · 이유"로 보인다. 스위치가 꺼져 있으면 지금 문구("자동 갱신 제외 · SYSTEM 권한 없음")가 그대로다.
- 실패는 한 시간 뒤 이후 라운드에서 다음 번호로 다시 보낸다(명령이 멱등이라 불확실한 결과도 다시 보내도 된다). 한도에 닿거나 재설치가 필요한 PC(`status_missing`, `system_denied`)는 운영 알림을 한 번만 보낸다. 중간 재시도는 알리지 않고 감사에만 남는다.
- 사용자에게는 아무것도 묻지 않고 아무것도 보이지 않는다.

### 켜는 순서와 라운드

자가 복구 라운드는 도우미 점검 스위치(`MESH_QUEUE_PC_PROBE`) 없이 자신의 스위치만으로 설치된다. 점검이 꺼져 있으면 관리 PC 유지보수는 쉬고(PC에 먼저 묻는 길이기 때문), 자가 복구만 돈다. 라운드 주기는 유휴 900초, 진행 중 60초다.

## 4. 남은 한계

- 보고가 작업 소유자를 읽지 않으므로, 고정 해시의 파일이 있고 작업이 다른 계정 소유인 PC는 서버가 결함으로 알아보지 못한다. 그런 PC는 저장된 보고가 "최신"이라 보내지 않는다. 보내기만 하면 명령이 바로잡는다. 후속으로 보고에 작업 소유자 사실을 더하려면 실행기·보고 검증·큐 저장 순서로 배포가 필요하다.
- 승인된 폴더가 없는 연결도 대상이지만, 연결 계정이 둘 이상인 공유 PC는 소유자를 하나로 정할 수 없어 건너뛴다.
- 도우미가 설치되지 않은 PC는 이 동작이 고칠 수 없다(`status_missing`). 신규 설치는 별도 스위치의 별도 동작이다.
- 영수증이 없는 채 끝난 시도(응답 시간 초과)도 다시 보낸다. 명령이 같은 고정 파일과 작업을 확인하는 멱등 동작이기 때문이다.
