-- Lovetree find lane and #2521 tree_review lane: widen the lovetree_assistant
-- lane label to both lanes. 0015 rebuilt the table with a closed CHECK over
-- five lanes; the find lane (#9871) and tree_review (#9888) were added in code
-- without widening it, so their ledger rows failed the CHECK and were lost.
-- SQLite cannot alter a CHECK in place, so the table is rebuilt with the same
-- columns in the same order and every row copied across; the applied-name
-- recorders run this file exactly once. Only the lane label is stored: no
-- query, title, tag or reason text, no user hash.

CREATE TABLE lovetree_assistant_calls_new (
    id INTEGER PRIMARY KEY,
    app_id TEXT NOT NULL CHECK (app_id = 'lovetree'),
    task TEXT NOT NULL CHECK (task = 'lovetree_assistant'),
    elapsed_ms INTEGER NOT NULL CHECK (elapsed_ms >= 0),
    rank INTEGER CHECK (rank IS NULL OR rank >= 1),
    status TEXT NOT NULL CHECK (status IN ('ok', 'partial', 'unavailable', 'limited')),
    char_count INTEGER NOT NULL CHECK (char_count >= 0),
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    feature TEXT NOT NULL DEFAULT 'capture'
        CHECK (feature IN ('capture', 'tree_tidy', 'intro', 'import_sort', 'ask', 'find', 'tree_review'))
);

INSERT INTO lovetree_assistant_calls_new
    (id, app_id, task, elapsed_ms, rank, status, char_count, recorded_at, feature)
SELECT id, app_id, task, elapsed_ms, rank, status, char_count, recorded_at, feature
FROM lovetree_assistant_calls;

DROP TABLE lovetree_assistant_calls;

ALTER TABLE lovetree_assistant_calls_new RENAME TO lovetree_assistant_calls;
