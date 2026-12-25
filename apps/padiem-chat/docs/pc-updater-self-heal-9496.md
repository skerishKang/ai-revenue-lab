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

### 보낼 수 없는 PC는 한 시간에 한 번만 본다

공유 PC(연결 계정이 둘 이상), 소유자 없음, 연결 없음, 소유자가 자동 갱신을 끔, 이미 최신, 도우미 미설치, 재설치 필요, 시도 한도 소진, 재시도 간격 대기, 소유자 세션 없음은 몇 시간 동안 그대로인 판정이다. 이런 PC는 판정을 내린 때부터 한 시간(`RETRY_AFTER`) 동안 읽지 않고, 라운드 로그 한 줄도 그때만 남긴다. 판정이 바뀌면 줄이 바로 나온다. 연결 끊김과 일시적 거절(`offline`, `reservation_denied` 등)은 묶지 않아서, PC가 돌아오면 다음 라운드에 복구한다. 로그는 같은 판정이 반복되면 PC마다 한 시간에 한 줄이다. 묶음은 서버 프로세스 메모리에 있고, 재시작하면 한 번 더 읽는다.

## 4. 남은 한계

- 보고가 작업 소유자를 읽지 않으므로, 고정 해시의 파일이 있고 작업이 다른 계정 소유인 PC는 서버가 결함으로 알아보지 못한다. 그런 PC는 저장된 보고가 "최신"이라 보내지 않는다. 보내기만 하면 명령이 바로잡는다. 후속으로 보고에 작업 소유자 사실을 더하려면 실행기·보고 검증·큐 저장 순서로 배포가 필요하다.
- 승인된 폴더가 없는 연결도 대상이지만, 연결 계정이 둘 이상인 공유 PC는 소유자를 하나로 정할 수 없어 건너뛴다.
- 도우미가 설치되지 않은 PC는 이 동작이 고칠 수 없다(`status_missing`). 신규 설치는 별도 스위치의 별도 동작이다.
- 영수증이 없는 채 끝난 시도(응답 시간 초과)도 다시 보낸다. 명령이 같은 고정 파일과 작업을 확인하는 멱등 동작이기 때문이다.

## 5. 운영 첫 실행에서 나온 결함: 설치 기록을 ANSI로 읽는 고정 업데이터

운영에서 스위치를 켠 첫 실행에서 한 PC의 영수증이 실패했다. 서버 로그의 원인 토큰은 `unexpected_argumentexception_305_convertfromjson`이다.

### 토큰의 뜻

`<원인>_<줄번호>_<명령이름>`이다. `registration_command()`의 catch 블록이 예외 형식 이름(`ArgumentException`), 던진 줄(`InvocationInfo.ScriptLineNumber`), 그 줄의 명령(`ConvertFrom-Json`)으로 만든다. 고정 명령에는 `ConvertFrom-Json`도 둘째 줄도 없으므로 305번째 줄은 고정 명령이 받아 실행하는 `update.ps1`(서버 고정 해시 `UPDATER_SHA256`의 바이트) 안이다. 그 줄은 `Read-UpdateStatus` 안의 설치 기록 읽기다.

    $s = Get-Content -LiteralPath $script:Status -Raw | ConvertFrom-Json

### 원인

- `-Encoding` 없이 읽는다. Windows PowerShell 5.1은 바이트 순서 표식이 없는 파일을 시스템 ANSI 코드 페이지(한국어 Windows는 cp949)로 읽는다.
- `helper-status.json`을 쓰는 곳(설치 스크립트, 원클릭 프로그램, 파이썬 도우미, `update.ps1`의 `Write-AtomicJson`)은 모두 표식 없는 UTF-8로 쓰고, 한글을 그대로 둔다(`ConvertTo-Json`은 한글을 이스케이프하지 않는다). 계정 이름(`user`)이나 공유 폴더 이름에 한글이 있으면 cp949로 잘못 풀리면서 닫는 따옴표가 사라져 JSON이 깨지고 `ArgumentException`이 난다.
- 같은 방식으로 읽는 곳이 더 있다. 설치 기록(`Set-RunNote`, `Set-RunFailure`, `Read-UpdateStatus`)과 되돌림 저널(설치 기록 사본을 담는다)이다. 정책 파일과 어긋남 기록은 ASCII뿐이라 영향이 없다.
- 기존 시험은 실제 `powershell.exe`(5.1)를 썼지만 설치 기록 시험 값에 한글이 없었다. PowerShell 7은 UTF-8을 기본으로 읽으므로 7에서 시험했다면 통과한다.

