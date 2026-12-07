-- #9346 BYOK 1단계: BYOK 키 등록·삭제·검증의 성공/실패만 남기는 감사 표.
-- 키 원문·봉투·주소·업스트림 본문·자유 문자열 칸은 의도적으로 없다.
-- Application order: after 053. Independent table; no existing row is read.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS chat_custom_credential_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 user_id TEXT NOT NULL,
 provider_id TEXT NOT NULL,
 action TEXT NOT NULL CHECK (action IN ('register', 'delete', 'verify')),
 result TEXT NOT NULL CHECK (result IN ('success', 'failure')),
 created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS chat_custom_credential_events_owner_time
 ON chat_custom_credential_events (user_id, created_at);
