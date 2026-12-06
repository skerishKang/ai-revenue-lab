# Chat·PC 자료 보관 기준안과 미리 보기 (#9315)

## 범위와 확인 기준

최신 `main`에서 Chat 마이그레이션 157개(마지막 `158_mcp_audit_created_dirs.sql`)를 빈 SQLite에 적용해 업무 표 144개를 확인했다. 큐는 `schema.py`의 기본 표 21개와 상태 이관 시 만들어지는 보조 표 1개를 확인했다. 아래 기간의 **현행**은 코드·설정 예시·이슈 기록의 근거를 따른다. **제안**은 검토용이며 서비스 설정에 반영되지 않았다. 운영 서버·DB·백업·비밀값에는 접근하지 않았다.

이슈 #9315 본문과 댓글 13개를 읽었다. 본문은 11월 28일~12월 1일 Chat DB가 40→343MB로 늘었고 메시지 153MB, 호출 기록과 그 색인 45MB였다고 기록한다. 12월 2일 댓글에는 첫 정리에서 커넥터 대화 3,616건, 메시지 31,862건, 실행 6,999건, 원문 6,574건, 호출 장부 60,368건을 정리했다고 적혀 있다. 이어 실시한 파일 압축 결과는 DB 343→58MB, 원문 폴더 80.7→19.6MB였다. 12월 6일 갱신도 개발 중 1일 규칙 유지를 기록한다. 이 수치는 과거 이슈 기록이며 현재 사용량은 측정하지 않았다.

## 공용·Chat 문서의 약속

| 근거 | 보관·파기 약속 |
| --- | --- |
| [공용 /privacy·/terms 제공 소스](../../apps/padiem-auth/shared-docs.mjs) | 인증 상태·코드는 만료·소진 뒤 재사용할 수 없다. 공유 계정 삭제 뒤 연결·인증 기록을 삭제하고, 삭제 처리 사실은 재생성 방지에 필요한 기간 보관한다. Chat 절에 대화 삭제 표시 즉시, 서버 원본 30일 뒤, 탈퇴 데이터 즉시 삭제를 함께 밝힌다. 보안·감사는 법령이 요구하는 기간에 한정한다. |
| [공통 개인정보처리방침 초안 제5·9조](../legal/drafts/privacy_common_ko.md)·[공통 약관 초안 제4조](../legal/drafts/terms_common_ko.md) | 목적 달성·삭제 요청·탈퇴 시 서비스 원본을 지체 없이 파기한다. 접속 기록 중 법정 자료는 3개월, 그 밖의 로그인·보안 이벤트와 기간 미확인 오류·감사 로그는 최대 90일, 확인된 호출 서비스 파일 로그는 7일로 적혀 있다. 탈퇴 증명은 최소 해시·시각만 1년 보관한다. 백업 사본은 최대 28일 안에 순환 파기하며, 이용자 PC 사본은 이용자가 관리한다. 법정 거래·세무 기록은 해당하는 경우에만 분리한다. |
| [Chat·Claw 부속 초안 제2·5·6조](../legal/drafts/services/padiem_chat_claw_ko.md) | 대화·첨부·프로젝트 파일은 이용자 삭제까지, 생성 문서는 30일, PC 작업 집계와 서버 캡처 사본은 90일, 이용자 입력·임시 데이터는 사용·만료 시점까지 둔다. 이용자 PC의 화면 캡처와 백업은 직접 관리한다. 보관 상태의 미확인 항목은 [초안 색인](../legal/drafts/README.md)에 남겨 두었다. |
| [Chat /privacy](../../apps/padiem-chat/static/privacy.html)·[Chat /terms](../../apps/padiem-chat/static/terms.html) | 대화 삭제 즉시 목록·검색에서 숨기고 첨부 원본까지 30일 뒤 서버에서 완전히 지운다고 명시한다. 탈퇴 시 소유 데이터와 로그인 계정을 즉시 삭제한다고 밝힌다. 연결 해제 시 권한을 즉시 무효화하고 일부 법정 보안·감사 기록만 별도 보관한다. 약관은 처리방침 3조를 따른다. |

## 저장 위치와 현행 정리

표의 개인정보는 이용자·기기·행위와 연결할 수 있는 식별값과 본문을 포함한다. 해시·봉인된 키·토큰 검증값도 접근이 제한돼야 하는 값이다. 유입 단위는 코드가 보여 주는 기록 발생 조건이다. 일별 실제 유입량과 평균 행 크기는 요청량과 본문 크기에 따라 달라진다.

### Chat SQLite의 전체 표

`PADIEM_CHAT_LOCAL_DATA_DIR` 아래 `chat.sqlite3`가 로컬 저장소다. 같은 마이그레이션을 쓰는 D1 경로도 있다. 로컬 원장 `padiem_local_migration_ledger`, D1 원장 `d1_migrations`, SQLite 내부 표·색인·저널은 아래 업무 표 144개와 별개다. [마이그레이션](../../apps/padiem-chat/migrations) · [로컬 저장소 구성](../../apps/padiem-chat/app/local_cpython.py)

