-- Retain the original scope of each attempt, including after a lease rolls over.
CREATE TABLE IF NOT EXISTS oracle_mesh_result_attempts (
    dispatch_id TEXT NOT NULL REFERENCES oracle_mesh_dispatch(dispatch_id) ON DELETE CASCADE,
    nonce_sha256 TEXT NOT NULL,
    -- An empty stop acknowledgement may precede actual output from this attempt.
    receipt_kind TEXT NOT NULL DEFAULT 'result' CHECK (receipt_kind IN ('result', 'cancel_ack')),
    user_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    command_id TEXT NOT NULL,
    revision_ref TEXT NOT NULL,
    account_ref TEXT NOT NULL,
    workspace_ref TEXT NOT NULL,
    device_id TEXT NOT NULL,
    node_ref TEXT NOT NULL,
    root_ref TEXT NOT NULL,
    kind TEXT NOT NULL,
    command_text TEXT,
    tool_call_ref TEXT,
    fingerprint TEXT,
    receipt_ref TEXT UNIQUE,
    result_sha256 TEXT,
    result_bytes INTEGER,
    termination TEXT,
    exit_code INTEGER,
    disposition TEXT CHECK (disposition IN ('current', 'history')),
    original_message_id TEXT,
    finished_at TEXT,
    PRIMARY KEY (dispatch_id, nonce_sha256, receipt_kind)
);

CREATE TRIGGER IF NOT EXISTS oracle_mesh_preserve_replaced_attempt
BEFORE UPDATE OF nonce_sha256 ON oracle_mesh_dispatch
WHEN OLD.nonce_sha256 IS NOT NULL AND OLD.nonce_sha256 IS NOT NEW.nonce_sha256
     AND OLD.user_id NOT LIKE 'deleted:%'
BEGIN
    INSERT OR IGNORE INTO oracle_mesh_result_attempts (
        dispatch_id, nonce_sha256, user_id, run_id, command_id, revision_ref,
        account_ref, workspace_ref, device_id, node_ref, root_ref, kind, command_text, tool_call_ref
    ) VALUES (
        OLD.dispatch_id, OLD.nonce_sha256, OLD.user_id, OLD.run_id, OLD.command_id, OLD.revision_ref,
        OLD.account_ref, OLD.workspace_ref, OLD.device_id, OLD.node_ref, OLD.root_ref, OLD.kind,
        OLD.command_text, OLD.tool_call_ref
    );
END;

-- Account erasure anonymizes the replay-prevention row in place.
CREATE TRIGGER IF NOT EXISTS oracle_mesh_erase_owned_attempts
AFTER UPDATE OF user_id ON oracle_mesh_dispatch
WHEN OLD.user_id IS NOT NEW.user_id
BEGIN
    DELETE FROM oracle_mesh_result_attempts WHERE dispatch_id=OLD.dispatch_id;
END;
