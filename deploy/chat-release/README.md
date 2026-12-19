# chat.padiem.net 배포 절차 — release_chat.ps1

`release_chat.ps1` 은 chat.padiem.net 을 한 번에 끝내는 유일한 배포 명령이다.
정적(화면) 변경은 **이 스크립트로만** 나간다. 컴2의 `deploy_from_main.sh` 는
화면 자산을 배송하지 않는다(위상 문서:
`docs/operations/CHAT_PADIEM_NET_REQUEST_TOPOLOGY_20261108.md`).

## Cloudflare 계정과 배포 정책

- 이 스크립트가 쓰는 계정은 **Workers 계정(`release_chat.ps1`에 고정된 계정)**(ID 끝 4자리 `6932`) 하나다. `padiem-chat`·`padiem-chat-front`·`padiem-voice-stt`·`padiem-control-plane-engine-admission`·Pages `padiem-chat` 가 모두 이 계정에 있다. 목록에 없는 `Padiem`(끝 4자리 `a41d`) 계정 자원은 이 스크립트가 만지지 않는다. 계정 표와 규칙: [정책 §15.2](../../docs/operations/DIRECT_PRODUCTION_DEPLOYMENT_AND_ROLLBACK_POLICY.md).
- Pages `padiem-chat` 는 **Git 연결이 아니다**(Git Provider: No). 정책 §2의 `wrangler pages deploy` 금지는 Git 연결 Pages 프로젝트에만 해당하므로, 이 거울은 이 스크립트 4단계가 정식 경로다([정책 §2](../../docs/operations/DIRECT_PRODUCTION_DEPLOYMENT_AND_ROLLBACK_POLICY.md)).
- 배포 전 셸에 다른 Cloudflare 자격 환경 변수가 잡혀 있으면 조회가 실패하거나 다른 계정을 본다. 값이 아니라 **이름만** 확인하고 깨끗한 셸에서 실행한다([정책 §15.3](../../docs/operations/DIRECT_PRODUCTION_DEPLOYMENT_AND_ROLLBACK_POLICY.md), [CLOUDFLARE_CREDENTIAL_OPERATIONS.md](../../docs/operations/CLOUDFLARE_CREDENTIAL_OPERATIONS.md) §3). 스크립트는 계정 ID가 다르면 `STEP1_FAIL` 로 멈춘다.
- 이 스크립트 6단계의 정식 경로·승인·되돌리기는 [정책 §15.1](../../docs/operations/DIRECT_PRODUCTION_DEPLOYMENT_AND_ROLLBACK_POLICY.md) 표에 있다.

## PC 도우미 릴리스 (별도 승인 절차)

도우미·문서 파서 EXE 묶음의 후보 빌드, 해시 검증, 별도 게시, 서버 버전 제안 및 배포 434 순서는 [PC_HELPER_RELEASE.md](PC_HELPER_RELEASE.md)에 따른다. 이 화면 배포 스크립트만 실행해서는 PC 도우미가 업데이트되지 않는다.

## 배포 6단계(스크립트가 하는 일)

1. `git fetch origin` 후 배포할 SHA 를 고정하고(`-Sha`, 없으면 main), 컴2의
   origin/main 과 같은지 검증한다.
2. 컴2(OPS 체크아웃)에서 `deploy_from_main.sh <sha> --apply` 를 격리 유닛으로
   실행하고 `chat:PASS` 또는 `chat:SKIP` 을 요구한다.
   - **2b. 음성 STT와 Chat 엣지 Worker.** 대상 SHA와 운영 번들을 비교한다. 필요한 경우 음성 STT·제어면 grant, Chat 엣지 순으로 각 공식 워크플로를 실행한다. 요청한 실행의 성공과 운영 버전을 확인한 뒤 공통 로그인·음성 전사를 점검한다.
3. 화면 Worker(`padiem-chat-front`): node --test → 직전 Version ID 기록
   (롤백 지점) → `wrangler deploy --keep-vars`.
4. pages 거울(`padiem-chat.pages.dev`): build + `wrangler pages deploy`.
5. 검증: `/health`·`/privacy` 200, 정적 자산 sha256 대조, 도메인 연결 확인.
6. 화면 배포 뒤 실패는 기록된 Version 으로 자동 롤백하고 요약을 남긴다.

첫 실행은 `-DryRun` 이다(배포 없이 계획만 출력). 감사 로그는
`release_<n>.log` 로 남고, 최근 10분 안에 쓰인 로그에 종료 표지가 없을 때만 실제 재실행에 `-Force` 가 필요하다. 성공·실패 종료 로그는 재실행을 막지 않는다.

### 2b. Worker 변경 판정과 복구

