-- #9911 (keys): owner-deleted custom keys stay recoverable for 30 days,
-- the same shape as project files (migrations 171/172).
--
-- NULL means "live". A non-NULL deleted_at is the UTC timestamp at which
-- the owner moved the credential row to trash; a non-NULL purging_at is
-- the claim permanent deletion took before removing the row. Trashed rows
-- are excluded from every read path and hidden from lists until restored
-- or permanently deleted. Account deletion still erases every row at once.
-- The credential events table is rebuilt only to widen its action CHECK
-- with restore/purge; its rows and index carry over unchanged.

PRAGMA foreign_keys=OFF;
PRAGMA defer_foreign_keys=ON;

ALTER TABLE chat_custom_provider_credentials
    ADD COLUMN deleted_at TEXT;

ALTER TABLE chat_custom_provider_credentials
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_byok_credentials_deleted_at
    ON chat_custom_provider_credentials(deleted_at)
    WHERE deleted_at IS NOT NULL;

CREATE TABLE chat_custom_credential_events_next (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 user_id TEXT NOT NULL,
 provider_id TEXT NOT NULL,
 action TEXT NOT NULL CHECK (action IN ('register', 'delete', 'verify', 'restore', 'purge')),
 result TEXT NOT NULL CHECK (result IN ('success', 'failure')),
 created_at TEXT NOT NULL,
 scope TEXT,
 tier TEXT
);

INSERT INTO chat_custom_credential_events_next
  (id,user_id,provider_id,action,result,created_at,scope,tier)
SELECT id,user_id,provider_id,action,result,created_at,scope,tier
FROM chat_custom_credential_events;

DROP TABLE chat_custom_credential_events;
ALTER TABLE chat_custom_credential_events_next RENAME TO chat_custom_credential_events;

CREATE INDEX IF NOT EXISTS chat_custom_credential_events_owner_time
 ON chat_custom_credential_events (user_id, created_at);
