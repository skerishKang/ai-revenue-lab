-- #9911 phase 2: owner-deleted project files stay recoverable for 30 days.
--
-- NULL means "live". A non-NULL value is the UTC timestamp at which the owner
-- moved the row to trash. The row and any stored original remain available to
-- restore or permanently delete during that window; the daily expired purge
-- removes both afterwards. Account deletion still erases every row at once.

ALTER TABLE project_files
    ADD COLUMN deleted_at TEXT;

CREATE INDEX IF NOT EXISTS idx_project_files_deleted_at
    ON project_files(deleted_at)
    WHERE deleted_at IS NOT NULL;