### 재현 (실제 Windows PowerShell 5.1, cp949)

`tests/test_9496_updater_status_encoding.py`가 고정 `update.ps1`의 `Read-UpdateStatus`를 실제 catch 블록과 함께 돌린다.

| 설치 기록 | 결과 |
| --- | --- |
| ASCII | 읽힘 |
| 한글, 바이트 순서 표식 있음 | 읽힘 |
| 한글, 표식 없음(모든 쓰는 곳의 형태) | `unexpected_argumentexception_305_convertfromjson` (운영 영수증과 같은 토큰) |
| 잘린 JSON, NUL로 채워진 파일 | 같은 토큰(토큰만으로는 못 가른다) |
| 빈 파일, 공백, `null` | `invalid_install_record_307_` |
| 대소문자만 다른 중복 키 | `unexpected_invalidoperationexception_305_convertfromjson` |

한글 음절 11,172개를 표식 없는 UTF-8 기록의 문자열 끝에 넣어 5.1로 읽으면 10,997개(98.4%)가 실패한다. 표식을 붙이거나 `-Encoding UTF8`로 읽으면 0개, PowerShell 7은 0개다. 305번째 줄에 `-Encoding UTF8`만 붙인 사본에서는 같은 기록이 읽힌다.

### 영향 범위

- 업데이터가 예약 주기마다 `Read-UpdateStatus`를 거치므로, 이런 PC는 스스로 갱신하지 못한다. 등록 시점(`Register-HelperUpdater`)에서도 같은 읽기로 실패한다.
- 서버가 보는 상태 보고는 실행기의 JS가 읽어 문제가 없다. 그래서 서버에는 "도우미 설치됨, 낡은 버전"으로 보인다.
- 대상은 설치 기록에 한글이 든 PC다. 한글 Windows 계정 이름이 가장 흔하다. 측정은 cp949(한국어 Windows)에서 했고 다른 코드 페이지는 측정하지 않았다.
- 영수증 토큰은 잘린 파일과도 같다. 현장에서 파일을 읽기 전용으로 확인해야 한다(아래).

### 고정 값 갱신 절차 (아래 "처리 결과"에서 수행했다)

`update.ps1`은 서버 고정 해시로 묶여 있어 고치는 일이 곧 고정 값을 바꾸는 일이다. 절차는 다음과 같다.