| 종류 | 표 | 내용과 민감도 | 현행 정리·유입 단위 |
| --- | --- | --- | --- |
| 대화·검색 | `conversations`, `messages` | 제목·계정·사용자 질문·답변·PC 결과 발췌. 본문에 개인정보나 비밀값이 들어올 수 있음 | 화면 삭제는 즉시 숨김, `conversation_purge`가 30일 기본값 뒤 대화·메시지·일부 원문을 정리. 커넥터 경로는 `connector_retention` 설정과 활동 조건 적용. 대화·차례마다 증가. |
| 프로젝트·저장한 결과 | `projects`, `project_files`, `saved_outputs`, `claw_conversation_artifact_index`, `claw_document_metadata` | 프로젝트 지시, 파일명·추출 텍스트, 저장 본문, 산출물 참조·크기. 본문과 경로는 민감할 수 있음 | 프로젝트·파일·저장 결과의 사용자 삭제, 탈퇴 배치와 객체 정리. 생성 문서는 기본 30일, 웹 표 계산 임시 문서는 1일 만료와 조회 시 정리 경로가 있음. 전수 삭제 타이머는 확인되지 않음. 파일·저장·산출물당 증가. |
| 계정·설정 | `users`, `password_credentials`, `persona_keys`, `persona_key_metadata`, `padiem_account_model_selections`, `b66_memberships`, `platform_admin_roles`, `site_feedback_admins`, `ai_tester_intro` | 연락처·프로필, 권한·등급, 비밀번호 해시·로그인 키 검증값, 키 이름과 표시용 앞부분 | 사용자·권한별 현재 상태 갱신, 회수 및 탈퇴. 폐기된 로그인 키·권한 이력의 일괄 기간 정리는 확인되지 않음. 계정·역할·발급당 증가. |
| 인증 조회·연결 캐시 | `auth_validation_cache`, `auth_validation_cache_revision`, `auth_account_link_cache`, `control_plane_identity_shadow`, `worker_cache_generation` | 계정·세션 해시, 연결·폐기 상태, 캐시 세대 | `auth_validation_cache`는 조회 결과 기본 30초, 폐기 표식은 별도 TTL·영구 표식. 만료 캐시를 요청 중 정리. 세대/그림자 상태는 갱신과 탈퇴 경로. 조회·연결·세대별 규모. |
| 인증 일회 자료·남용 방지 | `password_reset_tokens`, `password_recovery_tokens`, `password_recovery_requests`, `password_rpc_service_ids`, `auth_login_abuse_buckets`, `padiem_android_auth_handoffs`, `lovetree_login_handoffs` | 인증·복구 코드 해시, 입력·접속망 요약값, 계정·리디렉션 정보 | 일부 `expired_purge` 대상. `auth_abuse`는 마지막 갱신 3일, `password_recovery`는 요청·만료된 미소진 토큰에 30일, 요청 재사용 방지 키는 자체 만료. 소진 복구 토큰의 주기 정리는 확인되지 않음. 로그인·복구 시도마다 증가. |
| 탈퇴 및 외부 처리 재시도 | `account_deletion_audit`, `account_deletion_cleanup_pending`, `external_token_revoke_pending`, `shared_session_revoke_pending` | 탈퇴 해시와 시각, 삭제할 계정 또는 객체 경로 및 시도 정보 | 감사 해시·시각은 기존 365일. 대기 행은 성공 뒤 제거하고 실패 시 재시도한다. 대기 행의 나이 기준 삭제는 확인되지 않음. 요청·외부 대상당 증가. |
| Claw 자동화·작업 | `claw_rules`, `claw_occurrences`, `claw_runs`, `claw_proposals`, `claw_run_history`, `claw_task_alert`, `claw_local_task_correlation` | 일정·자동화 정의, 결과·오류·실행 요약·산출물 명칭·실행 연결 | 자동화 소유자 탈퇴 배치. 실행 이력 중 확정 커넥터 대화에 연결된 실행만 커넥터 정리 대상. 작업·활성 알림·종료 이력의 전역 기간 정리 없음. 닫힌 알림의 문서와 구현 차이는 아래 참조. 규칙·발생·실행당 증가. |
| 승인·재실행 방지 | `orchestration_continuations`, `orchestration_decisions`, `claw_approval_handoff`, `claw_coding_conversation_grant`, `claw_execute_receipts`, `claw_artifact_delivery_receipts` | 사용자 입력·승인 증거, 요청·응답 본문, 중복 실행·외부 발송 방지 영수증 | `expired_purge`의 일회 승인·연속 실행 대상, `claw_first_turn_authority`의 버려진 승인 정리, `claw_execute_receipt_store`의 만료 영수증 정리. 승인 결정·외부 전송 영수증의 기간 정리는 확인되지 않음. 요청·승인·전송당 증가. |
| 기억·스킬 | `claw_approved_memory`, `claw_memory_suggestion_state`, `claw_account_skills`, `claw_account_skill_versions`, `claw_account_skill_proposals`, `claw_account_skill_preferences`, `claw_account_skill_usage` | 기억 본문, 사용자 설정, 스킬 버전·교정 문구·실행 참조 | 삭제·탈퇴 때 정리, `account_skill_store`가 조회·변경 시 해당 계정의 만료 제안 삭제. 사용 이력·버전의 기간 정리는 확인되지 않음. 제안·승인·사용·버전당 증가. |
| 캘린더·회의 | `padiem_calendar_work_log`, `padiem_calendar_appointment`, `claw_meetings`, `claw_meeting_artifacts`, `claw_meeting_actions` | 제목·내용·일정·담당자, 외부 산출물 식별값 | 사용자 삭제·탈퇴와 외부 작업 처리. 기간 정리는 확인되지 않음. 일정·회의·작업·산출물당 증가. |
| 견적·작업 초안 | `b66_company_profile`, `b66_guided_draft`, `b66_guided_transcript`, `b66_ai_conversation`, `b66_ai_turn_attempt`, `b66_quote_asset`, `b66_quote_history`, `b66_saved_quote_skill`, `b66_saved_skill_candidate`, `b66_template_source` | 사업·담당자 정보, 대본·초안·원본, 견적 스냅샷, 호출 시도 지문 | 초안·견적의 선택 삭제, 계정 파기, 연계 객체 처리. 전역 기간 정리는 확인되지 않음. 초안·시도·파일·저장된 견적당 증가. |
| 웹 표 계산·문서 변환 | `claw_web_xlsx_selections`, `claw_web_xlsx_p01_requests`, `claw_web_xlsx_p01_decision_receipts`, `claw_web_xlsx_quote_edit_receipts`, `claw_web_xlsx_quote_write_decisions`, `claw_web_xlsx_quote_write_pauses`, `document_convert_jobs`, `document_convert_items`, `document_convert_scan_pages` | 문서 참조·원본 이름·결재·처리 내용·오류·토큰 집계, 외부에 저장된 쪽 본문 참조 | `expired_purge`의 만료 선택·요청·중지(영수증 참조가 있는 부모는 제외). 문서 변환 항목 삭제·탈퇴 경로. 결정·영수증·완료 변환 자료의 전역 기간 정리는 확인되지 않음. 처리 작업·파일·쪽당 증가. |
| 북AI·의견·소식 | `bookai_records`, `product_feedback`, `product_feedback_reply`, `product_news`, `site_feedback`, `site_feedback_rate`, `b66_member_inquiries`, `b66_inquiry_alert_delivery`, `ops_round_score` | 독서 위치·메모, 의견·운영 답글·화면 정보, 점수와 메모, 알림 영수증 | 북AI 사용자 삭제는 표시, 탈퇴 배치는 소유 원본 행을 지움. Chat 계정 의견·문의는 탈퇴 대상. `site_feedback_store`는 다음 요청에서 전날보다 오래된 속도 제한 행 정리. 외부 의견 사본·점수·문의 영수증의 기간 정리는 확인되지 않음. 의견·기록·답글·알림 채널마다 증가. |
| 운영 알림 | `ops_alert_outbox`, `ops_alert_delivery`, `b66_signup_alert_outbox`, `b66_signup_alert_delivery`, `lovetree_ops_outbox` | 대상 참조·유형·선택 제목·요약·시도·채널별 영수증. 역방향 발송에는 답글 본문과 오류 분류도 저장 | `ops_alert_store`의 완료·채널 포기 및 `lovetree_ops_outbox`의 재시도·완료는 상태 갱신. 가입 알림은 탈퇴 시 정리. 완료 행의 주기 정리는 확인되지 않음. 이벤트마다 대기 행, 채널마다 영수증, 닫힌 날·사이트마다 요약 행. |
| 운영·보안 감사 | `ops_audit_log`, `padiem_mcp_audit`, `password_reset_audit`, `b66_membership_audit`, `b66_model_policy_audit`, `central_model_policy_audit`, `central_model_route_audit`, `platform_admin_role_audit` | 행위자·대상·이유·권한 변경·시각. MCP는 도구·기기·토큰 참조/요청 지문, 상태·시간·출력 바이트·영수증 지문을 기록 | MCP 장부는 `retention_purge` 90일, 더 짧은 커넥터 설정 적용 가능. 운영 감사는 계정 삭제 배치에서도 보존되며 기간 규칙이 없다. 그 밖의 감사 표도 자동 기간 정리 확인되지 않음. 작업·관리자 조회·권한 변경·인증 사건별 행과 색인. |
| 사용량·호출 원장 | `live_usage_buckets`, `byok_call_usage`, `byok_probe_windows` | 계정·호출 지표·토큰 수·오류 분류·자격증명 슬롯 참조. 호출 본문과 키 원문은 컬럼에 없음 | `usage_gate`는 갱신 8일 경과 행을 요청 중 정리. `byok_probe_limit`은 만료 창을 자체 정리. `byok_call_usage`는 탈퇴 처리 외 기간 규칙 없음. 버킷은 집계 행, 사용량 장부는 호출 시도당 행. |
| 자격증명·연동 | `chat_custom_provider_credentials`, `claw_github_connections`, `claw_github_oauth_states`, `padiem_mcp_tokens`, `padiem_mcp_approvals`, `padiem_mcp_oauth_clients`, `padiem_mcp_oauth_codes`, `claw_push_subscription`, `padiem_pc_delegations`, `claw_pc_device_selection` | 봉인된 외부 키, 토큰·클라이언트 비밀 검증값, 승인 인수, 일회 인증 상태·구독 엔드포인트/키, 기기 연결 설정 | 연결 해제·교체·회수·탈퇴. 일회 상태·코드·승인은 소진 처리 및 `expired_purge`. 표준 MCP 토큰은 기본 90일 유효, OAuth 갱신 토큰은 별도 만료. 만료·폐기된 토큰과 클라이언트의 전수 기간 정리는 확인되지 않음. 발급·연결·구독·승인당 증가. |
| 운영 정책 상태·변경 이력 | `b66_model_access_policy`, `b66_tier_model_grants`, `b66_disabled_models`, `central_model_policy_state`, `central_model_policy_rules`, `central_model_policy_nonces`, `central_model_policy_history`, `central_model_route_state`, `central_model_tier_routes`, `central_model_route_nonces`, `central_model_route_history` | 현재 정책·리비전·변경 전 설정·재요청 차단 키, 일부 관리자 참조 | 현재 정책은 덮어쓰거나 변경 시 교체. 이력과 재요청 차단 행의 기간 삭제 없음. 변경마다 증가. |
| PC 배정·실행 | `oracle_mesh_dispatch`, `dispatch_job_meta`, `oracle_mesh_result_attempts`, `oracle_mesh_page_result`, `pc_search_cursor` | 명령·파일 경로·검색어·실행 증거·결과 프레임·기기·크기. 포함된 사용자 입력에 비밀값 가능 | 큐 경로 사용 시 큐가 PC 배정의 주 저장소, Chat/D1 행은 대체 경로·이관 잔존 확인용. 배정은 상태를 종료시켜도 재실행 방지로 행 보존. 탈퇴 시 배정을 비식별화하고 연결된 시도 기록을 정리하는 트리거가 있음. 명령·시도·출력 페이지·검색당 증가. |
| PC 연결·상태·관리 | `mesh_device_presence`, `mesh_device_drives`, `mesh_device_helper_ready`, `pc_pairing_codes`, `pc_device_links`, `pc_install_tokens`, `pc_pairing_claim_attempts`, `pc_device_keys`, `pc_device_key_nonces`, `pc_device_key_failures`, `pc_helper_registration`, `pc_helper_rollout`, `pc_helper_rollout_outcomes`, `pc_helper_auto_attempts`, `pc_helper_maintenance_jobs`, `pc_helper_maintenance_rounds`, `pc_maintenance_probe_needed` | 페어링·기기·드라이브·권한·제품 관리 상태, 키/nonce 검증값, 실패·작업 증거 | 상태 스냅샷 갱신, 링크 회수·교체·탈퇴. 페어링 코드 유효 10분, Chat은 일일 만료 배치, 페어링 시도 버킷은 1일 정리. 유지보수 완료 이력과 설치 토큰은 만료·종료와 별개로 주기 파기 경로가 확인되지 않음. 기기·설치·시도·작업당 증가. |

