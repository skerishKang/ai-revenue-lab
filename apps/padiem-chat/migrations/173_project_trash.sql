-- #9911: deleting a project moves it to the 30-day trash instead of
-- erasing it, following the project-file and conversation retention.
--
-- NULL deleted_at means "live". A non-NULL value is the UTC timestamp at
-- which the owner moved the project to trash; its files and conversations
-- stay put and are hidden together with the project. purging_at is the
-- permanent-deletion claim (NULL unless a purge owns the row), the same
-- marker project files use since migration 172.

ALTER TABLE projects
    ADD COLUMN deleted_at TEXT;

ALTER TABLE projects
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_projects_deleted_at
    ON projects(deleted_at)
    WHERE deleted_at IS NOT NULL;
