# CI observation artifact v1

Each artifact contains exactly one `ci-gate-record.json` file. Its name begins
with `ci-gate-v1-` and includes the job ID, matrix instance and run attempt.
All records carry a schema version, repository, pull request number (null for
other events), exact head SHA, workflow filename, run ID and run attempt.

A plan contains one entry per declared execution job:

```json
{
  "schema_version": 1,
  "kind": "plan",
  "repository": "owner/repository",
  "pr_number": 42,
  "head_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "workflow": "example.yml",
  "run_id": 123456,
  "run_attempt": 1,
  "checks": [
    {"check_id": "unit-tests", "selected": true, "reason": "scope=full", "expected_instances": ["0", "1"]},
    {"check_id": "static-check", "selected": false, "reason": "scope=full"}
  ]
}
```

`expected_instances` is optional and defaults to `["0"]`; matrix plans declare
all expected indices. Only plan records are written: they describe selection,
not execution outcomes. Execution job status and conclusion come from the
workflow-jobs API for the exact run attempt. A selected job with no matching API
job, or one that is still running or lacks a conclusive result, cannot be
inferred to have succeeded. An unselected check is not evidence of a successful
execution. The record is workflow-produced evidence, not a signed attestation.

Browser QA plans record path classification only. The observer reads the
current PR labels for the same head and applies `move-only` to the five QA
groups before comparing them with the observed jobs. An unavailable label
lookup or a conflict with the jobs API leaves the evidence incomplete.

Plan record and upload steps are non-blocking. A plan job that never starts,
a lost or cancelled runner, or an upload failure may leave no plan artifact.
If no v1 artifacts exist for the run, the legacy job-result observation remains
available; absence of a plan does not establish why a check was skipped. Once
v1 evidence exists, missing, duplicate, conflicting, malformed, expired or
wrong-identity evidence makes the observation incomplete rather than silently
falling back. API failures or missing/ambiguous job results likewise cannot be
reported as success.

A failed-jobs-only rerun can leave the plan from an earlier attempt while only
failed execution jobs run again. Attempts are not combined: if v1 artifacts
exist only for an earlier attempt, the current attempt is incomplete, not a
legacy fallback and not a license to reuse stale selection evidence. For
example, if attempt 1 has a plan selecting `unit-tests` and attempt 2 reruns
only `unit-tests`, attempt 2 has no current plan; report incomplete even if
the attempt 2 API result is successful. A full rerun that produces a fresh
plan can provide current-attempt selection evidence.
