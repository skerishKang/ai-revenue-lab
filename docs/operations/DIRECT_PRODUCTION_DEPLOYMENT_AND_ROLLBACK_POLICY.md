# Production Deployment and Recovery Policy — Pages Automatic / PADIEM Chat Bundle Manual

- Status: portfolio operating policy
- Document steward: Web CTO (execution delegated by Product Owner)
- Decision authority: Product Owner; standing CTO delegation applies to routine review, merge, and approved releases
- Authority: Issue #326
- Intent: `../portfolio/AI_REVENUE_LAB_OPERATING_INTENT.md`

## Applicability, authority, and conflict resolution

- **Two different deployment paths:** Sections 1–14 govern Git-connected **Cloudflare Pages** automatic deployment and its direct-upload prohibition. Section 15 is the existing **PADIEM Chat release bundle**: the `deploy/chat-release/release_chat.ps1` procedure for the non-Git-connected Chat Pages mirror together with the protected GitHub Actions workflows for the Chat Workers. Neither path may be substituted for the other; this document does not create a manual deployment path for any other product.
- **One-person Owner governance (decision dated 2026-10-13):** The Product Owner has delegated routine source review, merge, and release execution to CENTRAL CTO under the existing workflow. Do **not** demand a second independent GitHub account, an unrelated reviewer, a new required-reviewer setting, or a repeated ceremonial Owner approval. Absence of unconfigured GitHub environment reviewers is not a blocker. Respect any real, currently configured GitHub protection and any named, task-specific Owner-reserved decision.
- **Technical verification is not second-person approval:** `independent runtime evidence` means independently checking what Production actually serves against the reviewed source and binding state. `independent local validation` is a separately scoped test role when explicitly necessary. Neither term silently requires a second *human* GitHub deployment reviewer.
- **Precedence:** Current explicit Owner decision → authorized non-public business governance for business decisions → `AGENTS.md` and canonical engineering/deployment policies → product-specific release documentation → historical issue/PR comments. When a lower-priority text conflicts, correct that text before adding a new gate; never infer missing security permissions or bypass protections that GitHub actually enforces.
- A future independent-human approval mandate would be a **new business/process decision**, requiring the Product Owner's explicit instruction; a workflow's `environment: production` label or lack of `required_reviewers` never establishes that mandate.

## 1. Purpose

This policy keeps AI Revenue Lab deployment aligned with its operating intent: move validated product work into real operation quickly, verify it in the actual environment, and recover through reviewed source changes when a critical gate fails.

Deployment policy must not turn unapproved infrastructure into a blocker or require repeated owner work.

For Git-connected Cloudflare Pages projects, **merging an approved PR to the configured Production branch is the deployment action**. Operators observe and verify the resulting automatic deployment. They do not create a second deployment manually.

## 2. Default flow

After an authorized merge (including routine CTO execution under standing Owner delegation), the default flow is:

```text
validated source
→ exact-head approval
→ approved merge to main
→ Git-connected automatic Production deployment
→ immediate Production smoke and acceptance
→ retain or merge a reviewed fix/revert PR
```

Preview and staging are disabled by default.

For a Git-connected project, the following are prohibited unless a new explicit owner decision authorizes the exact exception:

- `wrangler pages deploy` or another direct upload;
- API-created deployment or retry;
- Dashboard deployment retry;
- empty or unrelated commit used only to trigger deployment;
- Preview creation, deployment, or promotion;
- staging-project substitution;
- cancellation and replacement of a Git-triggered deployment.

**Scope of this prohibition (clarified 2026-12-06):** the list above governs a Pages project whose Production is produced by a Git integration. Before applying it, check whether the project is actually Git-connected: the Cloudflare dashboard shows a Git Provider under Workers & Pages → the project → Settings → Build & deployments, and `GET /client/v4/accounts/<account id>/pages/projects/<project>` returns a `source` object only for a Git-connected project. The Chat mirror `padiem-chat` (`https://padiem-chat.pages.dev`) is **not** Git-connected (`Git Provider: No`, no `source` in the API response), so no Git integration can deploy it and this list does not describe its release path. That mirror is deployed only from a pinned `main` SHA by `deploy/chat-release/release_chat.ps1` step 4 (`wrangler pages deploy dist --project-name padiem-chat --branch main`), which is the canonical Chat procedure in §15. A direct upload to a Git-connected project remains prohibited.

