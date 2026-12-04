-- #8981 PR3: account-owned auto-reference preference. No browser persistence.
-- Saved on the existing user row; account deletion removes it with the user.
-- This is only a reference preference, never a new execution permission.
ALTER TABLE users
    ADD COLUMN skill_auto_reference_enabled INTEGER NOT NULL DEFAULT 1
    CHECK (skill_auto_reference_enabled IN (0, 1));
