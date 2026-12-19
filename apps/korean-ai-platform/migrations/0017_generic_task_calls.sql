-- #9938: generic one-shot task operational metadata and shared daily usage only.
-- Applied by the D1 provision gate or local startup migration. Request handlers
-- never create or mutate this schema. Request and answer content deliberately
-- have no columns here.

CREATE TABLE IF NOT EXISTS generic_task_calls (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'format_failure', 'unavailable', 'limited')),
    rank INTEGER CHECK (rank IS NULL OR rank >= 1),
    elapsed_ms INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    tier TEXT NOT NULL,
    request_chars INTEGER NOT NULL CHECK (request_chars >= 0),
    response_chars INTEGER NOT NULL CHECK (response_chars >= 0),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS generic_task_usage (
    app_id TEXT NOT NULL,
    user_hash TEXT NOT NULL,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL CHECK (calls >= 1),
    PRIMARY KEY (app_id, user_hash, day)
);
