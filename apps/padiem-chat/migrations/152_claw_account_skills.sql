-- #8981: account-owned advisory text, never an execution or permission grant.
CREATE TABLE claw_account_skills (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    current_version INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_claw_account_skills_owner
    ON claw_account_skills(user_id, updated_at DESC, id DESC);

CREATE TABLE claw_account_skill_versions (
    id TEXT PRIMARY KEY,
    skill_id TEXT NOT NULL REFERENCES claw_account_skills(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    previous_version INTEGER,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    source_conversation_id TEXT NOT NULL,
    source_run_id TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    approval_receipt_ref TEXT NOT NULL UNIQUE,
    approval_digest TEXT NOT NULL,
    UNIQUE(skill_id, version)
);
CREATE INDEX idx_claw_account_skill_versions_owner
    ON claw_account_skill_versions(user_id, skill_id, version DESC);

-- A review is not an approved skill. A short-lived, sanitized proposal is
-- stored separately so edits, rejection, and approval are cross-worker atomic.
-- The execution pause/continuation handoff has a different authority.
CREATE TABLE claw_account_skill_proposals (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL,
    skill_id TEXT,
    base_version INTEGER,
    body_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    expires_at_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX idx_claw_account_skill_proposals_expiry
    ON claw_account_skill_proposals(expires_at_ms);
CREATE INDEX idx_claw_account_skill_proposals_owner
    ON claw_account_skill_proposals(user_id, skill_id);