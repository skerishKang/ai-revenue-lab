# COM2 and GitHub-hosted CI: current division of labour

Verified against this repository on 2026-10-21 (`gh api` on the live ruleset, the workflow
files in `main`, and the recorded runs cited below). This is the operating structure; the
superseded COM2-primary pilot is kept as a dated record at the bottom of this file.

## Required gate

- The only required status check on `main` is the ruleset `PADIEM COM2 policy gate`
  (id `25431914`, enforcement `active`), whose `required_status_checks` list contains exactly
  one context: `COM2 full policy`. `strict_required_status_checks_policy` is `false`.
  Legacy branch protection returns `Branch not protected` (404), so no second authority
  configures the same gate.
- The context name is historical. `COM2 full policy` is posted by
  `.github/workflows/com2-pr-auto-sandbox.yml`, and that job runs on the GitHub-hosted
  `ubuntu-24.04` runner: an offline container build (`--pull=never --network=none --read-only`)
  executes the full policy suite and the job publishes the pending/success/failure status on the
  exact open same-repository PR head SHA.
- Trigger chain on every PR: `operations-policy-guard.yml` (`pull_request`, hosted, no PR code
  checked out) → `workflow_run` → `com2-pr-auto-sandbox.yml`. The sandbox `if:` requires the
  guard run to have completed successfully, `event == 'pull_request'`, a same-repository
  `head_repository`, and a resolvable PR number. Fork PRs never reach it and keep hosted
  validation only.
- `#6901`: the former `com2-pr-policy-trigger.yml` echo lane was removed. It ran on every PR
  only to emit that trusted event, and its always-green `COM2 policy dispatch` check could be
  read as a policy result. One PR now starts two lanes, not three.
- General browser QA is GitHub-hosted: `b62-browser-qa-unified.yml` and the per-surface
  `*-browser-qa` checks run per push/PR and are the default path.

## COM2 runners

- Two self-hosted runners carry the `padiem-com2-ci` label (`COM2-PADIEM-CI`,
  `COM2-PADIEM-CI-2`). They are retained for **selective** special QA and optional PR CI chosen by `CI_RUNNER_LABELS`.
- PR CI 실행기 선택: 저장소 변수 `CI_RUNNER_LABELS`(JSON 배열, 예 `["self-hosted","Linux","X64","padiem-com2-ci","cgi"]`)을 넣으면 변수를 쓰는 PR CI 작업이 그 실행기에서 돌고, 변수를 비우거나 지우면 `["ubuntu-24.04"]` 기본 실행기로 돌아간다.
- All 17 `com2-b62-*` canaries are `workflow_dispatch`-only and take an exact 40-lowercase-hex
  `sha` (or `pr_number`) input. None has a `pull_request`, `push`, `schedule` or `workflow_run`
  trigger, so a push does not fan out COM2 work.
- A canary resolves its workflow file from the default branch but checks out the supplied PR
  head, so head-side **script** edits are tested while head-side **workflow** edits take effect
  only after merge. Each canary is non-required: it publishes its own `statuses` context and
  cannot block a merge.
- Each canary executes through a root-owned host command (for example
  `/usr/local/sbin/padiem-ci-b62-generic-browser-check`), never through PR-controlled shell on
  the host. Those commands, their ordered script lists and the runner installation are host
  configuration and are out of scope for repository changes.

## Visual-tail lane scopes

The B62 visual tail (Glass Shell, Glass Zoom, Chat Gutter) runs in two lanes with two scopes.

| Lane | Invocation | Scope | Suites |
| --- | --- | --- | --- |
| GitHub-hosted browser QA (`b62-browser-qa-unified.yml`, `pull_request`) | `b62_browser_qa_tail_parallel.py --scope full` | `full` | Shell, Glass Zoom, Chat Gutter |
| Isolated COM2 container (root-owned host command) | `b62_browser_qa_tail_parallel.py` | `isolated` (runner default) | Shell, Chat Gutter |

