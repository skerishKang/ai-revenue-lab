# 채팅 답변 스트리밍 — 2026-12-26 갱신

2026-11-03의 시작 주소용 NDJSON 전환 절차는 폐기했다. 서버 스위치나 별도 허용 목록은 사용하지 않는다.

- 화면의 `static/chat-transport.js`는 `POST /api/chat/stream`으로 바로 요청한다. 서버 진입점은 `app/chat_routes.py`의 `api_chat_stream`이며 응답은 SSE다.
- 이전 화면의 `POST /api/orchestration`은 로그인 확인 뒤 `409 orchestration_not_applicable`을 반환한다. 여기서 답변을 생성하지 않는다.
- 상태 조회는 `GET /api/orchestration/status`, 승인과 취소는 각각 `POST /api/orchestration/resume`, `POST /api/orchestration/cancel`을 사용한다.
- 일부 답변이 도착한 뒤 끊기면 이미 받은 내용을 보존하고 완료로 표시하지 않는다. 같은 질문을 자동으로 다시 보내지 않는다.
- 작업 범위를 선언한 요청은 기본 달력으로 처리하지 않는다. `calendar_turn`에 원래 범위를 전달하고 판정이 허용한 경우에만 기본 달력을 호출한다.
