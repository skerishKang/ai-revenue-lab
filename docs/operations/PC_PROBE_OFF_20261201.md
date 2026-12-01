# 서버가 PC에 먼저 묻는 일 끄기 (2026-12-01)

대표 결정: 서버는 일이 있을 때만 움직인다. 서버가 PC에 먼저 묻는 일(살아 있나, 버전, 드라이브 목록)은 모두 없앤다.
명령은 직전 확인 없이 바로 보내고, 실패하거나 응답이 없으면 그 실패를 사용자에게 그대로 알린다.

## 스위치

`MESH_QUEUE_PC_PROBE`. 값이 `1`, `true`, `on`이면 예전 방식이고, 비어 있거나 다른 값이면 새 방식이다(기본).
실행기와 Chat이 각자의 환경에서 같은 이름을 읽는다. 큐는 PC에 아무것도 보내지 않으므로 읽지 않는다.

## 끈 곳

| 이름 | 위치 | 예전 | 새 방식 |
| --- | --- | --- | --- |
| 도우미 점검 라운드 | `kagent/local_agent_oracle_mesh_executor.py` main, `local_agent_mesh_helper_ready.py` | 약 51초마다 PC마다 콘솔 식 2개와 상태 파일 다운로드 | 시작하지 않는다. `ORACLE_MESH_HELPER_READY_REPORT=1`이 남아 있어도 켜지지 않는다. |
| 드라이브 목록 라운드 | `local_agent_mesh_drive_reporter.py` | 30초마다 활성 PC 전부를 에이전트 콘솔 식으로 | 큐가 `requested`로 알려 준 PC만, 일반 원격 명령 1번으로 읽는다. 요청이 없으면 PC에 0회 보낸다. |
| 갱신 라운드 | `app/pc_helper_maintenance_host.py` `install_maintenance_timer` | 유휴 900초, 진행 중 60초마다 후보 선정과 갱신 명령 | 설치하지 않는다. PC 업데이터가 helper-version을 스스로 확인하는 흐름만 남는다. |
| pc_read 지연 점검 | `deploy/host-com2/pc-read-metrics/run_cycle.sh` | 30분마다 PC 2대에 pc_read | 스위치가 꺼져 있으면 바로 끝낸다(`PC_READ_METRICS skipped=pc_probe_off`). |

명령 직전 확인은 코드에 없다(명령 한 건마다 도는 콘솔 점검 `_line_probe_enabled`는 기본 꺼짐이고 그대로다).
화면의 "연결됨"은 메시센트럴이 이미 가진 연결 정보(실행기가 큐에 알리는 연결 영수증)로 정해지며 PC에 명령을 보내지 않는다.

## 드라이브 목록은 요청 때만

1. 소유자가 PC 목록(파일 찾기·드라이브 선택 화면)을 열면 Chat이 연결된 PC마다 목록이 없거나 10분이 지났는지 본다.
2. 그런 PC만 `request_drive_refresh`로 큐에 요청한다. 같은 PC는 2분 안에 다시 요청하지 않는다.
3. 실행기는 30초마다 큐의 `drives/targets` 응답에서 `requested`만 읽는다. 요청은 2분 안에 읽지 못하면 사라진다.
4. 요청된 PC마다 일반 원격 명령(`runcommand`) 1번을 보낸다. 짧은 PowerShell이 Windows 논리 디스크(`Win32_LogicalDisk`)를 읽어 한 줄(`PADIEM_PC_DRIVES=<base64 JSON>`)로 돌려준다. 읽기 전용 파일 읽기 경로와 같은 명령 포트, 같은 PC별 콘솔 줄을 쓴다. 에이전트 콘솔 식은 보내지 않으므로 운영 계정의 에이전트 콘솔 권한이 필요 없고, PC에 상주하는 감시기도 설치하지 않는다.
5. 명령이 실행 중이라 콘솔 줄이 잡혀 있는 PC, 응답이 없는 PC, 드라이브 목록이 아닌 응답은 행을 만들지 않는다. 읽기 실패는 빈 목록이 아니다.
6. 한 요청은 한 번만 읽는다. 큐가 2분 동안 같은 PC를 계속 알려 줘도(읽기가 실패했거나 보고가 아직 닿지 않았을 때) 다시 읽지 않고, 새 요청이 와야 다시 읽는다.
7. 읽은 목록은 바뀌지 않았어도 보고한다. 받은 시각이 10분 재사용의 기준이다.

## 관측 줄

실행기는 10분마다 한 줄을 남긴다. 정상은 `sent=0 downloads=0`이다.

    oracle-mesh-executor pc_probe mode=off sent=0 downloads=0 drive_on_demand=0

`sent`는 예전 점검 라운드가 보낸 콘솔 명령 수, `downloads`는 상태 파일과 설치 기록 읽기 수, `drive_on_demand`는 사용자가 요청한 드라이브 목록의 원격 명령 수다.

## 하루 PC로 가는 명령 수

2026-12-01 컴2 실측(20분, 22라운드, 주기 51초) 기준 환산이다.

| 항목 | 전 | 후 |
| --- | --- | --- |
| 점검 라운드 콘솔 명령 | 약 13,550 | 0 |
| 점검 라운드 파일 읽기(상태 파일, 업데이터 기록, 실행 파일 버전) | 약 8,500 | 0 |
| 갱신 라운드가 보낸 명령 | 약 16 | 0 |
| pc_read 지연 점검 | 96 | 0 |
| 드라이브 목록 | 점검 라운드에 포함 | 요청 때만. PC마다 10분에 한 번이 상한 |

## 화면과 다른 기능에 미치는 영향

- "명령 가능" 표시는 점검 행이 180초를 넘기면 이미 `unknown`으로 돌아가 "연결됨"만 남는다(`pc_command_ready`). 새 방식에서는 항상 "연결됨"이다.
- 최소 지원 버전으로 명령을 제한하는 판단(`pc_helper_update_policy`)은 점검 행이 없으면 `unknown`이라 제한하지 않는다.
- 단계 배포(`internal`, `percentage`)에서 설치 ID로 PC를 찾는 일은 최근 점검 행이 필요하다. 행이 없으면 안정판이 제안된다.
- 관리자 PC 버전 화면은 마지막으로 받은 점검 값을 보여 준다. 새 값은 들어오지 않는다.

## 되돌리기

실행기 환경과 Chat 환경에 `MESH_QUEUE_PC_PROBE=on`을 넣고 각 서비스를 재시작한다. 점검 라운드를 쓰려면 `ORACLE_MESH_HELPER_READY_REPORT=1`, 갱신 라운드를 쓰려면 `PADIEM_PC_HELPER_AUTO_UPDATE_ENABLED=1`도 예전처럼 켜져 있어야 한다.
