-- #9622: capture assistant operational metadata and shared daily usage only.
-- Applied by the D1 provision gate or local startup migration. Request handlers
-- never create or mutate this schema. Conversation, prompt and proposal bodies
-- deliberately have no columns here.

CREATE TABLE IF NOT EXISTS lovetree_assistant_calls (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL CHECK (app_id = 'lovetree'),
    task TEXT NOT NULL CHECK (task = 'lovetree_assistant'),
    elapsed_ms INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    rank INTEGER CHECK (rank IS NULL OR rank >= 1),
    status TEXT NOT NULL CHECK (status IN ('ok', 'partial', 'unavailable', 'limited')),
    char_count INTEGER NOT NULL CHECK (char_count >= 0),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS lovetree_assistant_usage (
    user_hash TEXT NOT NULL,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL CHECK (calls >= 1),
    PRIMARY KEY (user_hash, day)
);
