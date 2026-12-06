-- #9346: optional choices owned by the existing conversation row.
ALTER TABLE conversations ADD COLUMN model_options_json TEXT
    CHECK (model_options_json IS NULL OR json_valid(model_options_json));
