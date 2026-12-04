# #9422 — 큐 인계 1차: B 암호화 스냅샷과 A 결과 미확인

이 문서는 아직 배포되지 않은 코드의 적용 계약이다. 서버 설치·재시작·전환은 별도 승인 사항이다.

## B 스냅샷에 담는 정확한 10개 표

| 표 | 용도 |
|---|---|
| pc_device_links | 기기 연결·중지·폐기 상태 |
| pc_helper_registration | 도우미 등록 |
| pc_helper_rollout | 배포 계획 |
| pc_helper_rollout_outcomes | 배포 결과 |
| pc_install_tokens | 설치 토큰 발급·폐기 |
| pc_pairing_codes | 연결 코드·폐기 |
| pc_search_cursor | 유효 기간 있는 검색 문맥 |
| queue_copy_snapshot | 행 해시·대사 증거 |
| queue_schema_applied | 스키마 적용 기록 |
| sqlite_sequence | B 표에 해당하는 자동 증가 기록만 |

다른 A 표는 사본에서 제거한다. 원본 DB의 스키마·데이터는 변경하지 않는다.

## 송신·수신

1. 송신기는 SQLite read-only 모드로 실제 큐 DB를 열고 sqlite3.Connection.backup을
   이용해 WAL을 포함한 일관된 메모리 사본을 만든다.
2. 스냅샷의 A 표와 view·trigger를 메모리에서 제거한다. 요구 B 표가
   하나라도 없으면 중단한다. 전·후 PRAGMA integrity_check 및
   표별 행 수 검사를 거치고 serialize/deserialize 후 다시 검사한다.
3. DB 밖 계정 삭제 차단 표식은 기존 출력 저장소의
   deleted-accounts 아래 해시 이름 파일만 같은 인메모리 ZIP에 넣는다.
   해당 디렉터리가 없거나 예상치 않은 파일이 있으면 실패 처리한다.
   다른 출력·입력 파일은 포함하지 않는다.
4. 기존 외부 백업의 AES-256-GCM PADIEM-CBE1 형식, 기존 키 파일
   (COM2_OFFSITE_KEY_FILE), 키 ID(COM2_OFFSITE_KEY_ID)를 재사용한다.
   암호화 전후 복호화·무결성·행 수를 메모리에서 검증한다.
   평문 SQLite와 ZIP을 별도 파일로 남기지 않는다.
5. 기존 heartbeat와 같은 SSH 목적지·키·known_hosts를 사용한다.
   수신 측 기존 heartbeat forced command가 이 요청을 허용하지 않으면
   실패 처리한다. 이후 별도 승인으로 heartbeat를 그대로 유지하는
   명령 디스패처에 queue-b-snapshot-v1 한 종류만 추가해야 한다.
   신규 접속 정보나 키는 만들지 않는다.
6. 수신기는 SHA-256 검사를 하고 암호화된 아카이브만 대기 서버의
   제한된 보관 영역에 읽기 전용 파일 권한(0400)으로 넣는다.
   live 큐 DB로 열지 않고 복호화 키도 대기 서버로 보내지 않는다.
   수신 SHA가 송신 SHA와 다르면 성공으로 처리하지 않는다.

**활성화 설정은 PADIEM_MESH_QUEUE_B_SNAPSHOT_ENABLED 단 하나이다.**
비어 있거나 0이면 원본 DB·키 파일·SSH를 전혀 열지 않는다.
커밋된 systemd 서비스·타이머는 설치/활성화되지 않은 예시다.
대기 수신 강제 명령 변경과 주기 활성화는 별도 배포 및 별도 승인 필요.
한 세대를 다시 보낼 때 동일 SHA이면 동일 보관본으로 인정하고
내용이 다르면 절대 덮어쓰지 않는다.

## 독립 배포 묶음과 staging 목록 (아직 설치하지 않음)

송신기 배포 묶음은 저장소의 상대경로를 그대로 유지해야 한다.

- scripts/ops/queue_b_snapshot.py — 새 송신기
- scripts/ops/com2_backup.py — 기존 AES-256-GCM 형식 구현
- apps/com2-backup/backup_contract.py — 기존 암호화 코드의 import 계약

이 세 파일로 만든 독립 묶음을 동일한 버전으로 옮겨야 한다.
com2_backup.py는 import 시 backup_contract.py를 위 상대 경로에서 읽으므로,
송신기 파일만 복사하면 암호화 의존성이 충족되지 않는다. 묶음용
Python은 cryptography와 sqlite3.serialize/deserialize 지원이 필요하며,
배포 전에 독립 디렉터리에서 모듈 import 및 암호화 round-trip을 검증한다.

수신기는 scripts/ops/queue_b_receiver.py 한 파일로 구성하며
heartbeat의 기존 SSH forced command 디스패처를 별도 승인하에
확장할 때만 연결한다. 실제 원격 수신 디렉터리는 읽기 전용 보관 영역
(~/.oracle-mesh/queue-b-snapshots)을 사용한다. 수신기는 복호화 키를
보관하거나 실제 DB를 가동하지 않는다.

## A 작업: epoch 전환 시 결과 미확인

- Supervisor의 epoch_changed_at은 매 1분 반복되는 단순 상태 ts가 아니라
  epoch가 실제로 바뀐 시각으로 유지한다.
- #9426의 기존 기본 꺼짐 연결을 활성화했을 때만, 이전 epoch에 생성된
  디스패치를 실행기에서 다시 PC에 실행하지 않고 no_reply로 제출한다.
  작업 생성 시각이 없는 구형 응답도 이전 작업으로 보수적으로 취급한다.
- Chat의 소유자 확인을 통과한 이미 클레임된 pending 작업에 한해
  state=failed, termination=unconfirmed를 조건부로 저장한다.
  저장이 실패하면 영구 종료라고 주장하지 않고 unavailable로 반환한다.
- 기본 문구: "PC 작업의 결과를 확인하지 못했습니다. 다시 시도해 주세요."
- 쓰기·편집·삭제·이동·셸·데스크톱 작업 추가 문구:
  "다시 하기 전에 실제로 바뀌었는지 먼저 확인해 주세요."
- 자동 재실행하지 않는다. 이미 완료된 결과는 덮어쓰지 않는다.
  사용자 본인의 작업만 상태 확인을 허용한다.

## 중요한 미해결 조건

대기 서버에 큐 DB가 없고 B 스냅샷에는 A 디스패치 목록이 없다.
운영 큐와 Chat이 모두 죽으면 아직 조회할 수 없는 작업은 이 PR만으로
즉시 종료할 수 없다. 새 작업의 대기 수락, 실제 실행 성공, 기본 서버 복귀
시 영수증 대사, 양쪽 실행기 중복 수락 차단은 별도 점검 및 승인 필요다.

현재 대기 보관본은 읽기 전용이며 병합·복원은 수행하지 않는다.
암호화된 보관본은 기존 전체 백업을 대체하지 않는다.
백업 이후 연결 해제·토큰 폐기·계정 삭제 여부를 검증할 수 없는 경우
사용자 권한 확인과 새 실행을 거부해야 한다.