A queued or failed automatic deployment is a platform/deployment-pipeline state to observe and report. It is not permission to create another deployment path.

## 3. Authorization boundary

Deployment authorization remains separate from UI, UX, backend, and business verdicts.

- `UI_APPROVED` does not automatically authorize merge or Production exposure.
- A merged PR does not automatically prove a UI, UX, backend, or business verdict.
- A successful automatic deployment does not prove product quality, user value, or revenue.
- Once an accepted PR is merged under standing Owner-to-CTO delegation or a task-specific Owner approval, the Git-connected automatic Production deployment requires no second deployment approval or manual deployment action.

## 4. Dedicated project rule

Each Business uses its own approved Cloudflare Pages project, Worker, or equivalent target.

Before merge, verify:

- repository;
- Business and workspace;
- project or Worker name;
- root directory;
- Production branch;
- reviewed PR exact head;
- Production hostname;
- Access and authorization boundary when applicable.

A green deployment under an unrelated project is invalid evidence.

## 5. Exact-head and merge contract

When a PR is involved:

- verify the latest `origin/main`;
- verify the PR exact head and changed files;
- require the applicable tests and authoritative CI;
- merge only the reviewed expected head;
- record the resulting exact `main` SHA separately from the reviewed PR head;
- allow the configured Git integration to deploy that resulting `main` SHA automatically;
- do not create empty commits merely to trigger deployment;
- do not create an API, Wrangler, Dashboard, Preview, or staging deployment as a substitute for the Git-connected automatic deployment.

Direct upload, API-created deployment, Preview, or staging is permitted only when a **new explicit owner decision** suspends the Git-connected automatic-deployment rule for the exact named operation and explains why. Opening or editing an issue does not create that authority by itself.

## 6. Risk levels

### D0 — documentation only

- no runtime deployment work required;
- a documentation merge may still trigger the platform's configured automatic build, but operators do not create or retry it manually;
- validate scope, links, and formatting.

### D1 — static UI, copy, and local assets

- focused source and browser validation;
- exact-head verification;
- automatic Production deployment after merge;
- Production static and responsive smoke;
- last known-good Production source recorded.

### D2 — frontend runtime or read-only API consumer

- deterministic tests;
- browser and network validation;
- API method and schema checks where applicable;
- automatic Production deployment after merge;
- Production smoke;
- last known-good Production source recorded.

### D3 — backend, secrets, cache, authentication, or persistence

- **full relevant coverage of the changed high-risk boundary**, not an automatic whole-repository or whole-product suite;
- focused deterministic/runtime regression for the changed behavior plus the configured CI that protects affected dependencies;
- broader runtime suites only when the change crosses those broader surfaces;
- secret and authorization boundary verification when those boundaries are actually touched;
- Production configuration prepared before the merge that should activate it whenever practicable;
- exact configuration restoration steps and reviewed source fix/revert path prepared;
- security and leakage checks;
- controlled failure-path verification where safe.

### D4 — migration, billing, destructive data, or irreversible external action

- separate owner authorization;
- recovery rehearsal;
- Preview or staging only when a new explicit owner decision or an already approved Business-specific contract requires it;
- destructive-operation and data-integrity review.

Risk level determines evidence. It does not authorize Preview, staging, or manual deployment for a Git-connected project.

## 7. Recovery evidence

Before an approved merge that can change Production, record the current known-good state:

- current Production deployment or version ID;
- exact deployed source SHA when available;
- active hostname;
- Access or authentication behavior;
- environment-variable, secret, and binding names;
- database or migration state when applicable;
- root and critical-route health.

For source failures, the normal recovery is an expected-head-reviewed **fix or revert PR merged to `main`**, followed by Git-connected automatic deployment.

