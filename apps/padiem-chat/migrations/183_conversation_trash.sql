-- #9911: conversation trash now supports user restore and permanent delete.
-- purging_at claims a trashed conversation while its full-context R2 originals
-- are being removed, so a restore cannot revive a row whose originals are going.
ALTER TABLE conversations ADD COLUMN purging_at TEXT;
