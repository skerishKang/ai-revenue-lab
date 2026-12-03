-- #9377: AI 고객 전용 로그인 키. 일반 API 키가 아니다 — 로그인에만 쓴다.
-- 서버에는 SHA-256 해시만 둔다(원본은 발급 응답에서 한 번만 나간다). 만료·자동 재발급은 없고,
-- 끊기(revoked_at)만 있다. 끊긴 키로 연 세션은 요청마다 이 표를 보고 거절된다.
CREATE TABLE IF NOT EXISTS persona_keys (
    id TEXT PRIMARY KEY CHECK(length(id) = 37),
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key_hash TEXT NOT NULL UNIQUE CHECK(length(key_hash) = 64),
    created_by TEXT NOT NULL CHECK(length(created_by) BETWEEN 1 AND 256),
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_persona_keys_user ON persona_keys (user_id, created_at DESC);
