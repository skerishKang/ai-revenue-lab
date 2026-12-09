-- #9679 2단계: 기능 사용 일간 카운터. 사용자 식별 칸은 없다 — 날짜·기능 이름·개수만 쌓인다.
-- Application order: independent table; no existing row is read.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS feature_usage_daily (
 day TEXT NOT NULL,
 feature TEXT NOT NULL,
 count INTEGER NOT NULL,
 PRIMARY KEY (day, feature)
);
