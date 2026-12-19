-- #9679 3단계: AI 호출·토큰 일간 집계. 날짜·등급·작업 종류·호출 수·토큰 합계만 쌓인다.
-- 호출 장부에 이미 있는 값을 하루 단위로 모은 표이며, 사용자 식별 칸은 없다.
-- Application order: independent table; no existing row is read.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS ai_usage_daily (
 day TEXT NOT NULL,
 tier TEXT NOT NULL,
 work_type TEXT NOT NULL,
 calls INTEGER NOT NULL,
 input_tokens INTEGER NOT NULL,
 output_tokens INTEGER NOT NULL,
 PRIMARY KEY (day, tier, work_type)
);
