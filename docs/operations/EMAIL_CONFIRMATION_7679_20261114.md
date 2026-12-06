# 공용 로그인 선택 확인 메일 (#7679, 2026-11-14)

이메일로 가입한 직후 "본인이 맞으면 눌러 주세요" 메일을 한 통 보낸다. 누르지 않아도 계정은 그대로 쓴다.
누르면 그 계정의 다음 로그인부터 서비스에 넘기는 프로필의 `email_verified` 가 참이 된다.

## 흐름

1. 이메일 가입이 끝나면 인증 서버가 Chat 의 서명 경로(`/internal/email-confirmation/send`)에 메일을 요청한다.
   가입 응답은 이 요청을 기다리지 않고, 요청이 실패해도 가입은 그대로 끝난다.
2. Chat 은 링크를 만들어 기존 메일 채널로 보내고 토큰의 해시만 답한다. Chat 에는 아무것도 저장하지 않는다.
3. 인증 서버는 그 해시와 만료 시각(7일)만 레지스트리에 둔다. 토큰 원문은 메일에만 있다.
4. 링크를 열면 확인 화면이 나오고, 버튼을 눌러야 확인된다(링크를 여는 것만으로는 확인되지 않는다).
5. 클라이언트 설정의 `email_confirmation_redirect_uris`에 복귀 주소가 있으면 버튼 뒤 그 첫 번째 주소로 이동한다. 이 주소는 서버가 고르는 정확한 HTTPS 허용 목록이며 브라우저 입력으로 바꿀 수 없다. 설정하지 않은 클라이언트는 기존 완료 문구를 그대로 본다.
6. 확인 기록은 계정을 연결할 때의 자격 증명에 묶이고, 계정을 지우면 같이 지워진다.
7. Chat의 페르소나 키 계정은 발송 대상에서 제외한다. Chat이 요청의 계정 ID를 서버 DB에서 확인하며 조회할 수 없으면 발송하지 않는다.

## 스위치

| 이름 | 읽는 곳 | 기본 |
|---|---|---|
| `PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED` | 인증 서버 Worker·DO, Chat | 꺼짐 |

비밀번호 찾기·복구 스위치와 서로 독립이다. 꺼져 있으면 메일 요청이 없고, 확인 화면 경로가 없고(404),
이전에 확인한 계정의 프로필도 `email_verified: false` 로 나간다.

## 켜기 전에 확인할 것

- **프로필을 받는 서비스의 정책.** `email_verified: true` 를 운영자 허용 목록 같은 판정에 쓰는 서비스가 있으면,
  메일 확인을 마친 이메일 가입 계정도 그 판정을 통과한다. 지금까지 이메일 가입 계정은 항상 `false` 였다.
  Chat 은 이 값을 권한 판정에 쓰지 않는다. 다른 서비스는 켜기 전에 확인한다.
- 메일 채널이 Chat 에 설정돼 있는지(`mail_channel_env.py` 의 이름. 값은 출력하지 않는다).

## 기존 계정 일괄 처리

`apps/padiem-auth/tools/backfill-email-confirmations.mjs`와 같은 관리자 자격으로만 호출하는 내부 경로가 있다. 스크립트 기본값은 dry-run이며 전체·기존 확인·처리 후 확인·남은 계정 수만 출력한다. 개인정보와 자격값은 출력하지 않는다.
`--apply`일 때만 현재 미확인 계정의 확인 기록을 만들고, 반복 실행해도 이미 처리한 계정은 다시 바꾸지 않는다. 메일은 보내지 않는다. 기능 스위치가 꺼져 있어도 미리 실행할 수 있다.

## PITR 백업과 되돌리기 (#2150)

Chat SQLite 신호는 기존 `backup.py`로 남긴다. `google-account-registry`의 저장소 전체는 Cloudflare PITR 보관 지점을 쓴다. 행 데이터 파일을 서버에 남기지 않는다. 납출용 `state-backup.mjs`·파일 저장 방식은 이 흐름에서 쓰지 않는다.

공식 저장 API는 `ctx.storage.getCurrentBookmark()`, `ctx.storage.onNextSessionRestoreBookmark(bookmark)`다. PITR 보존은 현재 기준 최근 30일이고 `getBookmarkForTime`만 시점을 지정할 수 있다. `onNextSessionRestoreBookmark`는 다음 재시작에 SQL·KV 저장 전체를 그 지점으로 복원하고, 복원 직전을 나타내는 되돌리기용 북마크를 돌려준다. `ctx.abort()`로 재시작한다. local workerd에는 내구 이력이 없어 이 API가 지원되지 않으므로 북마크 실패는 켜지 않는다.

대상은 백필이 직접 바꾸는 `google-account-registry` 한 객체다. 관리자 비밀만 쓰는 내부 경로는 다음과 같다.

