# COM2 호스트 배포 자산

`deploy/host-com2/`는 컴2(Linux/WSL)에서 돌아가는 각 서비스의 설치 스크립트, systemd 유닛 템플릿,
설정 게이트와 검사 도구를 담는다. 이 저장소의 어떤 스크립트도 Cloudflare·터널·Windows `18731`
릴리스에 손대지 않는다. 서브디렉터리마다 사용법이 다르므로 각 `install.sh`와 `README`를 먼저 읽는다.

| 디렉터리 | 역할 |
| --- | --- |
| `chat/` | Chat 본체(127.0.0.1:8798), 헬스·백업 타이머 |
| `p01/` | P01 엔진(127.0.0.1:8811), #6442 버전 디렉터리 + 롤백 스냅숏 |
| `b14/` | B14(127.0.0.1:8789) 유닛·드롭인·logrotate·ingress 템플릿 |
| `broker/`, `identity/`, `file-lane/`, `cron/`, `connector-watch/`, `offsite-backup/`, `restart-policy/` | 주변 서비스 |
| `mesh-health/` | 메시 1분 점검(서비스·포트·HTTP 답). 답 없음에 다시 띄우기는 기본 꺼짐 |
| `boot-recovery/` | 호스트 재부팅 복구 |
| `deploy_from_main.sh` | **main 머지 후 컴2 반영** 표준 절차 (아래) |

## main 머지 후 컴2 반영 절차

2026-10-31 21:07 KST 전환 이후 `chat.padiem.net` 운영은 컴2(Chat 8798, P01 8811, B14 8789)다.
**main에 머지해도 컴2에는 자동 반영되지 않는다.** 아래 절차를 실행한다.

### 1) 운영 체크아웃과 스테이징 체크아웃을 분리한다 (최초 1회, 컴2 레인 수행)

지금은 운영과 스테이징이 같은 폴더(`/mnt/d/work/ai-revenue-lab-staging-chat`)를 공유한다.
배포 스크립트는 운영 전용 경로를 설정으로 받고, 두 경로가 같으면 `OPS_CHECKOUT_IS_STAGING`으로
거부한다. 실제 분리는 이 저장소가 아니라 컴2 레인이 한다.

```bash
# 예: 스테이징 클론에서 운영 전용 체크아웃을 하나 더 만든다 (경로는 컴2 레인이 결정)
git -C /mnt/d/work/ai-revenue-lab-staging-chat worktree add \
  /mnt/d/work/ai-revenue-lab-ops <main-sha>
```

운영 경로는 `PADIEM_COM2_OPS_CHECKOUT`(또는 `--ops-checkout`)로 넘긴다. 스테이징 경로는
`PADIEM_COM2_STAGING_CHECKOUT`에 남는다(기본값이 위 공유 경로다).

### 2) 계획만 확인한다 (기본값, 아무것도 바꾸지 않는다)

```bash
sudo env PADIEM_COM2_OPS_CHECKOUT=/mnt/d/work/ai-revenue-lab-ops \
  PADIEM_COM2_CHAT_DB=/mnt/d/padiem/chat-com2/chat.sqlite3 \
  bash /mnt/d/work/ai-revenue-lab-ops/deploy/host-com2/deploy_from_main.sh <main-sha>
```

출력: `MODE=DRY_RUN`, `SHA`, `PREVIOUS`, 바뀐 경로마다 `CHANGED=…`, `SERVICES=chat,p01`,
`PENDING_MIGRATIONS`, 마지막 한 줄 `SUMMARY=chat:WOULD_DEPLOY p01:SKIP b14:SKIP`.

- `<main-sha>`는 **origin/main과 정확히 같아야 한다**. 다르면 `SHA_NOT_ORIGIN_MAIN`으로 멈춘다.
- 체크아웃에 추적 파일 변경이 있으면 `--apply`가 `CHECKOUT_DIRTY`로 멈춘다.
- 새 마이그레이션이 있으면 아래 3)에서 멈춘다.

#### 서비스 변경 판정

