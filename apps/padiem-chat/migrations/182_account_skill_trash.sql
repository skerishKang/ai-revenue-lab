-- #9911: deleting an account skill moves it to the 30-day trash instead of
-- erasing it. NULL deleted_at means "live". A non-NULL deleted_at is the UTC
-- timestamp at which the owner moved the skill to trash; purging_at is the
-- permanent-deletion claim, the same marker the project, memory, key and
-- meeting trash use.
--
-- Versions and usage rows stay with the trashed skill so restore brings the
-- exact approved versions back. Pending review proposals for the skill are
-- discarded when it is trashed. Permanent deletion removes usage -> proposals
-- -> versions -> skill explicitly, because production D1 does not enforce
-- ON DELETE CASCADE. Additive only: no table rebuild and no row copy.

ALTER TABLE claw_account_skills
    ADD COLUMN deleted_at TEXT;

ALTER TABLE claw_account_skills
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_claw_account_skills_deleted_at
    ON claw_account_skills(deleted_at)
    WHERE deleted_at IS NOT NULL;
