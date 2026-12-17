-- #10018 (다): orphan attachment cleanup claims a row before its stored
-- objects go. While purging_at is set, a new conversation link is refused, so
-- a message cannot attach a file whose body is being deleted. A failed object
-- delete clears the claim and the next daily run retries.
ALTER TABLE chat_attachments ADD COLUMN purging_at TEXT;