1. `pc_helper_update.py`의 스크립트에서 설치 기록과 되돌림 저널을 읽는 줄(`Set-RunNote`, `Set-RunFailure`, `Read-UpdateStatus`, 저널 읽기)에 `-Encoding UTF8`을 붙인다.
2. 새 바이트의 SHA-256을 `UPDATER_SHA256`에 쓰고 `python pc_helper_update.py --emit <경로>`로 그 바이트를 낸다(핀이 낡으면 `UPDATER_PIN_STALE`로 거절한다).
3. 기존 업데이터 릴리스 순서를 따른다. 새 해시 주소(`pc-helper-updater/<새 해시>/update.ps1`)에 올리고, 서빙되는 바이트를 확인한 다음에 새 핀이 든 서버를 배포한다. 옛 해시 객체는 지우지 않는다(이미 받은 설치 프로그램이 쓴다).
4. 같은 핀을 담은 곳을 맞춘다. `scripts/pc_pairing/install-padiem-pc.ps1`의 `Register-PadiemHelperUpdater` 블록(주소와 해시), 고정 명령 신원 값 시험(`test_8772_attempt_key`의 `PINNED_IDENTITY`).
5. `pc_helper_update.py`는 원클릭 프로그램 시드의 입력이다. 바이트가 바뀌면 `PC_PAIRING_CONNECT_EXE_SEED`가 어긋나므로 `scripts/pc_pairing/build-connect-exe.ps1`(`CONNECT_EXE_REPRODUCIBLE=1`)로 다시 빌드해 나온 SEED·SHA256·BYTES·PAYLOAD만 `pc_pairing_connect_exe_asset.py`와 `docs/operations/PC_CONNECT_EXE_20261028.md`에 기록한다(손으로 맞추지 않는다). 이미 내려받은 옛 프로그램은 옛 핀을 쓴다.
6. 이 시험 파일의 특성 시험과 `xfail(strict)` 시험이 새 핀에서 뒤집힌다. 그때 표식과 특성 시험을 지운다. 한글 설치 기록을 읽는 시험을 `apps/claw-connect/tests`의 실제 5.1 시험에도 더한다.
7. 기존 PC의 복구 경로: 자가 복구 명령이 새 핀의 `update.ps1`을 내려받아 등록한다(새 스크립트가 도므로 읽기가 성공한다). 이미 낡은 업데이터가 등록된 PC는 서버의 `PC_HELPER_UPDATER_SELF_REFRESH` 스위치가 켜져 있으면 다음 실행에서 스스로 새 파일로 바꾼다(그 읽기보다 먼저 일어난다). 새 핀은 시도 한도도 새로 받는다.

### 현장 확인 (읽기 전용, 값은 출력하지 않는다)

해당 PC에서 다음 값만 본다. 한글이 든 표식 없는 기록이면 `bom=False`, `nonascii`가 0보다 크고, `utf8_parse=ok`, `ansi_parse=fail`이다. `utf8_parse=fail`이면 파일이 잘렸거나 깨진 것이므로 다른 원인이다.

    $f = Join-Path $env:ProgramData 'Padiem\helper-status.json'
    $b = [IO.File]::ReadAllBytes($f)
    'len=' + $b.Length + ' bom=' + (($b.Length -ge 3) -and $b[0] -eq 0xEF -and $b[1] -eq 0xBB -and $b[2] -eq 0xBF) +
      ' nonascii=' + @($b | Where-Object { $_ -gt 127 }).Count + ' nul=' + @($b | Where-Object { $_ -eq 0 }).Count
    try { $null = [Text.Encoding]::UTF8.GetString($b).TrimStart([char]0xFEFF) | ConvertFrom-Json; 'utf8_parse=ok' } catch { 'utf8_parse=fail' }
    try { $null = Get-Content -LiteralPath $f -Raw | ConvertFrom-Json; 'ansi_parse=ok' } catch { 'ansi_parse=fail' }

### 처리 결과 (#9496 후속)

위 절차를 수행했다. 고친 읽기, 옛 핀과 새 핀, 바뀐 고정 값은 다음과 같다.