### 큐 SQLite의 전체 표

`MESH_QUEUE_DB_PATH`의 `queue.sqlite3`. 기존 Chat/D1 표 이름을 함께 쓰므로 표별 크기는 두 DB에서 각각 잰다. [큐 스키마](../../apps/padiem-mesh-queue/schema.py) · [이관 상태](../../apps/padiem-mesh-queue/copy_state.py)

| 종류 | 표 | 내용과 민감도 | 현행 정리·유입 단위 |
| --- | --- | --- | --- |
| 배정·시도·중복 방지 | `oracle_mesh_dispatch`, `oracle_mesh_result_attempts`, `queue_background_dispatch`, `queue_command_admission`, `queue_helper_jobs` | 실행/기기/계정 참조, 명령과 경로, 영수증·응답 지문, 대기·완료 시각 | 폴링 시 기한·차례 종료·리스 만료·취소를 상태로 반영하며 배정 자체는 재실행 방지로 남긴다. 탈퇴 시 식별값과 본문을 지우고 재실행 방지 키 보존. 배정당 한 행과 보조 행, 별도의 취급 시도만큼 원장 증가. |
| 임시 PC 결과·검색 | `oracle_mesh_page_result`, `pc_search_cursor`, `queue_helper_report_inbox` | 결과 프레임, 검색어·경로·커서, helper 보고 진행·이유·출력 크기 | 페이지 요청 유효 60초, 저장된 응답은 배정에 연결되며 별도 기간 삭제 없음. 검색 커서는 서버 검색 세션 창 600초 기준의 기회 정리. 보고 대기함·짝 파일은 결과 확정 즉시 또는 하루 무활동 뒤 폴링·보고 수신 시 제거. 페이지·검색·실행 수에 비례. |
| 연결 및 기기 상태 | `mesh_device_presence`, `mesh_device_drives`, `mesh_device_helper_ready`, `pc_pairing_codes`, `pc_device_links`, `pc_install_tokens`, `pc_helper_rollout`, `pc_helper_rollout_outcomes`, `pc_helper_registration`, `pc_device_keys`, `pc_device_key_nonces`, `pc_device_key_failures` | 기기·소유자 연결, 드라이브 이름, 키 해시·설치 토큰·버전·보안 실패 | 스냅샷 덮어쓰기, 링크·계정 단위 회수/정리, 키 교체·만료 nonce·실패 창의 기회 정리. 페어링 코드·설치 토큰의 큐 전수 만료 삭제는 확인되지 않음. 기기·연결·발급·등록 이벤트에 비례. |
| 스키마·상태 이관 | `queue_schema_applied`, 이관 시 `queue_copy_snapshot` | 마이그레이션 이름·해시·시각, 표 단위 상태 이관 증거 | 스키마마다 한 행, 상태 이관 표는 이관 시 교체. 큐의 SQLite 내부 `sqlite_sequence`는 자동 증가 키 관리용. |

