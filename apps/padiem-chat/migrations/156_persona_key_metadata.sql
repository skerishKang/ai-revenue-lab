-- #9377: optional display metadata, separate from the credential/hash record.
-- Legacy keys have no metadata row: their unknown prefix is not reconstructed.
-- A new key and its metadata are inserted in the same transaction.
CREATE TABLE persona_key_metadata (
    key_id TEXT PRIMARY KEY NOT NULL REFERENCES persona_keys(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    key_prefix TEXT NOT NULL
);