Cloudflare에서 100% 트래픽을 처리하는 버전을 조회하고 그 버전의 `git-<전체 SHA>` 태그 또는 공식 배포 메시지를 읽는다. 태그가 없는 옛 Chat 엣지 버전은 성공한 B62 실행 로그의 업로드·승격 버전 ID가 현재 버전과 모두 일치할 때 그 실행의 커밋을 사용한다. 출처가 확인되지 않은 버전이나 트래픽이 분할된 상태에서는 실제 Worker 단계를 중지한다. `-DryRun`은 근거 부족을 `UNRESOLVED`로 표시하고, 확인된 계획은 `SKIP` 또는 `WOULD_DISPATCH`로 출력한다. 조회에는 기존 Cloudflare 인증이 필요하고, 태그 없는 엣지 버전의 대조에는 GitHub Actions 읽기 권한도 필요하다.

두 커밋의 트리에서 실제 릴리스 입력만 비교한다.

- **음성 STT**는 `apps/padiem-voice-stt`의 빌드 스크립트가 복사하는 세 모듈과 빌드 설정·잠금 파일이다. 제어면 grant는 엔트리포인트, 로컬 RPC·재생 방지 모듈, `padiem_control_plane` 패키지와 배포 설정을 별도로 비교한다. 어느 쪽이든 바뀌면 공식 활성화 워크플로가 두 Worker를 함께 갱신하고 바인딩과 비공개 라우팅을 검증한다. [음성 STT 워크플로](../../.github/workflows/padiem-voice-mode1-production-release.yml)
- **Chat 엣지**는 `apps/padiem-chat`의 `worker.py`, `app/`, Wrangler·빌드 설정, 두 정적 자산 트리와 `pylock.toml`의 네 로컬 패키지 소스다. 화면 배포와 같은 Chat 정적 파일도 엣지 Worker의 자산 묶음에 포함된다. B62 게이트가 10%에서 비로그인·로그인 점검을 거쳐 100%로 승격하고 바인딩과 운영 상태를 확인한다. [B62 배포 게이트](../../.github/workflows/b62-production-code-deploy-gate.yml)

### 설정만 바꾸는 공식 길과 표시 없는 활성 버전

- 스위치(평문 변수)만 바꿀 때는 `release_workers.py --config-only --set-var NAME=VALUE ...` 를 쓴다. 지금 서빙 중인 코드 커밋(`--target-sha`)을 그대로 두고 같은 B62 배포 워크플로를 `set_var` 와 함께 요청하므로, 새 버전에 `git-<sha>` 태그와 정해진 메시지가 붙어 다음 배포의 커밋 확인을 통과한다. 변수 이름만 기록에 남고 값은 출력하지 않는다. 코드 커밋이 바뀌는 경우에는 이 길을 쓰지 않는다.
- 표시(`git-<sha>` 태그·정해진 메시지)가 없는 활성 Chat 엣지 버전은 지금처럼 멈춘다. 운영자가 활성 버전의 커밋을 알고 있으면 `--active-sha <전체 40자리 SHA>` 로만 넘길 수 있고, 그 SHA 의 앞 8자리가 현재 서빙 중인 화면 자산의 `?v=<sha8>` 스탬프와 같을 때만 통과한다. 통과하면 `WORKER_ACTIVE_SHA_OVERRIDE=` 줄이 기록에 남고 계획에 `via=operator-supplied` 로 표시된다.

실제 배포 요청은 `main`과 고정된 전체 SHA, 각 워크플로의 확인 문구를 사용한다. 실행 ID, 운영 작업 결과, 활성 버전의 SHA를 기록한다. Worker 갱신 후에는 QA 로그인으로 인증 상태와 짧은 합성 음성의 전사를 확인한다. 같은 SHA로 재실행하면 Worker 변경이 이미 반영된 경우에도 이 점검을 다시 수행한다.

실패하면 다음 배포 단계로 넘어가지 않는다. 기록된 실행과 `WORKER_PREVIOUS_VERSION`으로 현재 버전을 대조한다. B62의 단계 배포 실패 시 실행 로그에서 자동 복원을 확인한다. 승격 후 별도 복원이 필요하면 기존 B62 게이트의 `rollback_production_code`로 기록된 버전을 복원한다. 음성 활성화 워크플로에는 복원 모드가 없으므로, 승인된 Cloudflare 버전 복원 절차에서 실제로 갱신된 STT·grant의 기록된 이전 버전을 사용한다. 같은 SHA의 재실행에서 문제가 난 경우 최초 갱신을 기록한 로그에서 이전 버전을 찾는다.

### GitHub 일시 오류와 중단 표시

