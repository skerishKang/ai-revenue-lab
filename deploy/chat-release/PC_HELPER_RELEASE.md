# PC 도우미 묶음 릴리스: rc6 / 배포 434

> 이 문서는 배포 절차이지 배포 명령의 실행 기록이 아니다. 코드 병합이나 서버 배포만으로 PC 설치 파일이 자동 교체되었다고 판정하지 않는다. 모든 외부 게시·설정 변경·관리 대상 전환은 운영자의 별도 승인 후 수행한다.

## 원본에서 설치 확인까지의 코드 경로

| 단계 | 위치·함수·줄 | 사람 작업 |
| --- | --- | --- |
| 원본과 단일 버전 | `apps/claw-connect/claw_connect/__init__.py:17-18` (`CONNECT_VERSION`); `claw_connect/user_session_helper.py` (실행 원본) | 변경 검토 |
| 도우미 EXE 빌드 | `apps/claw-connect/build-windows-helper.ps1:24-26,63-105` (버전 판독, PyInstaller, SHA-256 빌드 영수증) | 새 CI 후보 작업은 자동; 실제 게시용 빌드는 별도 |
| 문서 파서 EXE 빌드 | `apps/claw-connect/build-windows-document-parser.ps1:15-17,63-77` (동일 버전, `--version`, SHA-256) | 위와 동일 |
| 한 버전의 manifest 조립 | `apps/claw-connect/assemble-windows-pc-helper-release.ps1:12-14,25-34,40-61` (영수증·버전 검증, 2 EXE 해시, `pc-helper-manifest.json`) | 후보는 자동, 운영 산출물은 별도 검증 |
| 세 자산 게시 | `apps/claw-connect/release-windows-paired-helper.ps1`와 게시 단계 `release-windows-paired-publish.ps1` (`-Publish`에서만 R2 게시, 업로드 뒤 공개 주소의 바이트 검증, 이미 올라간 파일 건너뛰기; URL·세 해시 영수증 반환) | **필수**: 운영자 승인, 게시 권한, 불변 버전 경로 확인 |
| 호스트의 버전·해시 설정 | `apps/padiem-chat/app/local_cpython.py:463-476` (`_install_pc_helper_release_pins`) | **필수**: 네 환경변수 설정과 서버 재시작/배포 |
| 서버의 버전 제안 | `apps/padiem-chat/app/pc_helper_version_routes.py:28-76` (`helper_manifest`, `pc_helper_version`), `pc_helper_pair_release.py:20-61` | 설정이 없거나 쌍 해시 중 하나만 있으면 거절 |
| 단계별 대상 선정 | `apps/padiem-chat/app/pc_helper_rollout.py` (`stored_plan`, `adopt_plan`, `offer`, `updater_offer`); `pc_helper_version_routes.py` (`admin_change_rollout`, 후보 채택과 단계 변경) | **필수**: 이미 기록된 단계와 대상 확인·승인 |
| 서버의 관리 대상 갱신 판단 | `apps/padiem-chat/app/pc_helper_maintenance.py:58-113,116-171` (`admit_maintenance`, `maintenance_candidate`); `pc_helper_maintenance_host.py:367-412,527-625,752-793,834-875` | 환경 스위치·관리자/사용자 권한과 관측값이 필요 |
| PC 자체 갱신 확인 | `apps/padiem-chat/app/pc_helper_update.py:409-424,562-587,740-787,884-910` (`Get-Manifest`, `Update-Permitted`, `Invoke-HelperUpdate`, `Register-HelperUpdater`) | 사용자 자동 갱신 동의; 기동·로그온·6시간 예약 확인 |
| 묶음 내려받기·검증·교체 | `apps/padiem-chat/app/pc_helper_paired_update.py:27-55,120-170,186-242` (`Assert-PairedManifest`, `Invoke-PairedUpdate`, 후보 해시·manifest·재제안 검증, 원자적 교체 및 되돌리기) | 정상 시 자동; 오류 시 운영 확인 |
| 설치 상태 수집·보고 | `apps/korean-ai-code-agent/src/kagent/local_agent_mesh_helper_ready.py:60-151,191-219,245-328,464-760` (`AGENT_HELPER_READY_JS`, `MeshHelperReadyReporter`, `HelperStatusReadFallback`); `apps/padiem-chat/app/mesh_device_helper_ready_routes.py:27-65` (`mesh_device_helper_ready_report`) | 관측 스위치·활성 연결 필요; 보고만으로 설치를 주장하지 않음 |

`apps/padiem-chat/app/pc_pairing_connect_exe_asset.py:1-26,985-999`의 **연결 시작 프로그램**은 `scripts/pc_pairing/build-connect-exe.ps1`에서 별도로 생성한 고정 EXE이다. 도우미 rc6 원본으로부터 다시 만드는 대상이 아니며, 해당 파일의 해시를 도우미 해시로 사용하면 안 된다.

## 코드 연결 상태와 남아 있는 수동 경계

