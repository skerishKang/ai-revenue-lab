# Padiem Connector — Android 기초 앱

스마트폰에서 사용자가 허용한 폴더를 고르고, 그 폴더의 파일 목록과 UTF-8 TXT 내용을
앱 화면에서 확인하는 Android 기초 앱입니다. 이번 단계는 **스마트폰 내부 열람만** 지원합니다.

- 패키지명: `com.padiem.connector`
- 버전: `0.2.0` (versionCode 2)
- 최소 Android: 8.0(API 26)
- 대상 Android: 16(API 36)
- 언어: Kotlin, Android Views/XML
- 저장소 접근: Android Storage Access Framework(SAF)만 사용
- 서버 연결: Chat 계정 로그인과 이 휴대폰 등록(#9758). 작업 받기는 다음 단계입니다.
- 네트워크 권한: `INTERNET` (Chat 로그인·등록)

## 이번 범위

- 시스템 폴더 선택 화면(`ACTION_OPEN_DOCUMENT_TREE`)으로 허용 폴더 선택
- 선택한 폴더의 바로 아래 파일 목록 표시(하위 폴더 제외, 최대 300개 표시)
- `.txt` 파일을 선택하면 UTF-8로 디코딩해 화면에 표시(최대 128 KB)
- 영구 URI 권한을 저장해 앱을 다시 열어도 같은 폴더 재사용
- 접근 권한 취소, 폴더 없음, 파일 삭제, 읽기 실패를 서로 다른 메시지로 표시
- 폴더 선택 해제 시 저장된 영구 권한도 해제

이번 범위가 아닌 것: 서버 등록, Chat/Claw 연동, 파일 업로드, 파일 쓰기/삭제,
전체 저장소 접근, 접근성 서비스, 루트 권한, 하위 폴더 탐색, Google Play 출시.

## 빌드

필요 도구:

- JDK 17
- Android SDK Platform 36, Build-Tools 35.0.0 이상
- Android Studio(최신 안정판) 또는 명령줄 Gradle wrapper

```bash
cd apps/padiem-android-connector
./gradlew :app:assembleDebug
```

디버그 APK: `app/build/outputs/apk/debug/app-debug.apk`

서명된 릴리스 테스트 APK를 만들려면 프로젝트 루트에 **커밋하지 않는**
`keystore.properties`를 두고 `assembleRelease`를 실행합니다.

```properties
storeFile=E:/path/to/test-keystore.jks
storePassword=...
keyAlias=...
keyPassword=...
```

```bash
./gradlew :app:assembleRelease
```

`keystore.properties`, `*.jks`, `local.properties`는 `.gitignore`에 포함되어 있습니다.
테스트 서명 키는 공개 저장소·이슈·로그에 올리지 않습니다. Play 출시용 키가 아닙니다.

`local.properties`에는 Android SDK 경로를 지정합니다.

```properties
sdk.dir=C\:/Users/<사용자>/AppData/Local/Android/Sdk
```

## 스마트폰 설치 방법 (쉬운 순서)

### 방법 A — USB와 adb

1. 스마트폰에서 **설정 > 휴대전화 정보 > 소프트웨어 정보**를 눌러 빌드 번호를 7번 탭해
   개발자 옵션을 켭니다.
2. **설정 > 개발자 옵션 > USB 디버깅**을 켭니다.
3. USB 케이블로 PC와 연결하고 폰 화면의 "USB 디버깅 허용"을 눌러 허용합니다.
4. PC에서 아래 명령을 실행합니다.

```bash
adb install -r PadiemConnector-0.2.0-test.apk
```

### 방법 B — APK 파일을 폰으로 옮기기

1. APK 파일을 USB, 메신저, 클라우드 등으로 스마트폰에 옮깁니다.
2. 폰의 **파일** 앱(또는 다운로드 알림)에서 APK를 탭합니다.
3. "출처를 알 수 없는 앱 설치" 안내가 나오면, 파일 앱에 대해 **허용**을 선택합니다.
   (Android 8 이상은 앱별 설치 허용 방식입니다.)
4. 설치를 누릅니다. 테스트용 APK이므로 Play Protect 경고가 나올 수 있습니다.
5. 이미 다른 서명 키로 설치된 같은 패키지가 있다면 먼저 삭제한 뒤 설치합니다.

## 사용 순서

1. 앱을 엽니다. 서버 연결 상태가 **"아직 연결되지 않음"** 으로 표시되는지 확인합니다.
2. **폴더 선택**을 누릅니다.
3. 시스템 폴더 선택 화면에서 허용할 폴더를 엽니다.
   Android 11 이상에서는 내부 저장소 루트와 `Download` 루트 자체는 선택할 수 없으므로,
   `Documents/PadiemTest`처럼 그 안의 폴더를 선택합니다.
4. 아래쪽 **이 폴더 사용**을 누르고 확인 대화상자에서 **허용**을 누릅니다.
5. 앱에 폴더 이름과 파일 목록이 표시됩니다.
6. `.txt` 파일을 탭하면 아래 **TXT 내용** 영역에 UTF-8 본문이 표시됩니다.
7. 앱을 완전히 닫았다가 다시 열어도 같은 폴더의 목록이 다시 표시됩니다.
8. **폴더 선택 해제**를 누르면 저장된 권한과 선택 상태가 지워집니다. **새로고침**은 목록을 다시 읽습니다.

### 오류 표시

- **읽기 권한 취소됨**: 시스템 설정에서 앱의 폴더 권한이 취소된 상태입니다. 폴더를 다시 선택합니다.
- **폴더를 찾을 수 없습니다**: 선택한 폴더가 삭제되었거나 이동했습니다.
- **파일이 삭제되었거나 접근할 수 없습니다**: 목록을 읽은 뒤 파일이 사라진 경우입니다. 새로고침합니다.
- **파일을 읽지 못했습니다**: 제공자 오류·I/O 오류입니다. 잠시 후 다시 시도합니다.

## 검증

- JVM 단위 테스트 18개 통과: UTF-8/BOM/잘린 멀티바이트 문자, 크기 표시, TXT 판별, 오류 분류
- Android Lint: 오류 0건(경고는 비차단 항목)
- 서명 APK: APK Signature Scheme v2/v3 검증
- 에뮬레이터(Android 16, API 36): 폴더 선택, 파일 목록, TXT 본문, 빈 파일·비 TXT·대용량 잘림 안내,
  파일 삭제 오류, 강제 종료 후 권한 재사용, 권한 취소 표시, 새로고침, 선택 해제를 확인했습니다.
- 권한 취소 상태는 디버그 빌드에만 포함되는 `DebugRevokeReceiver`(`android.permission.DUMP`
  보유자만 호출 가능)로 재현했습니다. 릴리스 APK에는 포함되지 않습니다.
- 실기기 검증: 연결된 테스트폰이 `unauthorized` 상태여서 미완료입니다.

## 기기 등록 동의 버전 (#7732)

- 이 앱이 보내는 동의 버전은 `AndroidConnectorContract.ENROLLMENT_CONSENT_VERSION`
  (`android-enrollment-consent-v1`)입니다. 기준은 서버의 허용 목록
  `CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS`(`packages/padiem-control-plane/padiem_control_plane/padiem_connector_enrollment.py`)이고,
  앱 값은 그 목록을 따릅니다. `apps/padiem-chat/tests/test_7732_consent_version_single_source.py`가 둘이 같은지 확인합니다.
- 동의 화면은 `EnrollmentConsentDialog`, 문구는 `strings.xml`의 `enrollment_consent_*`입니다.
  확인란을 직접 체크해야 `동의하고 등록`이 켜지고, 그때만 `ConnectorEnrollmentClient.requestChallenge`가 요청을 보냅니다.
- 문구를 바꾸면 버전 숫자를 올리고, 서버 목록과 이 앱 값을 한 변경에서 함께 고칩니다.
  서버가 받지 않는 버전을 보내면 `403 connector_enrollment_explicit_consent_required`와
  "앱을 최신 판으로 업데이트한 뒤 동의 화면을 다시 확인해 주세요" 안내가 옵니다.
- 앱의 `이 휴대폰 등록` 버튼이 이 동의 화면을 엽니다(#9758). 취소하면 아무 요청도 보내지 않습니다.

## Chat 로그인과 휴대폰 등록 (#9758)

- 로그인: 기존 안드로이드 로그인 넘겨받기(`/auth/android/handoff`, `apps/padiem-chat/app/android_auth_routes.py`)를 씁니다.
  앱이 8자리 코드를 보여 주고 브라우저를 열면, 사용자가 Google 로그인을 마치고 브라우저에 그 코드를 넣습니다.
  앱은 3초마다 상태를 확인하다가 확인되면 한 번 받아 가고, 서버는 웹과 같은 `padiem_session`을 줍니다.
  앱에는 비밀번호를 저장하지 않습니다. Google로 로그인하는 Chat 계정만 이 경로를 씁니다.
- 저장: 세션은 AndroidKeyStore 키로 봉인한 `no_backup` 파일(`KeystoreChatSessionVault`)에만 둡니다.
  기기 자격 증명과 같은 봉인 방식(`KeystoreSealedFile`)이고 키와 파일은 따로입니다. 일회용 받기 비밀값은 메모리에만 둡니다.
  shared preferences에는 기기 핸들과 등록 기록(불투명 참조)만 들어갑니다.
- 등록: 동의 화면 → `/api/claw/connector/android-enrollment/challenge`(세션 쿠키와 `Origin: https://chat.padiem.net`)
  → `/api/claw/connector/enrollments/redeem`(세션 없이 소유 증명만) → 영수증과 함께 온 `device_credential_b64`를
  AndroidKeyStore로 봉인한 기기 자격 증명 저장소에 `saveAndConfirm`하고 다시 읽어 바이트까지 같은지 확인한
  뒤에만 등록 기록을 남기고 `연결됨`으로 표시합니다. 저장이나 되읽기가 실패하면 연결된 것으로 표시하지 않습니다.
- 실패 안내: 로그인 만료(401), 동의 문구 판 다름(403, 서버 안내 그대로), 요청 형식(400), 요청 출처(403),
  서버에 기능 미개통(404/405), 서버 확인 단계 미개통, 서버 사용 불가(503), 네트워크가 각각 다른 문구로 나옵니다.
  서버 확인 거부 코드 `pairing_challenge_expired`, `pairing_challenge_already_redeemed`, `invalid_pairing_proof`,
  `enrollment_consent_withdrawn`에도 각각 구분되는 안내가 나옵니다.
- 연결 해제: `/api/claw/connector/android-enrollment/disconnect`에 세션 쿠키와 `Origin: https://chat.padiem.net`,
  본문 `{device_id, confirmed: true}`를 보내 서버에서 그 기기의 결합·자격 증명과 등록 동의를 끊습니다.
  서버가 200을 준 때에만 앱의 등록 기록과 기기 자격 증명을 지웁니다. 401이면 세션 만료를 안내하고,
  그 밖의 실패는 일반 실패를 안내하며 둘 다 로컬 기록과 자격 증명은 그대로 둡니다.
- 로그아웃: `/api/auth/logout`으로 서버의 그 세션 하나를 끊고, 서버 응답과 관계없이 앱의 세션을 지웁니다.

## 다음 단계

서버 연동 단계에서는 기존 PADIEM 계정·기기 소유권·권한·작업 전달·결과 반환 계약을
재사용해야 합니다. 이 앱에는 공용 시크릿이나 별도 인증 체계를 넣지 않습니다.