경로 매핑은 다음과 같다: Chat은 `apps/padiem-chat/`, `apps/padiem-council-apps/static/`,
`packages/`, `deploy/host-com2/chat/`; P01은 `apps/padiem-ai-engine/`,
`deploy/host-com2/p01/`와 P01에 설치되는 Core·Control Plane·KAgent 소스;
B14는 `apps/korean-ai-platform/`·`deploy/host-com2/b14/`; 큐는
`apps/padiem-mesh-queue/`다. 공용 `deploy/host-com2/restart-policy/` 설정은 네 서비스 모두를
선택한다. P01 실행 코드가 실제 대상과 일치하는지 확인하는 별도 비교는 그대로 유지한다.

테스트 디렉터리(`test/`, `tests/`), `test_*.py`, `*_test.py`, `conftest.py`,
`pytest.ini`, `*.test.mjs`, `docs/`, 모든 `*.md`, `.env.example`,
`.gitignore`, `progress.md`는 재배포 사유에서 제외한다. `.env` 등 나머지 설정,
실행 코드, 마이그레이션, 요구사항·잠금 파일, systemd·deploy 파일은 해당 서비스
경로에 매핑되면 재배포 사유가 된다. 경로가 어떤 서비스에도 매핑되지 않으면 건너뛴다.

계획 출력에는 `DECISION_CHAT/P01/B14/QUEUE=REDEPLOY|SKIP`와 서비스별
`reason_files` 수, 제외 범주별 파일 수가 나온다. 마이그레이션이 미적용이면
기존대로 `MIGRATION_FIRST`에서 멈춘다. 전체 강제 재배포 스위치는 없다.

### 3) 새 마이그레이션이 있으면 먼저 적용한다

`apps/padiem-chat/migrations/`의 파일 중 운영 DB의 `padiem_local_migration_ledger`에 없는 것이
하나라도 있으면, 스크립트는 코드를 옮기지 않고 `MIGRATION_FIRST`와 `마이그레이션 먼저:`를 출력하고
exit 3으로 멈춘다. Chat 호스트는 시작할 때 대기 마이그레이션을 스스로 적용하므로, 운영 DB에는
검토된 절차로 먼저 적용한 뒤 이 명령을 다시 실행한다. DB를 읽을 수 없으면 `--apply`는
`CHAT_DB_UNREADABLE`로 멈춘다(없다고 가정하지 않는다).

### 4) 반영한다 (--apply)

```bash
sudo env PADIEM_COM2_OPS_CHECKOUT=/mnt/d/work/ai-revenue-lab-ops \
  PADIEM_COM2_CHAT_DB=/mnt/d/padiem/chat-com2/chat.sqlite3 \
  bash /mnt/d/work/ai-revenue-lab-ops/deploy/host-com2/deploy_from_main.sh <main-sha> --apply
```

바뀐 경로에 해당하는 서비스만 다시 설치한다: `apps/padiem-chat/`·`packages/` → chat,
`apps/padiem-ai-engine/` → p01, `apps/korean-ai-platform/` → b14. 서비스마다 **정지 → 재설치 →
기동 → health** 순서이고, 실패하면 직전 버전으로 되돌린다.

여러 서비스가 함께 바뀌면 **b14 → p01 → chat → queue → executor** 순서로 올린다. 새 Chat 은
새 B14 계약(등급 기본 모델, 관리자 등급)을 먼저 필요로 하고, 새 B14 는 옛 Chat 의 모델 지정
요청도 받기 때문이다. 점검 실패로 되돌릴 때는 그 역순(**executor → queue → chat → p01 → b14**)으로
되돌려 새 Chat 이 옛 B14 위에 남는 순간을 만들지 않는다.

되돌릴 곳은 운영 체크아웃의 HEAD가 아니라 **그 서비스가 마지막으로 정상 확인된 판**이다. HEAD는 서비스를
바꾸기 전에 새 커밋으로 옮겨지고 실패해도 그대로 남기 때문이다. 서비스마다
`STATE_DIR/service-releases/<서비스>`에 정상 판(`good`), 확인되지 못한 판(`tried`), 아직 못 올린 표시(`pending`)를
적고, 실행 때 `GOOD_RELEASE_<서비스>=<sha> source=…`로 보여 준다.

