-- #9124. The observed link and one-time registration receipt are on the code.
-- The key itself lives at the helper. The queue retains only verifier hashes.
ALTER TABLE pc_pairing_codes ADD COLUMN device_key_observed_link_id TEXT;
ALTER TABLE pc_pairing_codes ADD COLUMN device_key_issued_at TEXT;
ALTER TABLE pc_device_links ADD COLUMN device_keys_disabled INTEGER NOT NULL DEFAULT 0
    CHECK(device_keys_disabled IN (0, 1));

CREATE INDEX IF NOT EXISTS pc_device_key_observed_link
    ON pc_pairing_codes(device_key_observed_link_id) WHERE device_key_observed_link_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS pc_device_keys (
    link_id TEXT PRIMARY KEY NOT NULL REFERENCES pc_device_links(link_id) ON DELETE CASCADE,
    current_sha256 TEXT NOT NULL UNIQUE CHECK(length(current_sha256) = 64),
    previous_sha256 TEXT CHECK(length(previous_sha256) = 64),
    previous_until INTEGER,
    paired_at TEXT NOT NULL,
    CHECK((previous_sha256 IS NULL) = (previous_until IS NULL))
);

CREATE TABLE IF NOT EXISTS pc_device_key_nonces (
    nonce_sha256 TEXT PRIMARY KEY NOT NULL CHECK(length(nonce_sha256) = 64),
    link_id TEXT NOT NULL REFERENCES pc_device_keys(link_id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS pc_device_key_nonces_expiry ON pc_device_key_nonces(expires_at);
CREATE INDEX IF NOT EXISTS pc_device_key_nonces_link ON pc_device_key_nonces(link_id);

CREATE TABLE IF NOT EXISTS pc_device_key_failures (
    window_start INTEGER NOT NULL,
    source_sha256 TEXT NOT NULL CHECK(length(source_sha256) = 64),
    surface TEXT NOT NULL CHECK(surface IN ('registration', 'report')),
    failure_count INTEGER NOT NULL,
    PRIMARY KEY(window_start, source_sha256, surface)
);

-- Replacement uses the same state transition as an explicit unlink.
CREATE TRIGGER IF NOT EXISTS pc_device_keys_revoke_link
AFTER UPDATE OF state ON pc_device_links
WHEN OLD.state != 'revoked' AND NEW.state = 'revoked'
BEGIN
    DELETE FROM pc_device_keys WHERE link_id = NEW.link_id;
    UPDATE pc_pairing_codes SET device_key_observed_link_id = NULL
        WHERE device_key_observed_link_id = NEW.link_id;
END;
