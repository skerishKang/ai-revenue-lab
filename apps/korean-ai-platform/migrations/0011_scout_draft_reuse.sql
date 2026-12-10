-- #9586 step 2: scout draft reuse cache in the B14 ledger.
--
-- Applied by the D1 provision gate or the local startup migration.
-- Request handlers never create or mutate this schema. cache_key is the
-- SHA-256 hex of the normalized reuse material (app id, video id, title
-- and channel, tag candidates, catalog version, emotion choices, locale
-- and the prompt version constant). Only an ok draft's JSON and its
-- creation time are stored here: no user information and no request
-- values have columns in this table.

CREATE TABLE IF NOT EXISTS lovetree_scout_reuse (
    cache_key TEXT PRIMARY KEY CHECK (length(cache_key) = 64),
    draft_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS lovetree_scout_reuse_created_at
    ON lovetree_scout_reuse (created_at);
