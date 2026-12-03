-- #106: which search a PC search cursor belongs to, so a later page or a stop needs only the cursor.
--
-- A search call is recorded under its owner and its tool call ref when it is dispatched. The PC
-- answer that names next_cursor attaches that cursor to the same row. A later page or a stop that
-- names only the cursor is filled from this row, and only for the owner that recorded it.
--
-- Additive: a database without this table keeps every existing dispatch unchanged, and a
-- cursor-only call is refused as an unknown search.
CREATE TABLE IF NOT EXISTS pc_search_cursor (
  user_id TEXT NOT NULL,
  tool_call_ref TEXT NOT NULL,
  search_query TEXT NOT NULL,
  search_path TEXT NOT NULL,
  search_mode TEXT NOT NULL,
  cursor TEXT,
  stored_at TEXT NOT NULL,
  PRIMARY KEY (user_id, tool_call_ref)
);
CREATE INDEX IF NOT EXISTS pc_search_cursor_by_cursor ON pc_search_cursor (user_id, cursor);
