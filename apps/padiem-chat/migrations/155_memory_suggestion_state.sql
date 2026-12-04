-- #8981 save suggestion: account settings and once-per-conversation offer marker.
-- No draft, message excerpt, tool result, secret or memory body is written here.
-- Only explicit approval uses the existing claw_approved_memory table.
CREATE TABLE claw_memory_suggestion_state (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (user_id, scope)
);