- `POST /internal/admin/pitr/bookmark`: 현재 북마크를 반환한다.
- `POST /internal/admin/pitr/restore`: 예약형 `{bookmark, apply:true}`만 받아 다음 재시작에 복원을 예약하고 예약형 응답의 undo 북마크를 기록한다. 실제 reset은 요청이 끊긴 것으로 보일 수 있다. 재생성된 객체를 다시 확인한다.

로컬 메타파일에는 DO 이름, 북마크, 실행 UUID와 시각만 저장한다. 계정 행·메일·비밀번호 해시·토큰 원문은 포함하지 않는다. 폴더 0700, 파일 0600이며 손상된 메타파일은 거절한다. `capture-pitr-bookmark.mjs --file ...`에서도 캡처 실패·기존 파일 덮어쓰기 실패는 허용하지 않는다. 북마크 문자열 자체는 비밀번호가 아니지만 일반 stdout에는 출력하지 않는다.

```sh
node apps/padiem-auth/tools/capture-pitr-bookmark.mjs --file <운영-메타-폴더>/before.json
node apps/padiem-auth/tools/backfill-email-confirmations.mjs --bookmark-file <운영-메타-폴더>/before.json
node apps/padiem-auth/tools/backfill-email-confirmations.mjs --bookmark-file <운영-메타-폴더>/before.json --apply
```

첫 apply에서 새 실행 UUID를 쓰고 `email_confirmations`에 `adoption_id`와 처리 시각도 넣는다. 기존 확인 기록은 건드리지 않는다. 북마크 부재·메타파일 다이제스트 불일치·UUID 불일치에서 --apply는 쓰기 전에 멈춘다.

### 먼저 제한 되돌리기, 그다음 PITR 복원

백필 적용 직후 문제가 있으면 `restore-auth-state.mjs`를 먼저 쓴다. 같은 `adoption_id`와 `confirmed_at`가 모두 일치하는 줄만 지우며, 직접 메일을 확인한 계정(`adoption_id IS NULL`)은 건드리지 않는다. 시각이 달라진 줄은 복원하지 않고 conflicting 결과를 보고한다. 메타파일에 백필 실행 ID와 시각이 없으면 거절한다. 다른 실행 ID를 사용한 백필은 각각 독립 트랜잭션이다.

```sh
node apps/padiem-auth/tools/restore-auth-state.mjs --file <운영-메타-폴더>/before.json
node apps/padiem-auth/tools/restore-auth-state.mjs --file <운영-메타-폴더>/before.json --apply
```

제한 복원으로도 해결 못하면 `--pitr --apply`를 승인된 운영 절차로 쓴다. **PITR는 email_confirmations가 아닌 객체 전체를 되돌린다. 북마크 이후의 로그인·가입·확인 메일 기록·다른 모든 쓰기가 사라진다.** 서비스 입력을 멈추고 복원 지점을 확인한 뒤만 실행한다. 다음 호출에서 복원된 DO를 확인하며, 계정 수·email_confirmations 수·로그인·나이 확인을 다시 확인한다. 바로 되돌리는 북마크를 별도 파일로 보존한다.

```sh
node apps/padiem-auth/tools/restore-auth-state.mjs --file <운영-메타-폴더>/before.json --pitr
node apps/padiem-auth/tools/restore-auth-state.mjs --file <운영-메타-폴더>/before.json --pitr --apply
```

처리 수·시험 가입·복귀 주소·재현 확인과 필요한 복구 검토가 모두 끝난 뒤 메타파일을 삭제한다.

## 켜는 순서

1. Chat 과 인증 서버에 이 변경을 모두 배포한다. 스위치가 꺼져 있으면 동작이 바뀌지 않는다. Chat DB 백업 후 PITR 북마크를 받아 메타파일 0600으로 검증한다.
2. dry-run으로 수 확인 → --apply → 같은 북마크의 실행 ID·확인 기록 수 확인.
3. Chat 에서 먼저 켠다(경로가 생긴다). 그다음 인증 서버에서 켠다.
4. 시험 계정으로 가입 → 메일 → 버튼 → 클라이언트 복귀 주소 → 다시 로그인해 프로필을 확인한다.
5. 문제 시 먼저 실행 표식으로 확인 기록만 되돌린다. 더 넓은 손상이 있으면 입력을 멈추고 PITR로 복원한다. 모두 확인되면 메타파일을 삭제한다.

끄는 순서는 반대다. 코드를 이전 버전으로 되돌려도 일괄 처리한 확인 기록은 지워지지 않으므로 스위치부터 내린다.

## 보내는 양

- 같은 출처에서 한 시간에 3통, 서비스 전체로 하루 500통까지. 넘으면 메일만 건너뛰고 가입은 그대로 끝난다.
- 이미 확인한 계정, 지워졌거나 차단된 계정에는 보내지 않는다.

## 알려진 한계

- 다시 보내기 화면은 없다. 메일을 놓쳤거나 7일이 지나면 그 계정은 확인되지 않은 채로 남는다.
- 스위치를 켜기 전에 가입한 계정에는 메일이 가지 않는다.
- 이미 로그인해 있는 세션의 프로필은 다음 로그인 때 바뀐다.
