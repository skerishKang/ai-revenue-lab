-- #9932: schedule-card check marks persist on the calendar item itself.
--
-- NULL means not completed. A non-NULL value is the UTC timestamp at which
-- the owner marked the appointment or work log completed from its card.
-- Toggling the card check sets or clears this column; the calendar views
-- and card reloads read it back.

ALTER TABLE padiem_calendar_appointment
    ADD COLUMN completed_at TEXT;

ALTER TABLE padiem_calendar_work_log
    ADD COLUMN completed_at TEXT;
