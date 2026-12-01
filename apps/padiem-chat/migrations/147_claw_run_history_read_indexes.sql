-- Two read paths walked an owner's whole run history.
--
-- 1. Before the run history is listed, an unanswered confirmation card past its
--    window is retired (one UPDATE narrowed to the owner and to
--    status = 'waiting_approval'). The only index was (user_id, created_at), so
--    the statement visited every run row of that owner to test the status,
--    while holding the writer. With status in the index it visits waiting
--    cards only.
-- 2. Opening a conversation asks whether one of its runs is still unfinished.
--    There was no path from a conversation to its runs, so the answer came out
--    of the owner's full list. The second index is that path; status sits at
--    its end so the unfinished test is answered from the index and only the
--    rows that are returned are fetched.
--
-- Additive only: no column, no row and no existing index changes.
CREATE INDEX IF NOT EXISTS idx_claw_run_history_user_status_created
ON claw_run_history (user_id, status, created_at);

CREATE INDEX IF NOT EXISTS idx_claw_run_history_user_conversation_created
ON claw_run_history (user_id, conversation_id, created_at, status);