Configuration restoration may be performed through the relevant control plane when configuration itself caused the failure, but it must not create, retry, promote, or replace a source deployment.

## 8. Automatic Production acceptance

After the Git-connected automatic deployment completes, verify the relevant subset of:

- deployment source SHA and status;
- TLS and hostname validity;
- intended Access or authentication boundary;
- root and critical-route HTTP behavior;
- required static assets;
- API methods, headers, and schemas;
- desktop and mobile critical journeys;
- console, page, CSP, and network failures;
- secret, token, identity, and infrastructure-detail leakage;
- persistence, cache, stale fallback, or destructive behavior.

Do not call a merge "deployed" until the automatic Production deployment is confirmed.

## 9. Failure handling

When the automatic deployment is queued, stuck, or failed before Production changes:

- do not create another deployment;
- do not use Wrangler, API deployment creation, Dashboard retry, Preview, staging, or an empty commit;
- do not cancel and replace the Git-triggered deployment;
- report the exact Cloudflare deployment state;
- leave the last known-good Production serving;
- resume verification only after the automatic deployment succeeds.

When a newly deployed source causes a critical Production failure:

- prepare and merge an expected-head-reviewed fix or revert PR;
- allow the Git-connected integration to deploy it automatically;
- restore configuration separately when the failed change introduced configuration mutations;
- verify the known-good Production state is restored.

Critical failures include:

- root or critical route unavailable;
- TLS or hostname invalid;
- Access or authentication bypass;
- repeated required API 5xx;
- invalid response schema or materially incorrect facts;
- credential, token, private identity, or secret leakage;
- broken static shell or critical runtime;
- unusable primary desktop or mobile journey;
- data corruption or uncontrolled destructive behavior.

## 10. Preview and staging are disabled by default

Preview or staging is not an operator option. It may be introduced only by:

1. a new explicit owner decision authorizing the exact named exception; or
2. an already approved Business-specific contract that explicitly requires it.

Examples that may justify an owner decision include:

- destructive migration rehearsal;
- payment or billing verification;
- high-risk authentication or authorization changes;
- regulated or compliance-sensitive review;
- an external stakeholder who must not access Production.

An operator may not create Preview authority merely by documenting a purpose, opening an issue, or encountering a stuck automatic deployment.

Without explicit authority, do not create Preview secrets, KV bindings, Access applications, branches, builds, deployments, URLs, or evidence packages.

A Preview-only platform defect must not block the normal Git-connected `main` → Production path.

## 11. API, CLI, and owner interaction

API, CLI, and connectors are preferred for **read-only inspection and authorized configuration management**, not for creating an extra deployment on a Git-connected Pages project.

Operators may use them to:

- inspect project configuration and deployment state;
- manage explicitly authorized secrets or bindings;
- verify Access and runtime facts;
- collect sanitized evidence.

Operators must not use them to create, retry, promote, or directly upload a deployment. Only a new explicit owner decision may authorize the exact exception.

Before asking the owner to click a control:

1. verify the action is actually required;
2. inspect the current UI or authoritative API contract;
3. use exact current names;
4. group owner-only actions;
5. never request passwords, OTPs, cookies, private keys, or tokens in chat.

Never ask the owner to choose an alternate deployment mechanism when the Git-triggered automatic deployment is queued, stuck, or failed.

## 12. Evidence

Every Production report should record:

- repository and Business;
- reviewed PR head;
- resulting exact `main` SHA;
- Git-connected project and Production branch;
- automatic deployment ID and status;
- Production URL;
- previous known-good Production source and configuration;
- tests and CI;
- Production smoke and acceptance results;
- secret and binding names without values;
- fix/revert PR required: yes or no;
- final disposition.

Useful dispositions include:

```text
AUTOMATIC_PRODUCTION_DEPLOYMENT_VERIFIED
AUTOMATIC_PRODUCTION_DEPLOYMENT_PENDING
BLOCKED_CLOUDFLARE_PRODUCTION_BUILD_QUEUE
PRODUCTION_FIX_OR_REVERT_MERGED_AND_VERIFIED
PREVIEW_DISABLED_NOT_USED
```

