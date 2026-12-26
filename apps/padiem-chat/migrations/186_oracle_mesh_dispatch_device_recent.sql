-- The typical-duration read walks one owner's commands on one PC newest first.
CREATE INDEX IF NOT EXISTS idx_oracle_mesh_dispatch_device_recent
ON oracle_mesh_dispatch (user_id, device_id, created_at);
