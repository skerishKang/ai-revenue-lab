# 북AI (BookAI)

읽고, 묻고, 기억하는 책. StoryMemory 1.1에서 분리한 앱이며 성경을 포함한 모든 책에 적용합니다. `apps/storymemory/`는 기존 1.0 앱입니다.

배포 대상은 새 Cloudflare Pages 프로젝트 `bookai`, 도메인은 `bookai.padiem.net`입니다. PR·머지·배포·도메인 연결은 CTO가 담당합니다.

## 운영 주소

- 운영: https://bookai.padiem.net
- Pages 미리보기(pages.dev): https://bookai-3to.pages.dev (2026-11-05 확인)
- 롤백 배포 ID: 40fe3f10-6a88-4241-8c5c-cec87a2110c7 (2026-11-05 확인, source 6ac5fca)
- Cloudflare 계정: Charliekant (끝 6932)

```sh
npx -y wrangler@4.156.0 pages deploy apps/bookai/public --project-name bookai --branch main
```

Pages 배포는 프로젝트 변수·비밀을 바꾸지 않습니다.

배포 전에 `EXCLUDED_ASSETS.md`의 제외 자산을 확인합니다. 이 브랜치에서는 운영 배포나 비밀 변경을 하지 않습니다.

## 읽기 화면 저장

`bookai-bootstrap.js`가 같은 주소의 기존 localStorage 기록을 IndexedDB로 이전하고 캐시를 준비한 뒤 읽기 화면을 시작합니다. 원본 localStorage 기록은 삭제하지 않습니다. 기존 주소의 기록은 백업 파일을 내보내 북AI에서 불러옵니다.

읽기 위치·메모·밑줄·저장한 AI 대화는 `BookAIStorage`를 통해 `bookai-slots-v1` IndexedDB의 현재 칸에 저장됩니다. 메모 120개·표시 80개·주석 500개의 기존 잘림을 제거했습니다. 화면의 저장 완료 표시는 IndexedDB 커밋 이후에 표시합니다. 로그인하지 않아도 기기 저장이 작동합니다.

## 로그인과 자동 동기화

공통 로그인은 `client_id=b61`, 콜백은 `https://bookai.padiem.net/auth/callback`입니다. Worker의 HttpOnly 세션에서 확인한 계정 ID로 동기화합니다. 브라우저에는 서명 비밀을 보내지 않습니다.

`bookai-records.js`가 기록별로 안정적인 ID·책·위치·종류·수정 시각을 만들고, `bookai-local-db.js`가 기록과 전송 대기열을 함께 커밋합니다. `bookai-sync.js`는 로그인 후 앱 시작·30초 간격·온라인 복귀 때 GET since, 변경 후 모아서 POST합니다. 실패한 전송은 IndexedDB 대기열에 남겨 재시도합니다. 수정 시각이 큰 기록이 우선하며 삭제 표시도 다른 기기에 적용합니다. 규격 v1은 서버 도착 시각이 아닌 기록의 수정 시각을 기준으로 조회하므로, 시작·재연결·주기 조회와 업로드 직후에는 전체를 다시 대조하여 늦게 올라온 오프라인 기록도 회수합니다.

컴2 이슈 #6446의 규격 v1을 사용합니다. 여러 기록은 5MiB 이하 요청으로 나눕니다. 단일 기록 자체가 5MiB를 넘으면 기기 저장은 가능하지만 그 기록은 서버 규격상 전송 대기 상태로 남습니다. 같은 밀리초에 수정한 기록들은 경계를 겹쳐 조회하여 페이지 사이에서 누락되지 않게 합니다.

손님과 로그인한 계정은 각자 다른 칸을 사용합니다. 손님 기록은 처음 로그인한 계정이 인수합니다. 로그인 확인이 늦어져도 마지막 칸을 먼저 열며, 통신이 끊긴 것만으로는 칸을 바꾸지 않습니다. 로그아웃하면 전송한 기록은 이 기기의 해당 칸에서 지우고, 전송하지 못한 기록과 기기에만 저장되는 복습 등은 본인이 돌아올 때까지 보존합니다. 읽기 설정은 기기에 남습니다.

이전 판의 `bookai-local-v1`은 되돌리기용으로 남겨 둡니다. 이전 판을 다시 열면 이전 판의 기록과 이미 서버에 보낸 항목을 볼 수 있고, 새 판에서 아직 보내지 못한 기록은 새 판에서만 확인할 수 있습니다. 탈퇴한 계정의 원본은 예외로 정리합니다.

필요한 Pages 비밀 이름(값은 CTO가 설정):

