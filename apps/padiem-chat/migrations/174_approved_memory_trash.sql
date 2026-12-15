-- #9911: deleting an approved memory moves it to the 30-day trash instead
-- of erasing it, following the project-file and project retention.
--
-- NULL deleted_at means "live". A non-NULL value is the UTC timestamp at
-- which the owner moved the memory to trash. purging_at is the
-- permanent-deletion claim (NULL unless a purge owns the row), the same
-- marker project files and projects use.

ALTER TABLE claw_approved_memory
    ADD COLUMN deleted_at TEXT;

ALTER TABLE claw_approved_memory
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_claw_approved_memory_deleted_at
    ON claw_approved_memory(deleted_at)
    WHERE deleted_at IS NOT NULL;
