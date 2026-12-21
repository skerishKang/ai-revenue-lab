-- #6821: per-subject daily BookAI AI-question counters. Kept apart from the
-- chat/conversion live_usage_buckets rows; source migration only (applying it
-- to any environment is a separate release action).
CREATE TABLE IF NOT EXISTS bookai_ask_daily (
    subject_type TEXT NOT NULL CHECK (subject_type IN ('anonymous', 'user')),
    subject_key TEXT NOT NULL,
    day TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0 CHECK (request_count >= 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (subject_type, subject_key, day)
);

CREATE INDEX IF NOT EXISTS idx_bookai_ask_daily_updated_at
    ON bookai_ask_daily(updated_at);
