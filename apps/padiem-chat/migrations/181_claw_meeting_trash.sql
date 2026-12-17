-- #9911: deleting a meeting record or one meeting action moves it to the
-- 30-day trash instead of erasing it. NULL deleted_at means "live". A
-- non-NULL deleted_at is the UTC timestamp at which the owner moved the row
-- to trash; purging_at is the permanent-deletion claim, the same marker the
-- project, memory and credential trash use.
--
-- The parent meeting hides its artifacts and actions while it is in trash:
-- those child rows are kept until the parent is purged, then removed
-- explicitly in actions -> artifacts -> meetings order. An action can also
-- be trashed on its own, so claw_meeting_actions carries its own markers.
-- Existing status='discarded' (abandoned active session) stays separate.
-- Additive only: no table rebuild and no row copy.

ALTER TABLE claw_meetings
    ADD COLUMN deleted_at TEXT;

ALTER TABLE claw_meetings
    ADD COLUMN purging_at TEXT;

ALTER TABLE claw_meeting_actions
    ADD COLUMN deleted_at TEXT;

ALTER TABLE claw_meeting_actions
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_claw_meetings_deleted_at
    ON claw_meetings(deleted_at)
    WHERE deleted_at IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_claw_meeting_actions_deleted_at
    ON claw_meeting_actions(deleted_at)
    WHERE deleted_at IS NOT NULL;