- The hosted lane is the Glass Zoom proof: it runs on every pull request and renders the
  2560x1440 Glass surface (measured: 24.10 s for the zoom suite, tail 3/3, `FAIL_COUNT=0`).
- The isolated lane does not repeat that high-resolution duplicate. The same suite never
  completed inside the 1-CPU/768MB container's budgets (measured: the 240 s per-suite cap, and
  a fail-closed fan-in that turned the whole canary red, so the lane's other suites stopped
  producing a signal). The isolated scope keeps the Shell and Chat Gutter composition checks,
  which do fit the container (measured: Shell 48.46 s, Chat Gutter 24.34 s).
- The skip is never a pass. The runner prints `B62_VISUAL_TAIL_SCOPE=isolated`,
  `B62_VISUAL_TAIL_SKIPPED=b62_glass_zoom_visual_qa.py`, the skip reason, the hosted coverage
  that replaces it, `B62_VISUAL_TAIL_EXECUTED=2` and `B62_VISUAL_TAIL_SKIPPED_COUNT=1`; the
  skipped suite is not reported as a case and not counted in the fail count.
- The full scope stays the hosted lane's explicit, contract-tested contract
  (`.github/tests/test_b62_visual_tail_lane_scope.py` checks that every repository-side
  invocation of the runner asks for `--scope full`). No assertion, timing window, retry bound,
  product source or required check name changed.


## Failover

- `com2-policy-hosted-failover-watch.yml` and `com2-mobile-hosted-failover-watch.yml` run from
  the trusted default branch (`schedule` plus `workflow_dispatch`, no PR-controlled code) and
  trigger an exact-SHA hosted backup when a policy status is stale.
- `operations-policy-guard-hosted-backup.yml` is the on-demand hosted policy backup
  (`workflow_dispatch`). `operations-policy-guard.yml` still runs on `pull_request`: its
  contract-report job runs on every PR, while its blocking policy suite runs only for fork PRs
  and manual recovery, because `COM2 full policy` owns the same-repository verdict.

## Dated record: the COM2-primary pilot (superseded, retained as history)

The text below is the design that was under verification before #5338 closed it. It is kept
verbatim as the record of that stage; it is not the current structure.

- GitHub remains the repository, PR review, Actions orchestration, and check record authority.
- The trusted default-branch COM2 workflow consumes a completed lightweight PR event and verifies
  the still-open exact same-repository PR HEAD before a bounded offline Docker policy test.
- The root-owned COM2 command is `/usr/local/sbin/padiem-ci-full-policy-check`, not PR-controlled
  scripts on the host.
- The existing hosted Operations Policy Guard remains active pending validated primary check
  attribution and failover. `operations-policy-guard-hosted-backup.yml` can run the complete
  hosted policy suite on demand.
- Fork PRs are not executed by the COM2 workflow; they retain hosted validation.
- Do not remove the hosted required check until COM2 status attribution and fallback recovery are
  demonstrated against the PR's exact SHA.

Transition evidence, measured at the time and recorded in issue #5338 (see its closing comment
`…issuecomment-6300737309`; those figures are the 2026-10-20 measurement, not a current one):

- The required policy run moved from COM2 to GitHub-hosted: of 130 `PR Full Policy Check (after Policy Guard)` runs
  after the switch, 122 ran hosted and 8 on COM2; last COM2 execution `39420735190` at
  2026-10-20T12:14:18Z, first hosted `39420970367` at 2026-10-20T12:16:08Z.
- Automatic COM2 browser-canary fan-out dropped to zero: 3 days before the switch, 226 PR policy
  triggers produced 1,165 canary runs (5.2 per PR); after it, 122 triggers produced 6 canary runs,
  all manual `workflow_dispatch`.
- Same-workflow durations: median 165s → 50s, p90 912s → 59s, max 2,456s → 104s, cancelled
  45 → 1.
- The residual that this file's reconciliation closes is tracked in #5210: the Generic Browser
  visual tail on COM2 and the two stale documents (`COM2_CI_PRIMARY_FAILOVER_VERIFY.md`,
  `COM2_CI_COMMIT_STATUS_E2E.md`).
