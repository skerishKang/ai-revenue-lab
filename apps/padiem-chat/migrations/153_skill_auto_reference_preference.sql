-- #8981 PR3: account-owned reference preference, never execution authority.
-- One optional row per account; absence means the default is enabled.
-- The table representative is proven by sqlite_master; no new PRAGMA needed.
CREATE TABLE claw_account_skill_preferences (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    auto_reference_enabled INTEGER NOT NULL DEFAULT 1
        CHECK (auto_reference_enabled IN (0, 1)),
    updated_at TEXT NOT NULL
);
