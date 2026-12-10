-- #9723: split the lovetree assistant ledger by feature (capture/tree_tidy/intro).
-- Applied by the D1 provision gate or the local startup migration in name
-- order. Request handlers never create or mutate this schema. Rows written
-- before this column existed are capture calls and read back as 'capture';
-- bodies still have no columns here.

ALTER TABLE lovetree_assistant_calls
    ADD COLUMN feature TEXT NOT NULL DEFAULT 'capture'
    CHECK (feature IN ('capture', 'tree_tidy', 'intro'));
