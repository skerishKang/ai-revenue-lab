-- #9099: a conversation message carries no PADIEM character ceiling. The
-- `length(content) BETWEEN 1 AND 8000` bound in 001 was a product-side cap
-- copied from the member message value, not a platform limit, and it sat below
-- the store so no admin path could ever write beyond it. The remaining ceiling
-- is Cloudflare D1's own physical row/string limit (2,000,000 bytes), which is
-- a receiving-side limit and stays.
--
-- The member value is unchanged: it is now enforced by the code path only
-- (`MEMBER_LIMITS.ui_chat_message_chars`, 8000) and no longer by the schema, so
-- a verified admin row (None) is not truncated. SQLite cannot alter a CHECK in
-- place, so this forward migration rebuilds the table. The non-empty lower
-- bound, both columns' roles, the foreign key, the unique turn key and the
-- sequence index are carried over unchanged. 001 is not rewritten.
-- Source migration only: applying it is a separate release action.
--
-- `legacy_alter_table` scopes the RENAME to the table name only. Without it,
-- SQLite reparses the whole schema, which fails on any later migration's
-- object that a partial schema cannot satisfy yet; this file sorts after every
-- earlier rebuild and must not depend on their state.
PRAGMA foreign_keys=OFF;
PRAGMA defer_foreign_keys=ON;
PRAGMA legacy_alter_table=ON;

CREATE TABLE messages_next (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sequence_number INTEGER NOT NULL CHECK (sequence_number >= 0),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL CHECK (length(content) >= 1),
    created_at TEXT NOT NULL,
    UNIQUE (conversation_id, sequence_number)
);

INSERT INTO messages_next
  (id,conversation_id,sequence_number,role,content,created_at)
SELECT id,conversation_id,sequence_number,role,content,created_at
FROM messages;

DROP TABLE messages;
ALTER TABLE messages_next RENAME TO messages;

CREATE INDEX IF NOT EXISTS idx_messages_conversation_sequence
ON messages(conversation_id, sequence_number ASC);

PRAGMA legacy_alter_table=OFF;
PRAGMA foreign_keys=ON;
