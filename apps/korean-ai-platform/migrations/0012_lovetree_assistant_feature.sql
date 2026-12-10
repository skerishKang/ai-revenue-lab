-- #9723: lovetree_assistant lane label. Rows written before the JSON lanes
-- opened are capture by definition, so the default backfills them. The CHECK
-- keeps the feature a closed category, never caller-supplied free text.
-- Applied by the same name-ordered migration appliers as 0008; handlers
-- only insert the validated mode value.

ALTER TABLE lovetree_assistant_calls
    ADD COLUMN feature TEXT NOT NULL DEFAULT 'capture'
    CHECK (feature IN ('capture', 'tree_tidy', 'intro'));
