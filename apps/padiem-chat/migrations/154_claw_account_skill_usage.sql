-- #8981 PR4. Verified, owner-scoped reference to a skill used for one real run.
-- The row contains no prompt, tool arguments, stdout, credentials or approvals.
-- A run ID is immutable per account; an old run cannot be re-bound to a skill.
CREATE TABLE claw_account_skill_usage (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL,
    skill_id TEXT NOT NULL REFERENCES claw_account_skills(id) ON DELETE CASCADE,
    used_version INTEGER NOT NULL,
    corrective_request INTEGER NOT NULL DEFAULT 0
        CHECK (corrective_request IN (0, 1)),
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, run_id)
);
CREATE INDEX idx_claw_account_skill_usage_owner
    ON claw_account_skill_usage(user_id, skill_id, run_id);
