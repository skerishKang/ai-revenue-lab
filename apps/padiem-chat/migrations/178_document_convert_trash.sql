-- One owner-visible tombstone per item or bundle; the bundle hides its
-- children without overwriting their independently deleted timestamps.
ALTER TABLE document_convert_jobs ADD COLUMN deleted_at TEXT;
ALTER TABLE document_convert_jobs ADD COLUMN purging_at TEXT;
ALTER TABLE document_convert_items ADD COLUMN deleted_at TEXT;
ALTER TABLE document_convert_items ADD COLUMN purging_at TEXT;

CREATE INDEX idx_document_convert_jobs_trash ON document_convert_jobs(deleted_at)
    WHERE deleted_at IS NOT NULL;
CREATE INDEX idx_document_convert_items_trash ON document_convert_items(deleted_at)
    WHERE deleted_at IS NOT NULL;

-- The history cursor and outcome summary count active children only.
CREATE TRIGGER document_convert_item_trash_count
AFTER UPDATE OF deleted_at ON document_convert_items
WHEN (OLD.deleted_at IS NULL) != (NEW.deleted_at IS NULL)
BEGIN
    UPDATE document_convert_jobs
    SET item_count = (SELECT COUNT(*) FROM document_convert_items
                      WHERE user_id=NEW.user_id AND job_id=NEW.job_id AND deleted_at IS NULL
                        AND error_code IS NOT 'upload_pending')
    WHERE id=NEW.job_id AND user_id=NEW.user_id;
END;
