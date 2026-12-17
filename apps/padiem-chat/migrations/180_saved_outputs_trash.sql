-- #9911: deleting a saved output moves it to the 30-day trash instead of
-- erasing it, following the project, approved-memory, key and calendar
-- retention built in migrations 173-175 and 179.
--
-- NULL deleted_at means "live". A non-NULL value is the UTC timestamp at
-- which the owner moved the saved output to trash. purging_at is the
-- permanent-deletion claim (NULL unless a purge owns the row).

ALTER TABLE saved_outputs
    ADD COLUMN deleted_at TEXT;

ALTER TABLE saved_outputs
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_saved_outputs_deleted_at
    ON saved_outputs(deleted_at)
    WHERE deleted_at IS NOT NULL;