| 이번 실행 결과 | 정상 판 | 다음 실행이 다시 고르나 |
|---|---|---|
| `PASS` | 새 판 | 아니다 |
| `HELD` | 새 판(자기 health는 통과했고, 새 Chat 아래 B14를 내리지 않으려고 둔 것) | 아니다 |
| `ROLLBACK` | 되돌린 판 | 그렇다 |
| `PREPARE_FAILED`·`NOT_ATTEMPTED` | 그대로 | 그렇다 |
| `ROLLBACK_FAILED`·`ROLLBACK_REQUIRED` | 그대로(지금 도는 판은 정상으로 치지 않는다) | 그렇다 |
| queue `PASS` + `queue_presence:FAIL` | 그대로 | 그렇다 |
| 도중에 꺼짐 | 꺼지기 전에 health를 통과한 서비스만 새 판 | 나머지는 그렇다 |

기록은 서비스 링크가 `good`이나 `tried` 중 하나를 가리킬 때만 믿는다. 기록이 없고 링크가 HEAD와 같으면
HEAD(`source=CHECKOUT`), 기록이 없거나 어긋나는데 지금 도는 코드가 health에 답하면 그 판(`source=RUNNING`),
어느 쪽도 아니면 `UNKNOWN`이다. `UNKNOWN`이어도 새 판은 올리지만, 실패하면 골라서 되돌리지 않고
`…_ROLLBACK=MANUAL`과 `ROLLBACK_ACTION=OPERATOR_REQUIRED`를 남기고 멈춘다. p01은 같은 실행의 스냅숏으로 되돌린다.

- chat: `PADIEM_COM2_PREVIOUS_DIR/<정상 판 sha>` 체크아웃으로 다시 설치한다(`install.sh`가 그 체크아웃을
  가리키는 링크를 만든다).
- p01: #6442 설치기가 `/opt/padiem/p01/rollback/`에 남긴 스냅숏으로 `app` 링크를 되돌린다.
- b14: `/opt/padiem/b14/app`이 링크면 이전 체크아웃으로 되돌리고, 복사본이면
  `B14_ROLLBACK=MANUAL`로 멈춘다(되돌리기는 운영자 몫이다).

