-- Nullable: NULL is the legacy absent value, not false.
ALTER TABLE oracle_mesh_dispatch ADD COLUMN content_is_image INTEGER
    CHECK (content_is_image IS NULL OR content_is_image IN (0, 1));
ALTER TABLE oracle_mesh_result_attempts ADD COLUMN content_is_image INTEGER
    CHECK (content_is_image IS NULL OR content_is_image IN (0, 1));