GitHub를 부르는 곳은 아래 표와 같고, 다시 시도할 때마다 한 줄
`GITHUB_RETRY=<호출 이름> attempt=<n> reason=<상태 코드 또는 오류 종류>` 를 남긴다.
토큰과 응답 본문은 출력하지 않는다.

| 호출 | 종류 | 처리 |
|---|---|---|
| 실행 상태 조회, 작업 목록, 지난 실행 목록, 지난 로그(`gh api`, `gh run view`) | 읽기 | 5xx, 408, 429, 2차 속도 제한 403, 연결 끊김, 시간 초과는 2·4·8·16·30초 간격으로 최대 5번 다시 시도한다. 401, 403, 404, 422 같은 확정 오류와 1차 속도 제한 소진은 바로 멈춘다 |
| 배포 직전 main 확인(`git ls-remote`), 로컬 `git fetch`, 서버 쪽 `git fetch` 확인 | 읽기 | 같은 규칙 |
| 서버에 올리는 실행 스크립트 안의 `git fetch` | 읽기 | 3·6·9·12·15초 간격으로 최대 5번 |
| 워크플로 실행 요청(`dispatches`) | 쓰기 | 그대로 다시 보내지 않는다. 먼저 이미 시작된 실행(같은 워크플로, 같은 SHA, main, 10분 안에 생성)을 15초 간격으로 두 번 조회해 하나면 그 실행을 이어서 기다리고(`GITHUB_RESUME=`), 여러 개면 멈추고, 없을 때만 다시 요청한다(최대 5번). 400번대 확정 오류는 조회 없이 바로 멈춘다 |
| Cloudflare API, Wrangler, 서버 상태 확인 | GitHub 아님 | 이 규칙의 대상이 아니다 |

시작 단계에서 `-Sha` 가 origin/main 과 다르면 `RELEASE_ABORT=sha_not_main sha=<..> main=<..>`
한 줄을 남기고 종료 코드 2로 끝난다.

## 배포마다 새 소식 쓰기 규칙 (#7847 4번, 운영 기준 6-4)

배포가 **성공으로 끝나면** 그 배포에 들어간 변화를 새 소식으로 올린다. 순서:

1. **범위 고르기.** 이전 배포 SHA .. 이번 배포 SHA 사이의 머지 중에서
   사용자가 느낄 변화만 고른다. 아직 운영에 안 나간 변화(다음 배포분)는
   넣지 않는다.
2. **쉬운 말 초안.** 항목 1~5줄, 종류는 `improved`(더 나아진 것)·`fixed`(고친 것).
   기술 용어, 페르소나 이름, 모델·공급자 이름, 내부 이슈 번호는 쓰지 않는다.
3. **출처는 셋 중 하나.** `ai_tester`(AI 테스터가 찾아 준 것) / `user`(사용자
   의견으로 고친 것) / `none`(없음). 사용자 의견으로 고친 항목은 의견 행을
   연결한다(`--feedback fb_...`).
4. **CTO 확인.** 초안과 출처 구분을 CTO 가 먼저 본다.
5. **dry-run → 올리기.** `apps/padiem-chat/tools/chat_news_publish.py` 로
   먼저 dry-run(기본 동작, `--apply` 없음)을 출력해 실제 문구·길이 검사를
   확인한 뒤, `--apply` 로 올린다.

```bash
# dry-run (운영, 배포 트리 기준 — 아무것도 쓰지 않는다)
sudo -u root /opt/padiem/chat-com2/venv/bin/python \
  /opt/padiem/com2-deploy/ops/apps/padiem-chat/tools/chat_news_publish.py \
  --version 2026.11.18 --kind improved --source ai_tester \
  --title "..." --detail "..."

# 확인 후 올리기 (--apply 를 붙일 때만 쓴다; 의견 연결은 --feedback)
... chat_news_publish.py --version 2026.11.18 --kind fixed --source user \
  --title "..." --detail "..." --feedback fb_<32hex> --apply
```

성공한 실제 배포는 검증을 통과한 뒤 마지막에 그 배포분 **새 소식 초안 후보**를
파일로 남긴다. `deploy/chat-release/news_draft_candidates.py` 가 직전 배포
SHA(마지막으로 성공한 배포 로그의 `SHA=` 줄, 없으면 `--prev-sha`)부터 이번 배포
SHA 사이의 머지 PR 을 바뀐 경로로 나눠
`deploy/chat-release/news_drafts/<날짜>-<sha8>.md` 에 쓰고, 만든 경로를
`NEWS_DRAFT=` 로 출력한다. 게시는 하지 않는다. 이 단계가 실패하면
`NEWS_DRAFT_SKIP=` 경고 한 줄만 남고 배포 결과와 종료 코드는 바뀌지 않는다
(`-DryRun` 과 검증 실패 시에는 실행하지 않는다).