- 읽기: 설치 기록 세 곳(`Set-RunNote`, `Set-RunFailure`, `Read-UpdateStatus`)과 되돌림 저널을 `Read-UpdateRecord`로 바꿨다. 이 함수는 `-Encoding UTF8`로 읽고, 읽지 못하면 이유를 한 낱말로 말한다: `install_record_empty` / `_encoding`(UTF-8 글이 아님) / `_truncated` / `_unreadable`, 저널은 `update_journal_*`. 모양이 틀린 기록은 예전 낱말(`invalid_install_record`)을 그대로 쓴다. 정책 파일과 어긋남 기록은 ASCII뿐이라 그대로 두었다. 쓰는 쪽은 그대로 표식 없는 UTF-8이고, 표식 있는 옛 파일도 읽힌다.
- 핀: `UPDATER_SHA256`이 `dc7336512079a1ce1c2c919add7fb10944198e6a569c8a4fb1819e270a79b328`에서 `e62124f57b4c33b86178638caa13e9866155333685648fca1e480d8dd278f9a1`로 바뀌었다(55,574바이트). 같은 값을 `install-padiem-pc.ps1` 블록(주소와 해시)이 쓰고, 고정 명령 신원 값(`test_8772_attempt_key`)은 다시 계산했다.
- 원클릭 프로그램: 시드 입력(`pc_helper_update.py`)이 바뀌어 `build-connect-exe.ps1`로 다시 빌드했다(같은 소스를 두 번 빌드해 바이트가 같음을 확인). 나온 SEED와 SHA256만 `pc_pairing_connect_exe_asset.py`, 이 기록 문서, `test_connector_uninstall_261103`에 적었다.
- 시험: 이 파일의 특성 시험과 `xfail(strict)`는 새 핀에서 뒤집혀 정리했고, 지금은 한글 기록을 읽는 시험이다. `apps/claw-connect/tests/test_9496_updater_korean_record.py`가 한글 계정 이름과 한글 공유 폴더 이름을 표식 있음, 없음으로 실제 5.1에서 읽고 다시 쓰는 것까지 확인한다.
- 올릴 파일: `python apps/padiem-chat/app/pc_helper_update.py --emit <경로>`가 내는 바이트를 새 해시 주소에 올리고, 서빙되는 바이트를 확인한 뒤 서버를 배포한다. 옛 해시 객체는 지우지 않는다.

### 깨진 설치 기록 되살리기 (2026-12-25)

설치 기록이 깨지면 업데이터가 `invalid_install_record` 등으로 매번 멈췄다. 이제 설치된 파일이 온전하면 기록을 다시 쓰고 그 실행을 이어 간다(`Restore-InstallRecord`).

- 되살리는 경우: 기록이 비었거나, 잘렸거나, JSON이 아니거나, UTF-8이 아니거나, 내용이 설치된 상태가 아닐 때.
- 모두 맞아야 한다: 폴더, 도우미, 문서 파서, 매니페스트, 기록 파일이 잠금 검사를 통과한다. 도우미와 파서의 해시가 설치된 매니페스트와 같다. 도우미 예약 작업이 설치기가 만든 모양이고, 그 안에서 기기 번호를 읽을 수 있다. 끝나지 않은 교체 작업이 없다.
- 하나라도 다르면 예전 낱말 그대로 멈춘다. 기록 파일이 아예 없거나, 매니페스트 없이 도우미만 설치된 PC도 예전처럼 멈춘다.
- 로그에 `step=record result=install_record_restored` 한 줄이 남는다. 되살리지 못하면 그 까닭이 `step=record`로 남는다.
- 핀은 `e62124f57b4c33b86178638caa13e9866155333685648fca1e480d8dd278f9a1`에서 `05c7acea7033ae49064db46b43a5096450e81c2752a44d2e6fcbad2a945a6730`로 바뀌었다(57,311바이트). 올리는 순서는 위 "고정 값 갱신 절차" 3번과 같다.

### 회원의 선택, 끝난 결과, 꺼진 도우미 (2026-12-25)

위 되살리기와 한 번에 게시한다. 게시할 핀은 아래 값 하나다.

