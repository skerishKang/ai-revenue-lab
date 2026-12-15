-- #9938: one server-authenticated PC turn, not a billing or message row.
CREATE TABLE IF NOT EXISTS chat_pc_work_turns (
    product TEXT NOT NULL CHECK (product IN ('chat', 'claw')),
    subject_ref TEXT NOT NULL,
    product_user_id TEXT NOT NULL,
    subject_hash TEXT,
    session_ref TEXT NOT NULL,
    log_id TEXT NOT NULL UNIQUE,
    started_at TEXT NOT NULL,
    last_proof_at INTEGER NOT NULL,
    pc_work_metrics_json TEXT,
    pc_work_metrics_recorded_at TEXT,
    PRIMARY KEY (product, subject_ref, session_ref),
    CHECK ((subject_ref GLOB 'usr_*' AND product_user_id = subject_ref AND subject_hash IS NULL)
        OR (subject_ref GLOB 'sub_*' AND subject_hash IS NOT NULL AND length(subject_hash) = 64)),
    CHECK ((pc_work_metrics_json IS NULL) = (pc_work_metrics_recorded_at IS NULL))
);

CREATE INDEX IF NOT EXISTS chat_pc_work_recent ON chat_pc_work_turns (
    COALESCE(pc_work_metrics_recorded_at, started_at) DESC, log_id DESC
);
CREATE INDEX IF NOT EXISTS chat_pc_work_subject ON chat_pc_work_turns (subject_ref);
CREATE INDEX IF NOT EXISTS chat_pc_work_owner ON chat_pc_work_turns (product_user_id, subject_hash);
CREATE INDEX IF NOT EXISTS chat_pc_work_retention ON chat_pc_work_turns (started_at);
