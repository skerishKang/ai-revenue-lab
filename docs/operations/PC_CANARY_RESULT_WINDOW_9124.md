# #9124 PC canary response-window diagnosis and repair plan

## Operating evidence (read-only, UTC)

All three cases use the same QA drive-list request and the same canary script blob
(55db48e43541). The monitor can wait 600 seconds, but the Chat front door
grants 60 seconds minus an 8-second return margin to one answer.

| Milestone | Pass (Dec 3) | Fail A (Dec 4) | Fail B (Dec 4) |
| --- | --- | --- | --- |
| Request accepted | 11:22:06 | 07:48:32 | 16:54:48 |
| First token from request start | 3.932 s | 24.587 s | 11.068 s |
| Earlier PC internal route observed | 11:22:11 | 07:49:02 | Not correlated |
| Dispatch created | 11:22:14 | 07:49:22 | Not found by verdict |
| Result received/stored | 11:22:16 | 07:49:24 | Not found by verdict |
| Total response time | 15.243 s | 52.159 s | 52.198 s |
| Recorded reason | none | pc_dispatch_no_result_in_window | pc_dispatch_no_result_in_window |

In Fail A, first-token latency consumed roughly 24.6 seconds, and an
internal PC-files request was observed around 30 seconds after acceptance.
A subsequent internal PC-files request completed around 49 seconds, then
the queue dispatch was created around 50 seconds. Thus delay was spread
between initial token generation and subsequent PC-tool orchestration;
the queue API creation itself took approximately 3 ms, and executor reply
plus result persistence took about two seconds. The existing logs lack a
per-run timestamp for the exact tool selection boundary, so the 24-30s and
30-50s intervals must not be claimed as exclusive model/PC preparation
times. Device, grant and queue claim substeps are not separately attributable
from these logs.

In Fail B, the selected tool was logged, but no dispatch correlated with its
run before the 52-second response-window expiry. Other PC dispatches were
being serviced in parallel. The time-window result alone does not prove a
queue-wide saturation condition. The read-only DB inspection used an
immutable view of a live WAL database, which can omit uncheckpointed rows.

The root defect is that an answer-window expiry was treated as a confirmed
PC failure, overwriting the still-possible or already-stored durable outcome.
The repair must not change the 60-second front-door or the monitor's
600-second limit.

## Proposed state and display contract

- A known dispatch that has not produced a verified result stays pending.
  A late result may complete through the existing owner-scoped result
  authority; already-completed runs are never downgraded.
- A run with definitively no dispatch after its response window is a
  separately coded failure, without claiming the PC itself failed.
- The user receives a clear still-waiting notice and an existing
  owner-scoped result-read path. No new timer or implicit retry is introduced.
- Canary keeps waiting for a pending run within the existing 600-second
  monitor window. If it eventually gets a verified PC command result,
  report PASS with a delayed-result warning; otherwise preserve FAIL for
  a genuinely failed run or exhausted monitor budget.
- Preserve account isolation, receipt verification, idempotent claims, and
  the rule that one completed result cannot become failed.

## Execution boundary

Local code and tests only. No operating-server write, service restart,
schema migration, deployment, or merge.