-- One-time repair of connector runs that ended and were never recorded as ended.
--
-- A PC command's result moves its run to 'running' and leaves the closing to
-- the lane that owns the run. A run the connector gateway staged had no lane
-- to close it once its call returned, so every such run whose command
-- succeeded stayed 'running'. The code now closes the run where the command's
-- result arrives; this closes the rows that piled up before that.
--
-- What is closed, and why it is known to have ended:
--   * action 'pc_files_query' staged by the connector gateway (its title);
--   * still 'running' with a stored result summary. For these runs 'running'
--     with a summary is written only when a command's result arrived as a
--     success; a failed command wrote 'failed' instead. A connector run holds
--     one command, so its work is over.
--
-- What is left alone:
--   * a run with no result summary — its command has not reported, so it may
--     be running right now, or its PC may never answer. Nothing in this
--     database tells those apart;
--   * a run touched within the last ten minutes. A call that is still holding
--     its run closes it itself within seconds of the result, so ten minutes
--     keeps this away from anything in flight;
--   * every other lane's run, every other action and every other status.
--
-- updated_at is kept: it is the time the result arrived, which is when the run
-- really ended.
UPDATE claw_run_history
SET status = 'completed'
WHERE action = 'pc_files_query'
  AND status = 'running'
  AND result_summary IS NOT NULL
  AND substr(title, 1, 13) = '외부 AI PC 작업: '
  AND updated_at < strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-10 minutes');
