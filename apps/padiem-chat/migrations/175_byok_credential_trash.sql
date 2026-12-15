-- #9911 (keys): owner-deleted custom keys stay recoverable for 30 days,
-- the same shape as project files (migrations 171/172).
--
-- NULL means "live". A non-NULL deleted_at is the UTC timestamp at which
-- the owner moved the credential row to trash; a non-NULL purging_at is
-- the claim permanent deletion took before removing the row. Trashed rows
-- are excluded from every read path and hidden from lists until restored
-- or permanently deleted. Account deletion still erases every row at once.
--
-- Every statement is a plain ADD COLUMN, and the audit table is NOT rebuilt.
-- A rebuild needs `DROP TABLE` + `ALTER TABLE ... RENAME`, and RENAME makes
-- SQLite reparse every trigger in the schema. Migration 144's
-- oracle_mesh_preserve_replaced_attempt is only valid once 063 has added
-- oracle_mesh_dispatch.tool_call_ref, so the rebuild failed with
-- "error in trigger oracle_mesh_preserve_replaced_attempt: no such column:
-- OLD.tool_call_ref" in every database replayed without 063. It also left
-- foreign key enforcement off for the rest of the connection; 060 restored
-- that pragma, so a rebuild has to carry the whole 060 shape with it.
--
-- `trash_action` records the two trash steps inside the existing `action`
-- vocabulary instead of widening its CHECK: restore is written as
-- action='register' + trash_action='restore', purge as action='delete' +
-- trash_action='purge'. Nothing that already reads `action` changes, and no
-- row or index is copied to get the new column.

ALTER TABLE chat_custom_provider_credentials
    ADD COLUMN deleted_at TEXT;

ALTER TABLE chat_custom_provider_credentials
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_byok_credentials_deleted_at
    ON chat_custom_provider_credentials(deleted_at)
    WHERE deleted_at IS NOT NULL;

ALTER TABLE chat_custom_credential_events
    ADD COLUMN trash_action TEXT
        CHECK (trash_action IS NULL OR trash_action IN ('restore', 'purge'));
