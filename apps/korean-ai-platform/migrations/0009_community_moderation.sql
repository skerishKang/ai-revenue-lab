-- #2351 phase 4: community moderation verdict metadata and daily usage only.
-- Applied by the D1 provision gate or local startup migration. Request handlers
-- never create or mutate this schema. Post content, target ids and user
-- information deliberately have no columns here.

CREATE TABLE IF NOT EXISTS moderation_calls (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL CHECK (app_id = 'lovetree'),
    target_type TEXT NOT NULL CHECK (target_type IN ('share', 'moment', 'comment')),
    verdict TEXT CHECK (verdict IS NULL OR verdict IN ('hide', 'review', 'allow')),
    category TEXT CHECK (category IS NULL OR category IN ('sexual', 'violence', 'hate', 'spam', 'none')),
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    status TEXT NOT NULL CHECK (status IN ('ok', 'unavailable', 'limited')),
    rank INTEGER CHECK (rank IS NULL OR rank >= 1),
    elapsed_ms INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    input_chars INTEGER NOT NULL CHECK (input_chars >= 0),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS moderation_usage (
    app_id TEXT NOT NULL,
    day TEXT NOT NULL,
    calls INTEGER NOT NULL CHECK (calls >= 1),
    PRIMARY KEY (app_id, day)
);