새 판으로 올라가 있는 서비스는 언제나 이 순서의 **앞쪽 일부**여야 한다(새 B14 + 옛 Chat 은 괜찮고,
새 Chat + 옛 B14 는 안 된다, #10022). 그래서 실패하면 그 자리에서 멈춘다.

- 올리는 중: 처음 실패한 서비스를 되돌리고(준비 단계 실패 `PREPARE_FAILED`는 손대지 않은 채) 실행을
  끝낸다. 그 뒤 서비스는 정지·설치 없이 `NOT_ATTEMPTED`로 남고, 앞 서비스는 새 판 그대로다.
- 점검 실패로 되돌리는 중: 되돌리기 자체가 실패하면(`ROLLBACK_FAILED`) 거기서 멈춘다. 그 앞 서비스는
  상태를 모르는 서비스 밑으로 옛 판을 내리지 않도록 새 판에 그대로 두고 `HELD`로 적는다.
- 멈추면 `HALT=<서비스> result=… stage=deploy|rollback not_attempted=…|held=…` 한 줄과
  `SUMMARY` 끝의 `halt:<서비스>`가 남는다. 스크립트가 되돌리지 못한 서비스(`ROLLBACK_FAILED`,
  `ROLLBACK_REQUIRED`)가 있으면 `ROLLBACK_ACTION=OPERATOR_REQUIRED services=…`로 사람을 부른다.
- 도중에 끊겨도(연결 끊김, TERM·HUP, 명령 실패) 실행 전에 켜져 있던 서비스는 꺼진 채 두지 않는다. 손대던
  서비스를 되돌리기로 한 번 되돌리고, 되돌리기까지 실패해 꺼져 있으면 정상 판 코드로 한 번만 더 켠다(옛 프로세스가 아직 남아 있으면 겹쳐 켜지 않고 `SERVICE_DOWN`으로 남긴다).
  정상 판 코드를 놓지 못하면(`LAST_GOOD_CODE_FAILED`) 지금 링크가 가리키는 판으로 켠다. 결과는
  `SERVICE_UP=`·`SERVICE_DOWN=`·`SERVICE_OFF=`(실행 전부터 꺼져 있던 서비스) 줄로 서비스마다 남고 실행은 실패로
  끝난다. 출력을 받을 곳이 사라졌으면 `STATE_DIR/last-interrupted-run.log`와 저널에 남는다. 강제 종료(KILL)와
  전원 차단은 스크립트가 되돌릴 수 없다.
- 실행 끝에 `FINAL_STATE=b14:… p01:… chat:… queue:… executor:… new=<sha> previous=<sha>` 한 줄이
  서비스마다 지금 도는 판을 적는다: `new`(이번 판), `previous`(되돌릴 판이 HEAD와 다르면 끝에 `previous_by_service=<서비스>:<sha>`), `unknown`(되돌리기 실패,
  사람이 확인), `unchanged`(이번 실행 대상 아님). 실패한 실행이면 `HALT`·`ROLLBACK_ACTION`과 함께
  `logger -t padiem-restart`로 저널에도 남는다(손으로 돌린 실행 포함).
- 우회 옵션은 없다. 원인을 고친 뒤 같은 명령을 다시 돌리면, 올라가지 못한 서비스(`NOT_LANDED=…`)와
  `*_RUNNING_CODE` 확인이 어긋난 서비스를 다시 고른다. 바뀐 파일은 그 서비스들에 대해 마지막으로 다 올라간
  커밋(`DIFF_BASE=LAST_APPLIED_SHA`)부터 비교한다.

마지막 한 줄이 결과다: `SUMMARY=chat:PASS p01:SKIP b14:SKIP` (`PASS`/`ROLLBACK`/`ROLLBACK_FAILED`/
`ROLLBACK_REQUIRED`/`PREPARE_FAILED`/`NOT_ATTEMPTED`/`HELD`/`SKIP`).
되돌림이 일어나면 exit 1이다. 운영 체크아웃은 배포 SHA에 그대로 남으므로, 서비스별로 어느 버전이
살아 있는지는 `FINAL_STATE`(위)와 `PREVIOUS_CHECKOUT`으로 확인한다.

`SUMMARY`에는 AI 답변 확인 값도 붙는다. 확인이 실제로 답변을 측정해서 틀렸으면 `ai:FAIL error_code=…`,
확인 자격이 없어서 요청조차 보내지 못했으면 `ai:SKIP reason=…`(기본 `--ai-check=warn`). SKIP을 FAIL로
적지 않는 이유는 그 확인이 쓰는 QA 로그인(`QA_DEPLOY_USERNAME`·`QA_DEPLOY_PASSWORD`)이 GitHub
`grade-smoke` 환경에만 있고 컴2 호스트에는 없기 때문이다 — 그때 `ai:FAIL`은 깨진 답변 레인과 구분되지
않는다. `--ai-check=required`에서는 SKIP이 나오지 않는다: 같은 코드도 `ai:FAIL`이고 exit 1·되돌림이다.
확인이 실행 자체를 못 한 `ai_check_unavailable`은 자격 문제가 아니라 고장이라 warn에서도 `ai:FAIL`로 남는다.

외부 모델 지연 코드(`upstream_timeout`, `provider_server_error`)는 5초 간격으로 최대 2회 다시 시도한다. 같은
지연이 계속되면 `ai:DEGRADED error_code=…`로 남기고 실패로 치지 않는다. DEGRADED는 warn·required 모두 exit 0이고
되돌림이 없으며, `COM2_DEPLOY_AI_DEGRADED=YES error_code=…` 줄이 저널에 함께 남는다. 지연이 아닌 오류 코드와
`no_safe_error_code`(오류 본문에서 안전한 코드를 읽지 못한 일반 fallback)는 기존처럼 첫 시도에서 `ai:FAIL`이다.

### 동시 실행

계획, `--stage-only`, `--apply`는 모두 같은 공용 잠금(`/run/lock/padiem-com2-deploy.lock`)을 잡는다.
이 경로는 컴2의 모든 자동 배포(Chat 배포 단위와 같은 호스트의 다른 서비스 자동 배포)가 공유한다.
Chat 배포 단위는 `flock -w 900`으로 최대 900초 기다리며 잡고, 기다려도 못 잡으면
`LOCK=timeout` 줄을 남기고 `COM2_DEPLOY_REASON=DEPLOY_LOCK_TIMEOUT`으로 멈춘다
(대기 시간은 `PADIEM_COM2_DEPLOY_LOCK_WAIT`로 바꾼다). 계획이 진행 중인 apply와
겹치면 운영 체크아웃 HEAD가 이미 새 SHA로 옮겨진 뒤라 `chat:SKIP` 같은 거짓 판정이 나오기 때문이다.
잠금은 잡는 동안만 서버를 바꾸고 되돌리기(`ROLLBACK`)까지 끝난 뒤 프로세스 종료 시점에 풀린다.
프로세스가 죽으면 flock이 자동으로 풀린다.

다른 서비스 자동 배포가 지켜야 할 것:

- 같은 파일(`/run/lock/padiem-com2-deploy.lock`)에 `flock` 배타 잠금을 건다. 잡혀 있으면
  기다리지 말고 이 회차를 건너뛴다.
- 잠금을 잡은 동안에만 서버를 바꾼다. 링크 전환·재시작을 마치고, 실패 시 되돌리기까지 끝낸 뒤 푼다.
- 잠금 파일을 지우거나 다른 이름으로 우회하지 않는다.

### 설정

| 변수 | 기본값 | 의미 |
| --- | --- | --- |
| `PADIEM_COM2_OPS_CHECKOUT` | 없음(필수) | 운영 전용 체크아웃 |
| `PADIEM_COM2_STAGING_CHECKOUT` | `/mnt/d/work/ai-revenue-lab-staging-chat` | 스테이징 경로(같으면 거부) |
| `PADIEM_COM2_STATE_DIR` | `/var/lib/padiem-com2-deploy` | 실행 사본 보관 |
| `PADIEM_COM2_DEPLOY_LOCK` | `/run/lock/padiem-com2-deploy.lock` | 컴2 공용 배포 잠금 파일(모든 자동 배포가 공유) |
| `PADIEM_COM2_DEPLOY_LOCK_WAIT` | `900` | 잠금을 기다리는 최대 시간(초). 넘으면 `LOCK=timeout`으로 멈춘다 |
| `PADIEM_COM2_PREVIOUS_DIR` | `/opt/padiem/com2-deploy/previous` | root 소유·서비스 읽기 가능한 직전 판. 저장소 전체가 아니라 서비스를 설치하는 경로(`SOURCE_PATHS`)만 담는다. 쓰다가 끊긴 사본은 `.partial-<sha>` 표시가 남고 다음 배포가 다시 쓴다 |
| `PADIEM_COM2_COPY_PRUNE` | `1` | 배포 성공 뒤 오래된 SHA별 사본 정리(#9696). 기본은 지움, `dry-run`은 미리보기(보고만 하고 지우지 않음), `0`·`off`는 끔. 모르는 값은 미리보기로 취급 |
| `PADIEM_COM2_KEEP_SOURCE_COPIES` | `20` | 남기는 소스 미러·실행기 릴리스 사본 수 |
| `PADIEM_COM2_KEEP_PREVIOUS_COPIES` | `5` | 남기는 롤백용 이전 버전 수 |
| `PADIEM_COM2_DEPLOY_BASE` | `PREVIOUS_DIR`의 상위 폴더 | 정리가 건드릴 수 있는 배포 작업 폴더. 대상이 밖이면 하나도 지우지 않고 중단 |
| `PADIEM_COM2_CHAT_HEALTH_ATTEMPTS` | `31` | Chat 기동 health 확인 횟수 |
| `PADIEM_COM2_CHAT_HEALTH_INTERVAL` | `2` | Chat health 재시도 간격(초) |
| `PADIEM_COM2_CHAT_HEALTH_TIMEOUT` | `60` | Chat health 전체 대기 상한(초) |
| `PADIEM_COM2_CHAT_DB` | `/mnt/d/padiem/chat-com2/chat.sqlite3` | 마이그레이션 원장을 읽는 운영 DB |
| `PADIEM_COM2_P01_APP` | `/opt/padiem/p01` | P01 설치 루트 (`app`, `rollback/`) |
| `PADIEM_COM2_B14_APP` | `/opt/padiem/b14/app` | B14 앱 트리(미러를 가리키는 심링크) |
| `PADIEM_COM2_CHAT_APP` | `/opt/padiem/chat-com2/app` | Chat 앱 트리(미러를 가리키는 심링크) |
| `PADIEM_COM2_MESH_QUEUE_APP` | `/opt/padiem/mesh-queue` | PC 큐 설치 루트(코드만 미러에서) |
| `PADIEM_COM2_MESH_QUEUE_USER` | `padiem-mesh` | 큐 루트 소유 계정 |
| `PADIEM_COM2_HEALTH_TIMEOUT` / `PADIEM_COM2_HEALTH_INTERVAL` | `30` / `2` | P01·B14·큐가 포트 바인딩을 마칠 때까지 기다리는 시간 |
| `PADIEM_COM2_SYSTEMCTL` / `_PYTHON` / `_GIT` | `systemctl` / `python3` / `git` | 래퍼 경로 |
| `PADIEM_COM2_CHAT_HEALTH_URL` 등 | 루프백 URL | 헬스 프로브 주소 |

`--apply`는 Linux·root·systemd를 요구한다. dry-run은 root 없이 돌지만, 체크아웃을 옮기는
스크립트가 자기 자신을 읽지 않도록 `STATE_DIR`에 사본을 만든다(그래서 쓰기 가능해야 한다). P01의 `app` 링크가 가리키는 실제 코드와 대상 Git 트리를 비교하며, 일치하지 않거나 확인할 수 없으면 P01을 건너뛰지 않는다. Chat health는 기본 2초 간격으로 최대 31회, 전체 60초 이내로 확인한다. 직전 코드 디렉터리는 서비스가 읽고 통과할 수 있어야 하며 서비스에 쓰기 권한은 주지 않는다.

### 배포 사본 보관 상한 (#9696)

배포가 성공한 뒤에만 `prune_deploy_copies.py`가 한 번 돌아 소스 미러·실행기 릴리스는 최근 20개, 롤백용 이전 버전은 최근 5개만
남긴다. 기본값은 **지움**이다. 미리보기는 `PADIEM_COM2_COPY_PRUNE=dry-run`을 명시할 때만 동작하고, 미리보기 기록은
`COM2_DEPLOY_COPY_PRUNE=DRYRUN would_remove=… would_free_bytes=…`이다. 이번 SHA, 직전 SHA, 서비스마다 기록된 정상 판(롤백 대상), 서비스 링크가 지금 가리키는 SHA는 개수와 관계없이 남고, 링크는 따라가지 않으며,
대상이 `PADIEM_COM2_DEPLOY_BASE` 밖이면 지우지 않고 멈춘다. 지운 개수와 확보 크기는 `COM2_DEPLOY_COPY_PRUNE=…` 한 줄로
남는다. 규칙·설정·첫 적용·옛 작업 사본 정리 기준은
`docs/operations/DEPLOY_COPY_RETENTION_AND_STALE_COPY_CLEANUP_POLICY_20261210.md`에 있다.

`check_running_trees.py`는 서비스가 실제 실행하는 파일과 배포 커밋을 파일 내용 해시로 대조하는 읽기 전용 점검이다. 서비스·
설치 상태를 바꾸지 않고, 예약 실행에 등록하지 않았다.

### 하지 않는 것

`.env`·비밀 값 수정, Cloudflare·터널·DNS 변경, Windows `18731` 릴리스, `systemctl enable`,
마이그레이션 자동 적용, 스테이징 체크아웃 이동. 이 스크립트는 배포만 하고 배포 결과를 문서에
기록하지 않는다.

### 테스트

```bash
python -m pytest deploy/host-com2/tests -q
```

임시 git 저장소와 가짜 서비스(설치기·health·systemctl)로 dry-run, apply, 롤백, 마이그레이션 감지
멈춤을 실행한다. 실제 호스트·systemd·COM2에는 접속하지 않는다.
