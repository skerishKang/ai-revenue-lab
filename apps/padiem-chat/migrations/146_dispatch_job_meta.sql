-- #9098: keep the background/job tracking metadata the queue store keeps in
-- `queue_background_dispatch`, on the D1 store too. `create_oracle_mesh_dispatch`
-- stages an execution row; a job-tracked read/command also carries a small
-- operation record (op + its selectors) so a later `job_id` continuation can
-- reconstruct the exact request. That data is separate from the execution row,
-- so it is stored beside it rather than widening `oracle_mesh_dispatch`. Additive
-- only: a database without this table loses no execution row, and a row without
-- metadata (legacy, or a plain non-job dispatch) reads as no job operation.
CREATE TABLE IF NOT EXISTS dispatch_job_meta (
    dispatch_id TEXT PRIMARY KEY,
    background INTEGER NOT NULL DEFAULT 0,
    job_operation_json TEXT
);