### DB 밖의 저장 위치와 별도 원장

| 종류 | 위치·근거 | 내용과 민감도 | 현행 정리·유입 단위 |
| --- | --- | --- | --- |
| Chat 원문 객체 | `objects/claw-model-context/v1` 또는 동일 키의 R2 객체. [로컬 객체 저장소](../../apps/padiem-chat/app/local_r2.py) · [커넥터 정리](../../apps/padiem-chat/app/connector_retention.py) | 긴 대화·PC 결과 원문. 사용자 내용과 비밀값 가능 | 커넥터 원문 기간 또는 커넥터 대화 전체 기간. 화면 삭제 30일 정리에서 해당 메시지가 저장 미리보기로 확인된 원문을 제거. 탈퇴는 사용자 대화별 객체 접두사를 처리. 메시지 중 원문 저장 건수 × 원문 바이트. |
| Chat 첨부·문서·프로젝트·변환 | `chat-attachments/`, `workspaces/`, `projects/`, `documents/` 등 객체 키, 파일 처리 서비스, TUS 작업 디렉터리와 변환 쪽 객체. [탈퇴 객체 목록](../../apps/padiem-chat/app/account_cleanup_pending.py) · [TUS](../../apps/padiem-chat/app/tus_core.py) · [문서 저장소](../../apps/padiem-chat/app/workspace_storage.py) | 사용자 파일 원문·임시 조각·변환 산출물·파일명. 개인 문서 및 비밀값 가능 | TUS 오래된 업로드는 기본 24시간으로 새 업로드가 들어올 때 정리. 사용자 삭제·탈퇴와 일부 생성 문서 만료 조회에서 객체 제거. 파일 종류마다 전체 객체의 자동 정리 적용 여부가 다름. 업로드 바이트 + 파생물 및 조각 바이트. |
| PC 출력·이어 올리기 (#9135) | 큐 `pc-outputs/outputs`·`uploads`·계정 해시 인덱스·탈퇴 표식, [출력 RPC](../../apps/padiem-mesh-queue/pc_output_store.py) · [공용 출력 저장소](../../packages/padiem-ai-core/padiem_ai_core/output_store.py) | 출력 바이트와 출처, 확정 위치·길이·해시, 계정·작업 범위 지문 | `PADIEM_OUTPUT_STORE_RETENTION_SECONDS` 기본 7일. 저장·읽기 등에서 출력과 메타데이터, 업로드 사용 시 오래된 조각과 완료 표식 정리. 탈퇴 시 계정 색인으로 찾아 제거하며 색인 없는 구형 파일은 만료에 의존. 색인·탈퇴 표식 자체의 전역 기간 정리는 확인되지 않음. 출력 바이트 + 완료 전 조각과 메타데이터. |
| 큰 PC 입력 (#9526) | 큐 `pc-outputs/shell-inputs`의 `PcShellInputStore`, [입력 참조](../../apps/padiem-mesh-queue/pc_shell_input_store.py) · [입력 조각](../../apps/padiem-mesh-queue/desktop_text_store.py) | 긴 명령 본문과 참조·콜백 주소. 사용자 입력에 비밀값 가능. 데스크톱 입력은 별도 프로세스 메모리 | 셸 본문은 정상 소비·취소·끝난 배정에서 제거, 배정 없는 파일은 1시간 무활동 뒤 폴링 때 정리. 데스크톱 입력은 1회 소비, 기본 300초(전달 경로가 정한 TTL)의 메모리 만료로 조회 불가, 다음 접근 때 제거. 참조 입력 수 × 바이트. |
| helper 보고·실행기 작업 사본 | 큐 helper 보고 파일, 실행기 공유 작업 폴더의 `RemoteBackgroundJobs`, 이용자 PC의 분리 셸 작업 폴더. [보고 정리](../../apps/padiem-mesh-queue/pc_helper_report_store.py) · [작업 영수증](CLAW_BACKGROUND_RETENTION_20261103.md) · [분리 셸 작업 폴더](../../apps/korean-ai-code-agent/src/kagent/local_agent_pc_job_folder_retention.py) | 표준 출력·오류·영수증·종료 증거, 파일·명령 정보 가능 | 큐 보고는 완료 기록 확인 또는 1일 조용한 뒤. 공유 작업 영수증·로그는 완료 후 출력 설정 기본 7일, 진행 중은 보존. 분리 셸 작업 폴더는 다음 실행 시 종료와 파일 나이 확인 후 커넥터 설정으로 정리, 설정 없으면 보존. 작업당 영수증·출력 바이트. |
| PC 도우미 접수 기록 (#9291) | 도우미를 실행한 사용자 프로필의 영수증·작업 로그. [접수 정리 코드](../../apps/claw-connect/claw_connect/helper_job_cleanup.py) | 수신·작업 상태·출력 로그. 개인정보/비밀값 가능한 로그 | 작업 완료 표식과 함께 7일 지난 영수증·짝 로그를 도우미의 정리 경로에서 제거. 진행 중·형식이 다른 파일은 보존. 접수마다 영수증과 로그. |
| 이용자 기기의 사본 | `.padiem-backup`, 사용자 내보내기, 로컬 브라우저 화면 캡처·브라우저 전용 기록 | 원본 파일·화면·사용자 기록. 비밀값 가능 | 이용자 직접 관리. 서버 자동 폐기 규칙을 적용할 수 없다. 백업을 만드는 쓰기 및 캡처·내보내기당 원본 크기만큼 증가. |
| 공용 인증·외부 권한 | 공용 인증 상태 저장소, Control Plane 인증/계정 SQL, 별도 OAuth 봉인 저장소. [공용 Auth](../../apps/padiem-auth/state.mjs) · [세션·탈퇴](../../packages/padiem-control-plane/identity_authority_durable.py) · [OAuth 저장소](../../packages/padiem-control-plane/google_oauth_durable_store.py) | 계정·세션·동의·토큰 검증값·암호화된 갱신 권한 | Chat 쿠키 기본 7일, 공용 접근 15분·갱신 30일, 로그인/OAuth 상태 약 10분의 유효 기간. 세션 폐기·코드 소진·연결 해제, 만료 프로필·일회 상태 일부의 요청 중 삭제, 탈퇴 해시 타이머가 있다. Auth의 `sessions`는 만료·회수로 사용을 막으며 전체 만료 행의 시간 기준 물리 파기는 확인되지 않았다. 인증·갱신·접속·동의당 증가. |
| 브로커·실행 엔진·공용 호출 원장 | 별도 브로커 SQL, 실행 엔진의 문서·첨부·결과·체크포인트·문맥 보관 표, 호출 서비스 SQLite. [PC 텍스트 결과](../../packages/padiem-control-plane/local_agent_broker_text_results.py) · [실행 엔진 스키마](../../apps/padiem-ai-engine/migrations) · [호출 원장 정리](../../apps/korean-ai-platform/app/pilot/call_ledger_retention.py) | 실행 입력 참조·응답 조각·검증 영수증·실행 상태와 내부 호출 지표. 본문과 권한이 담길 수 있음 | 브로커 텍스트 결과와 문서 조각은 만료·바인딩 정리 경로. 텍스트 결과 1일. 호출 서비스 원장은 호출·시도 90일 정리. 실행 엔진에는 개별 만료와 계정 정리 경로가 있어 상태·본문·별도 외부 객체에 같은 기간이 적용되는지 확인 필요. 호출·시도·단계·조각에 비례. |
| 로컬 스냅샷·대기 복제 | Chat `backup.py`, [큐 백업](../../apps/padiem-mesh-queue/deploy/backup.sh), [선택형 큐 대기 수신기](../../scripts/ops/queue_b_receiver.py) | Chat/큐 SQLite 스냅샷과 선택형 암호화 큐 사본. DB 개인정보·키 검증값을 함께 포함 | Chat 기본 일일 7세대, 큐 `MESH_QUEUE_BACKUP_KEEP` 기본 7세대. 선택형 수신 코드는 성공한 암호문을 세대별 저장하며 순환 구현이 확인되지 않는다. 세대별 DB 크기의 합, 별도 저널·파일 원문 포함 여부는 스냅샷 종류별로 다름. |
| 외부 백업 | 배포 소스 `offsite-backup/offsite_sources.py`, `offsite.py`, `offsite_upload.py`. [기존 보관 규칙 근거](RETENTION_ENFORCE_20261103.md) · [법률 초안 점검표](../legal/drafts/README.md) | Chat·큐·브로커·D1 세대 및 연계 서비스 덤프의 암호문과 검증 매니페스트, 별도의 추가 기록 원장 | 검증이 성공하면 서비스별 일일 7세대 정리, 일요일 UTC에는 주간 4세대 정리. `OFFSITE_RETENTION_DAILY`·`OFFSITE_RETENTION_WEEKLY`로 조정 가능. 원장 `ledger.jsonl`에 성공분을 덧붙이며 기간 정리는 확인되지 않음. 세대별 암호문·매니페스트 크기로 추정. 큐 PC 파일과 Chat 원문 디렉터리는 이 소스 목록에 없음. |
| 저널·파일·앞단 로그 | systemd journal, 서비스 파일 로그, 앞단·외부 제공자 로그. [요청 로그 필터](../../apps/padiem-chat/app/access_log.py) · [저널·로그 설정 근거](RETENTION_ENFORCE_20261103.md) | 요청 경로·상태·성능·운영 감사 메시지. 접속 쿼리는 제거하지만 일부 진단은 작업 참조를 포함할 수 있음 | journal 예시 `MaxRetentionSec=90d`, `SystemMaxUse=2G`, `SystemMaxFileSize=128M`. 호출 서비스 파일 로그는 일일 7세대. 제공자·앞단 로그의 실제 보관 및 예시 적용 여부는 확인하지 않았다. 요청·이벤트별 로그 수 × 평균 길이, 순환 설정으로 상한 추정 가능. |

하루 정리는 `run-expired-purge.sh`가 잠금 아래 호출한다. `expired_purge`가 12개 일회 표에 기본 7일 유예를 두고 처리한 뒤, 화면에서 지운 대화와 탈퇴 후속 작업을 처리한다. 이어 `retention_purge`가 탈퇴 증명·MCP 감사와 설정된 커넥터 정리를 맡고, 호출 서비스 장부는 설치된 경우 별도 정리한다. 색인 및 파일의 실제 물리 크기는 행의 크기와 구분한다. [일회 자료 정리](../../apps/padiem-chat/app/expired_purge.py) · [보존 기간 정리](../../apps/padiem-chat/app/retention_purge.py) · [화면에서 삭제된 대화](../../apps/padiem-chat/app/conversation_purge.py)

향후 같은 시각대의 독립 사본을 반복 비교할 때 DB는 `dbstat`의 표·색인 페이지 바이트, 날짜별 생성 건수·본문 바이트, `page_count`·`freelist_count`를 함께 본다. 파일은 종류별 크기·나이 분포, 로그는 일별 수와 저장 바이트, 백업은 세대 수·가장 오래된 생성일·세대별 크기를 본다. 저장 기간이 이미 짧은 자료는 사본의 순증감과 새 기록 유입 수가 달라질 수 있다.

## 처리방침과 어긋나거나 근거가 부족한 항목

| 항목 | 확인한 차이 |
| --- | --- |
| 삭제 시점과 첨부 범위 | 공통 초안은 요청 때 지체 없는 파기를, 공용·Chat 게시 소스는 대화와 첨부 원본에 30일을 설명한다. `conversation_purge`가 직접 처리하는 파일은 메시지의 저장 미리보기에 대응하는 `claw-model-context` 원문이다. 일반 첨부·프로젝트 파일은 별도 경로이며 대화 단위로 모든 첨부 원본을 찾는 근거가 없다. 기본 배치와 실패·재시도로 실제 물리 파기가 다음 날 이후가 될 수 있다. |
| 커넥터 대화·PC 원문·호출 기록 | Chat 부속 초안은 대화를 사용자 삭제까지 보존하고 PC 작업 기록은 내용 없는 카운터라고 밝힌다. 이슈와 소스에는 별도 커넥터 보관과 짧은 기간 정리가 있고, 배정·출력·긴 입력·보고 파일에 명령, 경로, 원문이 남는다. 공용·Chat 게시 소스에 커넥터의 자동 보관 기간·원문 종류가 구체적으로 적혀 있지 않다. |
| 일반 감사와 탈퇴 | 공용·Chat 게시 소스의 법정 기간 문구와 공통 초안의 90일 내부 기준을 일치시킬 필요가 있다. `ops_audit_log`는 계정 탈퇴 이후에도 행위자·대상을 보존하며 기간 정리 코드가 없다. 외부 후속 객체 삭제·연결 해제는 재시도될 수 있어 탈퇴의 즉시 완료 문구에는 접근 차단과 물리 파기의 구분이 필요하다. 공통 연결이 남은 계정은 서비스별 탈퇴 이후에도 유지되는 경로가 있다. |
| 쿠키·알림 구독 | Chat 게시 소스는 인증 쿠키 1종과 구독 정보의 식별 불가능한 요약 관리를 설명한다. 공용 로그인 경로는 상태·접근·갱신 등 별도 쿠키를 사용하며, 구독 표는 경로와 발송에 쓰이는 엔드포인트·암호화 키를 저장한다. 공개 문구에서 브라우저 경로별 유효 기간과 서버의 발송 원본 보관 범위를 확인해야 한다. |
| 임시 자료와 닫힌 알림 | 공통·부속 초안의 만료 직후 파기 약속에 일일 타이머 기본 유예 7일, 요청이 있어야 도는 정리, 만료 표시만 있는 표가 섞여 있다. [기존 기록](RETENTION_ENFORCE_20261103.md)은 닫힌 Claw 알림 90일 삭제를 적었지만 최신 `RETENTION_TARGETS`에는 탈퇴 증명·MCP 감사만 있다. |
| 백업·저널 | 최대 28일 문구의 근거인 외부 세대 정리는 성공한 업로드·주간 실행에 의존한다. 작업이 밀리면 세대 수가 맞아도 실제 나이가 28일을 넘을 수 있다. 대기 사본·이관 세대·외부 플랫폼 로그에 같은 규칙이 적용되는지, journal 예시가 실제 적용됐는지 저장소만으로는 확인할 수 없다. |

## 보관 기준 제안

| 자료 | 제안 기간과 조건 |
| --- | --- |
| 사람이 직접 대화하거나 보관한 프로젝트·파일·기록 | 사용자가 삭제할 때까지. 화면 삭제 즉시 접근을 차단하고 삭제 표시 후 **30일**에 Chat 대화·메시지·대화 전용 첨부/원문을 함께 파기하는 안. 다른 대화·프로젝트에서 쓰는 파일은 참조가 남은 동안 유지한다. 탈퇴 때는 유예 없이 접근 차단과 소유 자료 파기 절차를 적용한다. |
| 순수 커넥터 대화·원문·호출 장부 | 개발 **1일** 유지, 서비스 시작 시 **1일 또는 최대 30일**을 운영 설정에서 고른다. 대화·메시지·실행 중 가장 최근 활동부터 센다. 원문은 본문보다 오래 둘 이유가 없어 같은 기간이나 더 짧게 둔다. 사용자 작성 혼합 대화, 고정/프로젝트 연결, 진행 중인 실행·그 영수증, 해석 불가 시각은 보존한다. |
| PC 출력·업로드·페이지·큰 입력 | 독립 출력·업로드 기본 **7일**, 확정된 배정의 저장 페이지 **7일**을 검토한다. 긴 셸 입력은 **1회 소비 또는 종료 때 즉시**, 연결 없는 셸 임시 파일은 **1시간** 뒤. helper 접수·종료 영수증과 로그는 기존 **7일**, 보고 임시는 기존 **1일** 규칙 유지. 활성 작업은 계속 보호하고 오래된 배정은 재실행 차단 증거를 보존한다. |
| 일회 승인·로그인·일시 업로드·생성 문서 | 각 `expires_at`·소진부터, 미사용 대기 건은 다음 일일 정리에 포함하는 **추가 유예 0일** 안. 영수증이 참조하는 승인과 작업은 참조 검사 후 처리한다. 업로드 복구용 조각 기본 **24시간**, 생성 문서 **30일**, 접속 권한은 해당 만료·회수 시각 유지. 만료와 물리 파기 간 실제 지연을 확인한다. |
| 알림 대기함·호출 지표 | 완료된 운영·가입/문의 발송 영수증 및 성공한 역방향 알림은 완료 후 **30일**을 제안한다. 새 발송·재시도·채널 복구·멱등에 필요한 기록은 유지하고 중복 발송을 막는 최소 증거를 먼저 정한다. 닫힌 Claw 알림은 닫힌 뒤 **90일**. 사용자 작업·활성 알림은 사용자가 정리할 때까지. 사용자별 외부 키 호출 지표는 **90일** 후 이름 없는 집계로 충분한지 검토한다. |
| 운영·보안 감사와 탈퇴 증명 | 운영·권한·보안 감사는 **90일**. 관리자 권한 변경의 사후 확인, 장애·오발송 조사, 남용 확인에 필요한 기간이다. 탈퇴 기록은 재생성 방지에 필요한 해시·시각만 **1년**. 법정 보관이 필요한 기록은 실제 법적 근거와 기간을 확인해 접근을 분리한다. 일반 감사에 본문·명령·경로·키 값을 넣지 않도록 항목을 줄인다. |
| 재실행 방지·복구 대기·현재 설정 | 배정/전송 재처리 차단 증거는 대체할 최소 지문과 실제 재시도 창이 검증될 때까지 유지한다. 진행 중·실패한 후속 처리는 성공 또는 운영 해소까지 둔다. 현재 인증·기기·연동 설정은 유효한 연결 동안만 두며 연동 해제·권한 회수·탈퇴 시 관련 자격증명을 폐기한다. |
| 백업·로그 | 로컬 **일일 7세대**, 외부 **일일 7·주간 4세대**, 원본 삭제 후 어떤 서버 사본도 **28일**을 넘기지 않는 안. 세대 정리에 실패했을 때도 최대 나이를 확인할 수 있는 방식이 필요하다. 일반 저널·외부 운영 로그는 **90일 이내**, 파일 로그는 **7일** 유지. 법정 접속 기록은 해당 범주와 실제 적용이 확인되면 공통 초안의 별도 기준을 따른다. |

탈퇴는 서비스 세션·키·토큰을 폐기하고 소유 행과 외부 원본·미완료 업로드를 처리한다. 큐 배정의 경로·명령·계정값을 제거하고 재실행 차단 키를 유지하는 현재 경로를 확인했다. 외부 파기가 실패하면 성공으로 표시할 조건과 재시도 상태를 구분한다. 다른 공용 서비스의 연결이 남으면 공용 계정을 유지하고, 전체 탈퇴는 연결 서비스별 완료 뒤 공용 계정을 폐기한다. 백업 복원 시 복원 시점 뒤의 삭제·탈퇴·연결 해제 증거를 먼저 적용해 이미 파기한 자료가 다시 제공되지 않도록 한다. [Chat 탈퇴 흐름](../../apps/padiem-chat/app/account_deletion.py) · [큐 계정 정리](../../apps/padiem-mesh-queue/pc_account_data_cleanup.py)

## 미리 보기 사용법

Chat 앱 디렉터리의 설치된 Python 환경에서 운영체제 파일 접근 권한으로 실행한다. 스위치 `--enable`은 실행마다 선택하고, 생략하면 사본과 설정을 열기 전에 종료한다. 같은 시점에 만든 독립 Chat·큐 SQLite 사본을 지정한다. 사본에는 활성 작성자·WAL·SHM·롤백 저널이 없어야 한다. `mode=ro&immutable=1`로 두 DB를 연다. 이 단계 시험에는 픽스처만 사용한다.

아래 JSON을 시험용 `retention-preview.json`으로 저장한다. 숫자는 검토용 입력이며 각 키에 일수를, `pc_input_orphan_hours`에 시간 수를 넣는다.

```json
{
  "connector_conversations_days": 1,
  "connector_originals_days": 1,
  "connector_calls_days": 1,
  "deleted_conversations_days": 30,
  "audit_days": 90,
  "deletion_audit_days": 365,
  "outbox_days": 30,
  "closed_alerts_days": 90,
  "byok_usage_days": 90,
  "queue_page_results_days": 7,
  "expired_grace_days": 0,
  "pc_outputs_days": 7,
  "pc_input_orphan_hours": 1
}
```

```sh
python -m app.retention_preview
python -m app.retention_preview --enable --chat-db chat-fixture.sqlite3 --queue-db queue-fixture.sqlite3 --policy retention-preview.json --objects-dir objects-fixture --pc-dir pc-output-fixture
```

- 결과는 종류별 `count`, `approximate_bytes`, `oldest_date`만 출력한다. DB 바이트는 후보의 컬럼 값 바이트 합계다. 파일은 길이 메타데이터를 쓰며 문서 객체 추정치는 DB에 적힌 길이를 쓴다. 색인·페이지 여유·압축 뒤 회수 용량은 포함하지 않는다. 날짜는 각 기준이 나이를 재는 UTC 날짜이며 후보가 없으면 `null`이다.
- 대화 계열은 활동·삭제 표시를, 완료 알림은 완료 시각을, 임시 자료는 만료 시각을 사용한다. PC 파일은 파일 수정 시각을 사용하며 짝 메타데이터는 본체와 같은 나이로 센다. 커넥터 원문은 원문의 기간과 대화 전체 기간 중 먼저 닿는 시점을 사용해 한 번만 센다. 어느 DB에서든 해당 작업이 미종료면 커넥터 후보에서 제외한다.
- `--objects-dir`·`--pc-dir`를 생략한 경우 해당 파일 결과 항목이 빠진다. 지금 도구가 세는 것은 사본에서 식별할 수 있는 DB 후보, 원문 객체, PC 출력·이어 올리기·셸 입력 파일이다. 외부 백업·로그·기기 사본·별도 서비스 원장의 수량은 해당 저장소 운영 주체의 별도 집계가 필요하다.
- 대기함은 완료된 행부터 검토할 수 있도록 집계한다. 실제 다음 단계에서는 재전송·일일 요약·법정 보존 요건을 확인한 뒤 운영에 적용할 범위를 다시 정한다. 이 예상치에는 원래 정리기의 일일 배치·시간 한도나 동시에 들어오는 새 자료가 반영되지 않는다.

## 대표 결정

| 결정 | 선택지 | 추천 |
| --- | --- | --- |
| 커넥터 기간 | 개발 1일 유지 / 서비스까지 1일 유지 / 서비스 전환 때 최대 30일과 등급별 값 검토 | 개발 1일을 유지하고 출시 전 설정값을 재결정한다. 원문은 대화보다 긴 설정을 두지 않는다. |
| 사용자 대화 삭제 | 고지대로 30일 후 파기와 공통 문서 예외 명시 / 즉시 파기 방식으로 전환 후 게시 소스 통일 | 현 고지의 30일 방식을 기준안으로 두고 첨부 참조와 탈퇴 예외를 명시한다. 공통 문구 조정과 실제 첨부 파기 구현을 함께 확인한다. |
| 감사와 정리 기한 | 운영·권한 감사에 내부 90일 상한 / 실제 법정 요건이 있는 기록만 별도 장기 보존 / 목적·필드 최소화 후 즉시 축소 | 내부 감사는 90일, 탈퇴 증명은 공통 초안의 1년을 따른다. 만료 유예 0일, 완료 알림 30일은 일일 작업과 재전송 방지 증거 검증 뒤 적용한다. 법정 보존은 확인된 범위에 제한한다. |
| 큐·백업 | 큐 멱등 행 현행 보존과 내용 제거 / 최소 차단 증거로 이행 후 기간 적용. 백업은 세대 수 / 세대 수와 최대 나이 병행 | 미종료·재실행 차단 조건을 먼저 검증하고 큐 원문부터 줄인다. 백업은 세대 수와 최대 28일을 함께 확인하고 복원 뒤 삭제 재적용을 시험한다. |
| 다음 단계 승인 단위 | 기준·게시 문구 확정 → 픽스처 외 집계 허가 → 삭제 구현·검증·실행을 개별 확인 / 기존 작업과 한 번에 변경 | 기준과 공개 문구를 먼저 결정한다. 그 뒤 별도 허가된 집계로 예상 건수와 크기를 확인하고, 실행 일정과 잠금·실패 재시도·복원 검증을 결정한다. |
