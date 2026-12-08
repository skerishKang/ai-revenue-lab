# #9586 scout_draft 1단계

## 목적
러브트리 링크 초안 창구. 초안만 반환하고 저장·수정 기능은 두지 않는다.

## 공개 경계
- `POST /api/pilot/v1/tasks/scout_draft`
- 요청 헤더:
  - `x-padiem-app-id: lovetree`
  - `x-padiem-app-key: <비공개 러브트리 전용 앱 키>`
- 입력은 공개 영상 메타데이터, 꼬리표 후보 최대 50개와 그 카탈로그 버전,
  감정 선택 목록, locale만 허용합니다. 설명·챕터·개인 자료는 넣지 않습니다.
- 출력은 제목 80자 이하, 후보 안에서 고른 꼬리표와 확신 정도, 새 꼬리표
  제안 최대 3개, 감정 선택지에서 최대 2개, `status` (`ok`, `partial`,
  `unavailable`) 로 재구성합니다. 모델이 준 임의 필드와 후보 밖 키는 남기지 않습니다.
- 응답이 8초를 넘으면 `unavailable`을 먼저 돌려주고, 같은 열쇠
  `(video.id, tag_catalog_version, locale)`의 계산은 앞에서도 저장합니다.
  다음 요청은 저장된 초안을 바로 돌려줍니다.

## 설정 이름
비밀값은 코드·문서에 넣지 않습니다. 배포측 비밀 저장소에 아래 이름으로 두세요.

- `PADIEM_LOVETREE_SCOUT_CLIENT_KEY`: 러브트리 앱 키
- `PADIEM_LOVETREE_SCOUT_API_KEY`: 무료 모델 공급자 키
- `PADIEM_LOVETREE_SCOUT_COMPLETION_URL`: HTTPS 완료 URL
- `PADIEM_LOVETREE_SCOUT_FREE_MODEL`: 첫 무료 모델 설정값
- `PADIEM_LOVETREE_SCOUT_FREE_FALLBACK_MODEL`: 혼잡 시 대체 무료 모델 설정값
- `PADIEM_LOVETREE_SCOUT_STORE_PATH`: 전용 SQLite 저장소 경로

키 발급은 CTO가 배포 비밀을 새로 발급하고 러브트리 서버 설정에만 넣습니다.
코드·PR·문서에는 이름과 발급 위치만 남깁니다.

## 저장·장부
- 초안 재사용 저장소와 호출 장부는 같은 전용 저장소 안에서 테이블을 나눕니다.
  기존 Chat/Claw 호출 집계·사용자 한도와 섞지 않습니다.
- 장부는 `app_id=lovetree`, `task=scout_draft`, 결과와 응답 시간을 남기고
  사용자 식별자나 한도를 두지 않습니다.
- 경로가 비어 있으면 프로세스 안 임시 저장소를 씁니다. 운영 배포에서는 전용
  경로를 지정해야 재시작 뒤에도 초안이 남습니다.

## 시험
- `apps/korean-ai-platform/tests/test_9586_scout_draft.py`
  - 후보 밖 꼬리표·초과 개수가 응답으로 나가지 않음
  - 잘못된 JSON이면 `unavailable`, 잘못된 모양이면 `partial`
  - 느린 계산은 앞 응답과 뒤 저장으로 동작
  - 전용 장부와 개인 한도 없음
  - 프롬프트에 공개 컨텍스트만 포함
  - 저장·수정 창구가 없음
  - 형식 검사를 끄면 변이가 잡힘
  - 혼잡 시 무료 대체 모델 한 번
  - 전용 앱 키 검증
  - SQLite 전용 저장소 분리
- 실제 외부 호출은 시험하지 않습니다. 모델 응답은 모두 가짜로 대체합니다.
