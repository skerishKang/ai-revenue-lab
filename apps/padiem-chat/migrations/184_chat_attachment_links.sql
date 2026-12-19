-- #10018: a Chat attachment follows the conversations that used it.
--
-- chat_attachments holds one row per stored upload (the tus lane writes
-- chat-attachments/<user>/<file_id>/{body,meta.json}). chat_attachment_links
-- ties an attachment to every conversation whose saved turn carried it; one
-- attachment may be linked to several conversations.
--
-- Moving a conversation to trash keeps its links (restore must find the file
-- again). Permanent delete, the 30-day purge and the project purge drop the
-- conversation's links; an attachment left with no link loses its body,
-- meta.json and row. Account deletion still clears the whole user prefix and
-- deletes these rows by user_id. Uploads made before this migration have no
-- row and are not touched here.
-- Additive only: no table rebuild and no row copy.

CREATE TABLE IF NOT EXISTS chat_attachments (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    storage_key TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_attachments_user
    ON chat_attachments(user_id);

CREATE TABLE IF NOT EXISTS chat_attachment_links (
    attachment_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (attachment_id, conversation_id)
);

CREATE INDEX IF NOT EXISTS idx_chat_attachment_links_conversation
    ON chat_attachment_links(conversation_id);

CREATE INDEX IF NOT EXISTS idx_chat_attachment_links_user
    ON chat_attachment_links(user_id);