- 회원의 선택을 먼저 읽는다: 자동 업데이트를 껐는지를 새 판을 묻기 전에 읽어 `policy.json`과 설치 기록(`auto_update`)에 남긴다. 예전에는 도우미와 문서 파서를 함께 내는 판에서 최신이면 읽지 않고 끝나, 로그인 전 부팅 때 끈 값을 몰랐다. 도우미가 쉬기를 기다린 뒤 바꾸기 직전에도 한 번 더 읽어, 그사이 껐으면 바꾸지 않는다.
- 끝날 때마다 결과를 적는다: 이미 실패한 판이라 다시 시도하지 않을 때는 그 실패를, 깔 것이 없을 때는 `current`를 적는다. 받을 수 있다던 새 판이 더는 없으면 `update_available_version`을 지운다. 도우미만 있던 옛 판에서 끊긴 교체를 치우는 길은 그대로 두었다.
- 고치기는 기록된 버전보다 낮은 판을 깔지 않는다: 서버가 낮은 판을 주면 기록된 버전의 공식 파일로 고친다. 그 파일을 확인할 근거가 기록에 없으면 `drift_repair_unavailable`로 멈춘다. `-Force`도 같다.
- 꺼진 도우미를 켠다: 잘 끝난 실행 뒤에, 도우미를 쓰는 계정이 로그인해 있고 도우미가 돌고 있지 않으면 한 번 시작한다. 예약 작업이 "사용 안 함"이거나, 끝나지 않은 교체 작업이 있거나, 도우미 파일이 기록과 다르면 시작하지 않는다. 로그에 `step=restart` 한 줄이 남는다. 교체를 위해 도우미가 끝난 뒤 교체를 미루고 끝난 실행도 이 길로 도우미를 다시 켠다.
- 끊긴 교체를 되돌린 뒤 예약 작업을 다시 켠다: 묶음 교체 도중 실행이 끊기면 도우미 예약 작업이 "사용 안 함"으로 남았고, 다음 실행은 파일만 되돌렸다. 그래서 다음 판이 나올 때까지 도우미가 켜지지 않았다. 이제 되돌린 뒤 예약 작업을 다시 켠다.
- 핀은 `05c7acea7033ae49064db46b43a5096450e81c2752a44d2e6fcbad2a945a6730`(게시하지 않음)에서 `4e744f373f73aad53442ad43d69b7538cb8f7af7c5b46802a0e4dc10d4e1f803`로 바뀌었다(58,480바이트).

### 이미 설치된 PC의 도우미도 1분 안에 다시 켠다 (2026-12-25)

- 예전 설치가 만든 도우미 예약 작업은 로그인할 때만 도우미를 켰다. 업데이터가 실행될 때 한 번 1분 트리거를 더하고, 두 번째 도우미를 막는 설정(`IgnoreNew`)과 실행 시간 제한 없음을 맞춘다(`Add-HelperComeBack`). 이미 그 모양이면 아무것도 바꾸지 않는다. 바꾸지 못해도 업데이트는 계속하고 로그에 `step=task result=come_back_failed` 한 줄이 남는다.
- `Mesh Agent` 서비스가 없는 PC는 제품을 지운 PC다. 남은 예약 작업을 바꾸지도 지우지도 않는다.
- 업데이터는 도우미가 끝나기를 기다리기 전에 예약 작업을 끈다. 전에는 기다린 뒤에 꺼서, 그사이 1분이 되면 도우미가 다시 켜져 그 회차가 `deferred`로 끝날 수 있었다.
- 끄기 전에 업데이터 폴더에 빈 파일 `helper-off`를 남기고, 다시 켜면 지운다. 기다리는 도중 전원이 꺼지는 등으로 실행이 끊기면 다음 실행이 이 파일을 보고 예약 작업을 다시 켠다. 이 파일이 없는데 꺼져 있는 작업은 누가 일부러 끈 것이므로 그대로 둔다.
- 파일 교체 도중 끊긴 실행이 남긴 `.stage` 파일은 다른 준비 파일과 같은 규칙으로 치운다(폴더가 잠겨 있고, 주인이 SYSTEM이나 관리자이고, 일반 사용자가 쓸 수 없는 파일만). 전에는 이 파일이 있으면 그 뒤 실행이 모두 `unexpected_staging_file`로 멈췄다. 도우미만 있는 옛 판에서 이름을 바꾸는 도중 끊겨 도우미 파일이 없으면 이전 파일을 제자리로 돌려놓고 저널대로 마무리한다.
- 핀은 `4e744f373f73aad53442ad43d69b7538cb8f7af7c5b46802a0e4dc10d4e1f803`에서 `83dd4175ba95e86dab6e0b2d38e324fa962e02ae56dcbe390968ec40aeffb7b0`로 바뀌었다(59,882바이트). 올리는 순서는 위 "고정 값 갱신 절차" 3번과 같다.
