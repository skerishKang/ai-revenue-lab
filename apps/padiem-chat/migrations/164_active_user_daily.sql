-- #9679 3단계: 일간 접속자(DAU) 기록 재료. 사용자 원문 식별 정보는 없다.
-- 그날만 쓰는 비밀값(active_user_day_secrets)과 그날 해시 집합(active_user_hashes)은
-- 날짜가 바뀌면 지난 날 행이 지워진다. 남는 것은 feature_usage_daily의 날짜·개수뿐이다.
-- Application order: independent tables; no existing row is read.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS active_user_day_secrets (
 day TEXT NOT NULL PRIMARY KEY,
 secret TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS active_user_hashes (
 day TEXT NOT NULL,
 user_hash TEXT NOT NULL,
 PRIMARY KEY (day, user_hash)
);