- `BOOKAI_AUTH_CLIENT_PRIVATE_JWK`
- `BOOKAI_COM2_SYNC_SECRET`

AI 질문은 `public/_worker.js` → `POST https://chat.padiem.net/api/bookai/ask` → 컴2 Chat 등급 판정·하루 한도 → B14 등급 경로로 갑니다. 서명은 기록 API·키 로그인과 같은 `BOOKAI_COM2_SYNC_SECRET` HMAC 규격이며 서명 글자에 경로(`/api/bookai/ask`)가 들어갑니다. 북AI 코드에는 고정 모델 이름이 없고 모델 순서는 B14 registry가 정합니다. 로그인 사용자는 PADIEM 계정 등급(Free/Plus/Pro/Max/관리자)을 따르고, AI 고객 키 세션은 매 요청 키 폐기 여부를 확인하며 한도가 없습니다. 로그인하지 않은 손님은 Free와 같습니다. 하루 한도에 닿으면 AI 질문 판에 `오늘 AI 질문을 다 썼어요` 안내와 Chat과 같은 등급 이름이 표시됩니다. `<thought>` 제거와 읽기 범위의 근거 검증은 계속 북AI Worker가 합니다.

## 배포용 정적 파일 만들기

저장소 루트에서 `node apps/bookai/scripts/build-shell.cjs`를 실행합니다. 기본 산출물은 `apps/bookai/dist`이며 이미 존재하는 경로에는 쓰지 않습니다. 다른 새 출력 폴더를 명령의 마지막 인수로 지정할 수도 있습니다. 이 명령은 배포하지 않습니다.

- 빌드에서는 `CF_PAGES_COMMIT_SHA` 또는 체크아웃의 `git rev-parse HEAD`를 사용합니다. 원본 `public/version.json`은 미빌드 상태를 `null`로 두고 산출물에만 실제 커밋을 기록합니다.
- 실행 파일 이름에는 내용 지문을 붙이고 먼저 받습니다. 스타일은 기존 자리와 순서에 그대로 넣습니다. 별도 주소가 필요한 스타일은 원래 참조를 유지합니다.
- 배포 담당자가 빌드 명령과 산출물 경로를 적용해야 합니다. 원본 `public`을 그대로 게시하면 파일 이름과 빌드 번호가 갱신되지 않습니다. 첫 문서와 버전 응답은 항상 재검증하고 내용 지문이 붙은 자산에만 장기 캐시를 적용합니다.

## 검증

`tests/bookai-reader-sync.browser.cjs`는 실제 읽기 화면에서 다음을 검증합니다.

1. 기존 715개 메모·AI 저장·밑줄/주석 및 읽기 위치 이전 후 내용 일치, 원본 보존.
2. 화면에서 6MiB 초과 메모 저장, 새로고침, 편집 화면에서 내용 전체 복원.
3. 오프라인 기록 저장 후 온라인 복귀 시 자동 전송.
4. 두 브라우저 기기의 독립 기록 병합·최신 수정 반영·삭제 전파와 재시작 후 유지.

컴2와 로그인 응답은 모의 서버로 검증하며 운영 서비스 접속 성공을 뜻하지 않습니다. `tests/bookai-sync-runtime.test.cjs`는 시작 순서·같은 시각의 620개 기록·요청 크기 분할도 검증합니다.

```sh
python -m http.server 18941 --bind 127.0.0.1 --directory apps/bookai/public
# Playwright와 Chrome이 있는 환경에서 B61_BASE_URL / B61_CHROME_PATH 설정 후 실행
node apps/bookai/tests/bookai-reader-sync.browser.cjs
node apps/bookai/tests/bookai-sync-runtime.test.cjs
```

`DB_MIGRATIONS/`, 기존 패치 노트와 자산 매니페스트는 원본 보관 자료입니다.

AI 전송 시험: `node apps/bookai/tests/apps-ai-transport.test.mjs` (두 앱의 서명·답변·1.0 대체 경로·정책 거부), 양 앱의 `test_thought_filter.cjs`.

## 성경 검색 색인 재생성

성경 본문 검색은 `public/content/bible-web/search-index/`의 생성 파일을 사용하며, 텍스트 검색 때만 불러옵니다. 성경 장 JSON이나 매니페스트를 갱신한 뒤에는 색인을 다시 만듭니다.

```sh
node apps/bookai/scripts/build-bible-search-index.cjs
```

생성기는 기존 성경 콘텐츠 옆에 검색 색인 매니페스트와 12개 JSON 샤드를 씁니다. 원본 데이터 변경과 생성 파일을 함께 커밋해 정적 Pages 배포가 같은 색인을 제공하게 합니다.
