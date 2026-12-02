-- #9124 item 11 part 2: the PC's reply to one page request of a running detached job.
--
-- A read of a job that is still running asks the PC for one page of its output
-- (a page dispatch). The PC answers with one frame; the queue keeps that frame
-- until the waiting read takes it, so a read that outlives its own wait can still
-- find the answer. The frame is the PC's own bytes of the job's output, so the row
-- lives only as long as the dispatch it answers (ON DELETE CASCADE).
--
-- Additive: a database without this table keeps every existing dispatch unchanged,
-- and the store reports page reads as unavailable.
CREATE TABLE IF NOT EXISTS oracle_mesh_page_result (
  dispatch_id TEXT PRIMARY KEY REFERENCES oracle_mesh_dispatch(dispatch_id) ON DELETE CASCADE,
  frame_base64 TEXT NOT NULL CHECK(length(frame_base64) > 0),
  stored_at TEXT NOT NULL
);