1. 기존 `.github/workflows/claw-connect-contract-tests.yml:23-50,121-177`은 변경된 도우미 원본으로 Windows **도우미 EXE만** 시험 빌드한다. 문서 파서 EXE·묶음 manifest·보관 가능한 후보 산출물은 만들지 않는다. 또한 PR 및 수동 실행만 있고 main push 트리거는 없다.
2. 새 `.github/workflows/pc-helper-release-candidate.yml`은 관련 원본 변경(PR·main push) 및 수동 실행에서 **세 파일을 한 번에 빌드**하고, 원본 버전·파일 크기·SHA-256·manifest 영수증을 검증한 뒤 CI 산출물로 보관한다. 이 작업에는 게시 권한·비밀값·운영 서버 접근이 없으며 EXE를 설치하거나 전송하지 않는다.
3. **게시 자체는 여전히 의도적으로 수동**이다. `release-windows-paired-helper.ps1`은 `-Publish`가 없으면 R2에 올리지 않는다. 새 CI 산출물의 해시를 실제 게시용 빌드와 무조건 같다고 가정하지 말고, 게시된 바이트를 운영용 영수증과 각각 대조한다.
4. 서버는 `CONNECT_VERSION`을 읽어 자동으로 URL을 변경하지 않는다. 아래 네 환경변수 중 한 값이라도 이전 버전을 가리키면 새 버전 제안이 나오지 않거나 manifest가 거절된다. **환경변수 이름과 설정됨/비어 있음 상태만** 배포 기록에 남긴다.
5. 예약 갱신의 사용자 허용은 별도이다. PC의 `AutoUpdate`가 꺼져 있으면 `update_available_version` 알림만 표시되고 사용자가 그 버전을 허용해야 갱신된다. 사용자 허용이 켜져 있어도 예약 주기는 기동·로그온·6시간이므로 **서버 배포 1시간 안에 자동 갱신 완료를 보장하지 않는다**.
6. 서버가 관리 대상을 찾아 즉시 유지보수를 시도하려면 `PADIEM_PC_HELPER_AUTO_UPDATE_ENABLED`, `MESH_QUEUE_PC_PROBE`, 관리 대상 표시, 단일 연결 소유자, 관리자 승인, 실제 소유자 세션과 동의, 롤아웃 단계가 모두 맞아야 한다. 신규 설치에는 `PADIEM_PC_HELPER_AUTO_INSTALL_ENABLED`도 필요하다. 관리 표시가 없는 PC의 업데이터 자가 복구는 이 스위치들과 독립인 `PADIEM_PC_UPDATER_SELF_HEAL_ENABLED`(기본 꺼짐)로 켠다. 설명과 켜기 전 확인은 `apps/padiem-chat/docs/pc-updater-self-heal-9496.md`. 기존 도우미의 정상 `rc5 → rc6`은 주로 PC의 고정 예약 갱신 경로를 따른다. **`pc_maintenance_candidate=already_current`는 최신 rc6 설치 증명이 아니라 고정 업데이터 유지보수 후보가 없다는 뜻일 수 있다.**

## 배포 434: rc6 수동 이행 순서

1. **버전 기준 고정**: 배포하려는 저장소 커밋과 `CONNECT_VERSION=0.3.0-rc6`을 확인한다. 새 CI의 Windows 묶음 빌드가 이 버전의 PR 또는 main 커밋에서 통과하고 세 산출물(`padiem-user-helper.exe`, `padiem-document-parser.exe`, `pc-helper-manifest.json`)을 보관했는지 확인한다. rc6가 이미 main에 있을 때 새 워크플로를 나중에 병합했다면 **main 대상 수동 workflow_dispatch**로 해당 버전을 빌드해야 한다.
2. **사람이 게시 승인**: 게시 인증이 설정되어 있는지 값 없이 점검한다. 새 빈 출력 폴더에서 `apps/claw-connect/release-windows-paired-helper.ps1 -OutRoot <작업별 출력 위치> -Publish`를 검토 후 별도로 실행한다. 이 명령은 게시용 빌드를 다시 수행하며, 동일 버전 경로에 다른 바이트가 있으면 `immutable_release_conflict`로 중지한다. 실패를 덮어쓰기나 강제 재게시로 풀지 않는다. 같은 버전으로 다시 실행하면 버킷에 이미 있는 파일은 건너뛰고 나머지만 올린다. 이미 있는지는 공개 주소가 아니라 버킷을 직접 읽어 판단한다: 아직 없는 경로를 공개 주소로 요청하면 엣지가 그 404를 `max-age=14400` 헤더와 함께 캐시해(2026-12-20 실측에서는 몇 분 뒤 풀렸다) 뒤따르는 업로드가 한동안 보이지 않기 때문이다. 버킷 조회가 "키 없음"이 아닌 다른 오류로 끝나면 `release_existing_digest_unavailable`로 멈추고 올리지 않는다. 업로드 뒤 공개 확인은 5초 간격 최대 36회씩 두 단계다. 먼저 일회용 쿼리(`?pc_check=<난수>`, 요청마다 다른 캐시 키)로 원본 응답의 해시를 보고, 맞으면 PC가 받는 원래 주소의 해시를 본다. 어느 단계든 끝까지 404이면 `paired_served_uploaded_but_not_visible`로 멈춘다(업로드는 됐고 공개 확인만 실패). 내려받은 해시가 다르면 재시도 없이 `paired_served_digest_mismatch`로 멈춘다.
3. **게시된 내용 검증**: 반환 영수증의 `version`, `helper_url`, `helper_sha256`, `parser_sha256`, `manifest_sha256`을 검토한다. 실제 원격에서 받은 세 파일의 SHA-256이 manifest와 일치하고 버전 경로가 `pc-helper/0.3.0-rc6/`인지 확인한다.
4. **서버 핀 변경 준비**: 아래 네 설정은 한 릴리스의 영수증에서 **함께** 설정한다. 기존 정상 버전의 4개 핀과 운영 승인 기록은 별도 안전한 장소에 보관한다. 민감한 값은 PR·로그·채팅에 출력하지 않는다.
   - `PC_USER_HELPER_INSTALL_URL` — rc6 도우미 EXE URL
   - `PC_USER_HELPER_SHA256` — rc6 도우미 EXE SHA-256
   - `PC_USER_HELPER_PARSER_SHA256` — 같은 버전 문서 파서 EXE SHA-256
   - `PC_USER_HELPER_MANIFEST_SHA256` — 같은 버전 manifest SHA-256
