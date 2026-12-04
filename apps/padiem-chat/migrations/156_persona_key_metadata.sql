-- #9377: public display metadata; existing hash-only keys cannot recover a prefix.
ALTER TABLE persona_keys ADD COLUMN label TEXT NOT NULL DEFAULT '';
ALTER TABLE persona_keys ADD COLUMN key_prefix TEXT;