## 13. Portfolio Console rule

Portfolio Console uses project `ai-revenue-portfolio-console` with Production branch `main`.

Its Preview TLS defect is tracked in Issue #324 as historical platform evidence and grants no Preview authority.

Portfolio Console operation must:

- merge reviewed source to `main` and allow the Git integration to deploy automatically;
- never use Wrangler direct upload, API deployment creation, Dashboard retry, Preview, or staging without a new explicit owner decision;
- preserve Cloudflare Access;
- manage GitHub App secrets and KV bindings as configuration only;
- verify live API, cache, stale fallback, desktop, mobile, and leakage boundaries after the automatic deployment succeeds;
- use a reviewed fix or revert PR for source recovery.

## 14. Relationship to phase gates

UI, UX, and backend gates define what work is authorized. Sections 1–14 define how an authorized merge reaches Production through the existing Pages Git integration and how failures are recovered; §15 separately controls the existing PADIEM Chat release bundle (COM2 backend, front Worker, Pages mirror, Chat edge Worker, private STT and control-plane grant). Neither path adds a second human approval.

A phase document must not imply that Preview, staging, or manual deployment is available unless it links to a new explicit owner decision or an already approved Business-specific exception.

## 15. PADIEM Chat release bundle — single-owner protected manual release (owner decision 2026-10-13; bundle scope 2026-12-06)

