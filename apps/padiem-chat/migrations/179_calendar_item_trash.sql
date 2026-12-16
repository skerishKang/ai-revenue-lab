-- #9911: deleting a native calendar item moves it to the 30-day trash
-- instead of erasing it, following the project, approved-memory and key
-- retention built in migrations 173-175.
--
-- NULL deleted_at means "live". A non-NULL value is the UTC timestamp at
-- which the owner moved the appointment or work log to trash. purging_at is
-- the permanent-deletion claim (NULL unless a purge owns the row).

ALTER TABLE padiem_calendar_appointment
    ADD COLUMN deleted_at TEXT;

ALTER TABLE padiem_calendar_appointment
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_padiem_calendar_appointment_deleted_at
    ON padiem_calendar_appointment(deleted_at)
    WHERE deleted_at IS NOT NULL;

ALTER TABLE padiem_calendar_work_log
    ADD COLUMN deleted_at TEXT;

ALTER TABLE padiem_calendar_work_log
    ADD COLUMN purging_at TEXT;

CREATE INDEX IF NOT EXISTS idx_padiem_calendar_work_log_deleted_at
    ON padiem_calendar_work_log(deleted_at)
    WHERE deleted_at IS NOT NULL;