5. **업데이터 바이트 분기**: 이번 변경이 도우미 `user_session_helper.py`와 `CONNECT_VERSION`뿐이고 `pc_helper_update.py`·`pc_helper_paired_update.py`가 동일하면 업데이터 `UPDATER_SHA256`을 무리하게 올리지 않는다. 업데이터 본문이 별도로 달라졌다면 `pc_helper_update.py --emit`으로 산출한 바이트와 코드의 pin을 검증한 뒤, **해당 업데이터를 먼저 게시·검증하고 나중에 서버를 배포**한다(`release-windows-helper.ps1:172-187,416-432` 참조). 이번 paired release를 구형 단일 도우미 배포 명령으로 대신하지 않는다.
6. **서버 배포/롤아웃**: 승인된 배포 434 절차로 서버 코드와 네 핀을 반영한다(`deploy/chat-release/release_chat.ps1`, `deploy/host-com2/deploy_from_main.sh` 참조). 관리자 상태에서 채택 대기 후보와 지금 대상의 `sha256`, `version`, `stage`, `revision`을 읽고 기존 단계를 검토한다. 채택하면 `internal` 단계부터 시작하고(멈춤 상태였다면 멈춤 유지), 이전 타깃이 `all`이었다면 그 버전이 안정 버전이 된다. 후보는 관리자 화면에서 `adopt`(후보 채택)로 한 번 기록하기 전에는 어떤 PC에도 제공되지 않는다. 기록된 행이 없으면 아무것도 제공되지 않으며, 첫 기록도 `internal` 단계로 시작한다. 확대가 승인되면 `next` / `percentage`; 문제 시 `pause`. 단계를 조용히 전체 공개로 바꾸지 않는다.
7. **PC 수신 확인**: `/api/pc/helper-version`에서 해당 관리 대상에 제공된 **버전+도우미/파서/manifest의 정확한 해시**를 대조한다. 도우미 예약 작업은 기동·로그온·6시간 간격이다. 사용자 자동 갱신 여부가 꺼져 있으면 사용자 허용을 요청하고, 승인 없이 우회하지 않는다. `helper_ready` 관측에서 `helper_version=0.3.0-rc6`, 설치 `helper_sha256` 및 `parser_sha256` 일치, `updater_source_sha256` 일치, 예약 작업 존재, `update_result=current`(또는 성공 후 최신 상태)를 확인한다. 상태 미수신은 성공이 아니라 **미확인**이다.
8. **#8961 실측·종료 판단**: 관리 대상 둘 모두에서 **새 해시 제안 → PC의 다운로드/검증 → 새 해시 관측 → 정상 상태 복귀** 기록이 입증되면 이슈를 닫는다. `pc_maintenance_candidate`의 `already_current` 한 줄이나 `updater_digest=matches`만으로는 rc6 도우미 설치 완료로 판정하지 않는다. 실패한 단계와 제한된 사유 코드를 기록하고 전면 확대 전에 롤아웃을 멈춘다.

## 별도 스위치와 제외 범위

- `MESH_QUEUE_PC_PROBE`가 꺼져 있으면 서버 유지보수 타이머는 설치되지 않는다(`pc_helper_maintenance_host.py:834-850`). 단, PC 자체 예약 갱신과는 별개이다.
- `PC_HELPER_UPDATER_SELF_REFRESH`는 서버가 **업데이터 스크립트 자체의 갱신 핀**을 제안할지 정한다(`pc_helper_version_routes.py:57-76`). rc6 EXE 갱신과 동일한 스위치가 아니다.
- `pc_document_parser_ready.py`의 직전 버전 허용 규칙은 이 작업에서 수정하지 않는다.
- 연결 시작 EXE의 임베디드 해시를 수정하거나, 원격 파일을 강제 덮어쓰거나, 운영 기기에서 실측을 대신 실행하지 않는다.