**Scope:** `skerishKang/ai-revenue-lab` Chat production. It covers the B62 `padiem-chat` production **Worker code deployment** under [#4522](https://github.com/skerishKang/ai-revenue-lab/issues/4522) and [#4549](https://github.com/skerishKang/ai-revenue-lab/issues/4549) with its existing P01 SSE-only settings gate under [#3930](https://github.com/skerishKang/ai-revenue-lab/issues/3930), and — since 2026-12-06 — the other surfaces that the single Chat release command `deploy/chat-release/release_chat.ps1` already deploys: the COM2 application, the `padiem-chat-front` Worker, the `padiem-chat.pages.dev` mirror, and the private STT / control-plane grant Workers connected to the release by [#9457](https://github.com/skerishKang/ai-revenue-lab/pull/9457). This is a **product-specific, existing GitHub Actions manual code/configuration release contract**, not a change to §1–14's Git-connected **Pages** automatic deployment policy, nor authorization to deploy B14, B54, Engine or any other Worker.

This section records the procedure already in use. It creates no new permission and no new approval step.

### 15.1 What the release bundle contains

`deploy/chat-release/release_chat.ps1` is the only command that releases Chat end to end. Its steps are the canonical route for every surface below; the step numbers match the script and `deploy/chat-release/README.md`.

| Surface | What it deploys | Canonical route | Approval | Reversal |
|---|---|---|---|---|
| Backend | COM2 Chat application (API, SSE; no static assets) | Step 2: the script's ssh launcher runs `deploy/host-com2/deploy_from_main.sh <sha> --apply` on COM2 inside a `systemd-run` unit and requires `chat:PASS` or `chat:SKIP` | Standing Owner-to-CTO delegation; the first real run belongs to the CTO | Re-run the same script with the last known-good `main` SHA recorded in `release_<n>.log` |
| Front Worker | `padiem-chat-front` — the `chat.padiem.net` entry point, including its `[assets]` static tree | Step 3: `node --test`, record the previous Version ID, then `wrangler deploy --keep-vars --assets <stamped static>` | Same | Step 6 automatic `wrangler rollback <recorded version>` (`FRONT_ROLLED_BACK_TO` in the summary); the same command manually when a later surface failed |
| Pages mirror | Project `padiem-chat` → `https://padiem-chat.pages.dev` | Step 4: `node build.mjs`, then `wrangler pages deploy dist --project-name padiem-chat --branch main` | Same | A mirror-only failure is recorded as `PAGES_VERIFY_FAIL` and must not roll the front back; reversal is a redeploy of the previous SHA's `dist` |
| Chat edge Worker | `padiem-chat` (Python Worker, D1 and bindings) | Step 2b: `release_workers.py` dispatches `.github/workflows/b62-production-code-deploy-gate.yml` mode `deploy_production_code`, confirmation `DEPLOY_B62_PRODUCTION_CODE_FROM_EXACT_MAIN` | Same, through the existing protected `production` environment | The same gate's `rollback_production_code` with `WORKER_PREVIOUS_VERSION` |
| Private STT and control-plane grant | `padiem-voice-stt`, `padiem-control-plane-engine-admission` | Step 2b: `release_workers.py` dispatches `.github/workflows/padiem-voice-mode1-production-release.yml` mode `activate`, confirmation `ACTIVATE_PADIEM_MODE1_PRIVATE_STT_FROM_EXACT_MAIN` (grant first, STT second) | Same | The workflow has no restore mode: use the approved Cloudflare version-restore procedure with the previous versions recorded before the run |

A failure in any stage stops the release: the later steps are not attempted, and the summary plus `release_<n>.log` is the deploy record. Releases 437–439 were run exactly this way on `main` (their audit logs `release_437.log`–`release_439.log`), which is the evidence for recording these steps here.

### 15.2 Cloudflare accounts — name the account in every command

Chat lives in one Cloudflare account. The second account in the same login holds unrelated products, so a command that does not name an account can fail or read the wrong one.

| Account name | ID last 4 (already public in this repository) | Resources used by this bundle |
|---|---|---|
| `Charliekant` (display name in the Cloudflare dashboard: Charliekant Gmail account) | `6932` | `padiem-chat`, `padiem-chat-front`, `padiem-voice-stt`, `padiem-control-plane-engine-admission`, Pages project `padiem-chat` |
| Padiem | `a41d` | Nothing in this bundle (`padiem-danjion-api-*`, `cgi`, `padiem-contact-verification` and others) |

Source: `docs/operations/CLOUDFLARE_USAGE_20261103.md`. The full Chat account ID is the public `$Script:CloudflareAccountId` value in `deploy/chat-release/release_chat.ps1`; do not add another copy of it to new documents.

- Every read or write command names its account: `CLOUDFLARE_ACCOUNT_ID` (the script pins the Chat account and stops with `STEP1_FAIL` when a different value is already set), `--account-id` where the command supports it, or `/accounts/<id>/...` in an API path.
- With more than one account in the stored Wrangler login, an account-less `wrangler deployments list` fails. Report that state as an account-selection failure, not as a permission or product failure.
- A missing resource in the `Padiem` account is not evidence that it is missing from the Chat account, or the reverse.

### 15.3 Pre-deploy shell check — names, never values

A Cloudflare credential variable left over from another account or another token makes readback fail or point at the wrong account. Check the **names** before a release and run it from a clean shell.

- Names to check: `CLOUDFLARE_API_TOKEN`, `CF_API_TOKEN`, `CLOUDFLARE_API_KEY`, `CF_API_KEY`, `CLOUDFLARE_EMAIL`, `CF_EMAIL`, `CLOUDFLARE_ACCOUNT_ID`.
- List the names only; never print, copy or log a value.
- Clearing them in a child process, and the `.env` reload caveat, follow [CLOUDFLARE_CREDENTIAL_OPERATIONS.md](CLOUDFLARE_CREDENTIAL_OPERATIONS.md) §3.
- `release_chat.ps1` stops with `STEP1_FAIL` when `CLOUDFLARE_ACCOUNT_ID` is set to anything but the Chat account. `release_workers.py` stops with `WORKER_RELEASE=UNRESOLVED` when `CLOUDFLARE_ACCOUNT_ID` or read credentials are missing.

The owner has confirmed that this repository is operated predominantly by one person. **A second account owned and controlled by that same person is not an independent human reviewer.** An unconfigured GitHub `production` Required Reviewer rule (`required_reviewers=0`) is **not a release blocker** and the owner must not be asked to invent a second GitHub identity or authorize an additional reviewer. Older #4522 commentary stating independent required reviewers are mandatory for this specific rollout is superseded by this dated owner decision. **Do not delete the `production` environment, disable or bypass an actual existing protection, add collaborators, change repo settings, or claim a review gate was satisfied.** If GitHub enforces a protection at execution, satisfy it legitimately or stop; this policy is not a technical bypass.

### 15.4 Mandatory substitute controls — fail closed

1. **Authority and scope:** Rely on the recorded standing Owner-to-CTO execution delegation for routine work; additionally record a specific Owner permission, scope or release window only when actually reserved or specified. Do not manufacture a new approval step or time window. CENTRAL owns exact-head review and execution; local agents do not deploy, and source PR merge alone is not production verification. Preserve all existing authentication, model, D1 and customer-entitlement feature holds.
2. **Revision and checks:** Require reviewed source merged to current `main`, relevant required exact-HEAD CI and GitGuardian success, plus no conflicting deployment; re-check exact `main` SHA before any write. Do not infer readiness from historical CI or source green alone.
3. **Nonmutating preflight first:** Use existing `.github/workflows/b62-production-code-deploy-gate.yml` `repository_preflight` and `cloudflare_readonly` modes on exact current `main`, with the existing canonical Worker, hostname, binding and secret authority checks. Require D1 migration **008 and 040 both EXACT**, same Worker-bound `PADIEM_CHAT_DB`, recovery capability, current served/version topology, valid scoped credentials, and no unverified identity/config drift. **Migration 040 was already applied/read back EXACT; do not apply it again.**
4. **Rollback and configuration:** Record the latest verified 100%-served old Worker version and available rollback path; preserve actual D1, R2, service, environment-variable and secret bindings. Do not log token/secret values or create a replacement credentials workflow. Unknown/ambiguous responses block mutation.
5. **Single controlled deployment:** Only if all checks pass, use the existing explicit, bounded `workflow_dispatch` `deploy_production_code` path with exact `target_sha` and its established confirmation string. Keep the existing GitHub `production` environment reference; do not weaken its technical safeguards. No implicit deploy on arbitrary merge, parallel deployment, fallback upload, or ad-hoc `wrangler` command.
6. **Verified evidence from the running service (not a second-person review):** Require exact newly served version readback, health and previous-binding parity, and authenticated owner P01 status/approval/SSE journey with bounded Chat/Claw/Calendar acceptance where relevant. A successful workflow/merge is not equal to a verified live customer session; on failure use the existing bounded rollback/recovery contract, no blind retries.

`RELEASE_AUTHORITY=SINGLE_OWNER` · `SECOND_PERSONAL_ACCOUNT_REQUIRED=NO` · `EXISTING_GITHUB_PROTECTIONS_BYPASSED=NO` · `D1_040_REAPPLY=NO` · `PRODUCTION_MUTATION_BEFORE_PREFLIGHT=NO`.

**Canonical identity authority (2026-10-28):** its reviewed product boundary lives twice — the code pin `_ALLOWED_PRODUCTS` in `packages/padiem-control-plane/identity_authority_worker.py` and the `CONTROL_PLANE_ALLOWED_PRODUCTS` var in `packages/padiem-control-plane/wrangler.identity-authority.jsonc` — and the Worker closes at startup (`RuntimeError: identity authority product boundary does not match the reviewed product set`) whenever the two disagree, so that Worker's code and vars must go up in **one** `wrangler deploy`, never one before the other. Production currently runs the older matching pair and is not part of this bundle.

**Technical exception:** The file `b62-current-main-production-deploy-trigger.yml` has a separate path-scoped `push` trigger when **that workflow file itself** is changed. Do not edit/merge it as a casual documentation change; review its deployment-dispatch effect separately. This policy amendment does not modify either deployment workflow.

**Historical evidence at adoption (2026-10-13):** D1 040 was proven EXACT in #4522; at the time, the new Worker served status and authenticated owner P01 E2E were not yet verified. For the **current** live served version and remaining E2E, consult [#3936](https://github.com/skerishKang/ai-revenue-lab/issues/3936) and fresh workflow readback, not this historical snapshot. The single-owner decision does not imply deployment or user acceptance.
