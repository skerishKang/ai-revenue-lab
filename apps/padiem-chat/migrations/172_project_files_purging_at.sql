-- #9946 follow-up: permanent deletion claims the trash row before its
-- original is removed, so a restore racing the delete is refused instead
-- of reviving a row whose original is already gone.
--
-- NULL means "not being purged". A non-NULL value is the UTC timestamp at
-- which permanent deletion claimed the row. The claim clears when the
-- original delete fails; a claim left behind by an interrupted run is
-- reclaimed by the next expired purge round after the retry window.

ALTER TABLE project_files
    ADD COLUMN purging_at TEXT;
