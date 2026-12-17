# AI Revenue Lab

AI Revenue Lab is a public development and engineering repository for testing a specific business hypothesis:

> Abundant AI production can do more than reduce cost; it can make new personalized digital products and revenue models economically viable.

This repository publishes development and engineering source and policy only. Internal business and operating governance is **not** published here; read the root [`AGENTS.md`](AGENTS.md) for the non-public governance location and the decision order.

한국어로 읽으려면 [`docs/README.md`](docs/README.md)의 문서 안내부터 보시면 됩니다.

## What runs today

- **Chat** is the general-user AI front door: conversations and Projects, plus utilities, calendar, automation, and a library, all inside the Chat product.
- **Claw** runs in the browser, and the PC connector/helper pair lets it run commands on the owner's own Windows PC and bring the results back (#9124).
- **One account** signs in across products; each product still owns its own roles, records, and authorization.
- **Operations** are covered by the portfolio console for the owner/operator, separate from the user-facing products.
- Shared platform packages provide the reusable AI core, control plane, auth verification, and conversation UI; model execution goes through B14.
- Dated documents are evidence, not current authority; the canonical registries and product READMEs below say what is current.

## Documentation entrypoints

Repository documentation is split between **current canonical authority** and historical/evidence documents. Start here:

- [`docs/README.md`](docs/README.md) — documentation map and authority rules
- [`docs/architecture/PADIEM_AI_VERTICAL_STACK.md`](docs/architecture/PADIEM_AI_VERTICAL_STACK.md) — platform architecture
- [`docs/internal-platform/INTERNAL_PLATFORM_REGISTRY.md`](docs/internal-platform/INTERNAL_PLATFORM_REGISTRY.md) — IP-CORE / IP-ENGINE / IP-CONTROL / IP-SIDECAR
- [`docs/product/AI_PRODUCT_CONSUMER_MATRIX.md`](docs/product/AI_PRODUCT_CONSUMER_MATRIX.md) — Chat, Claw, StoryMemory, Sidecar and other AI consumers
- [`docs/portfolio/BUSINESS_REGISTRY.md`](docs/portfolio/BUSINESS_REGISTRY.md) — sole Business-number authority

## Core thesis

The Lab focuses on volume, speed, concurrency, real-time reaction, personalization, and revenue evidence: produce at a scale human teams cannot economically sustain, react to events quickly, coordinate work in parallel, and measure user behavior, operating cost, and willingness to pay. Canonical intent is in `docs/portfolio/AI_REVENUE_LAB_OPERATING_INTENT.md`. More files, screens, agents, or deployments are not success by themselves; a Business advances when product, operating, user, and commercial evidence improve.

## Two registries: Businesses and Internal Platform

Businesses/products and shared platform infrastructure use different identifiers and must not be mixed. Business numbering authority is only `docs/portfolio/BUSINESS_REGISTRY.md`. Businesses own their product UX, product-local authorization, records, persistence, deployment lifecycle, and commercial evidence.

Shared infrastructure uses Internal Platform IDs:

```text
IP-CORE     = Padiem AI Core
IP-ENGINE   = Padiem AI Engine
IP-CONTROL  = Padiem Control Plane
IP-SIDECAR  = Padiem Embedded AI Runtime  [S2 source-present / non-production]
```

B14 Korean AI Platform remains **Business 14** and is the Provider/model execution authority; its Router is an internal B14 capability, not a separate Business or platform ID. Canonical composition is: product domain + UX → IP-ENGINE (cross-runtime service boundary) → IP-CORE (reusable AI semantics/contracts/runtime) → B14 (provider/model catalog, routing, credentials, execution) → Provider / Model, with IP-CONTROL owning cross-cutting identity, tenant, entitlement, usage, and audit contracts. Product code must not create a second generic AI policy engine or Provider/model router. IP-SIDECAR's S2 package provides no real Engine transport, Provider calls, or Production activation.

## Portfolio and identity

AI Revenue Lab is a portfolio of independently operated Businesses behind a shared portal identity (account, catalog, launcher), not one monolithic application. Shared authentication proves who signed in; each Business remains responsible for admission, internal identities, roles, records, databases, secrets, deletion, deployment, and evidence unless a separately accepted shared contract explicitly owns that concern. One account across products does not imply universal product access.

## Products today

### B62 · Padiem Chat

Chat owns the general chat surface: conversations, Projects, attachments, Saved Outputs, modes, utilities, calendar, automation, and library. Reusable execution/grounding/evidence semantics belong to Core; cross-runtime paths use Engine; Provider/model execution belongs to B14. See [`apps/padiem-chat/README.md`](apps/padiem-chat/README.md).

### B54 · Padiem Claw and the PC connector

Claw (`apps/korean-ai-code-agent/`) owns repository, task, run, and workspace product semantics in the browser. The PC connector program and its supervised local helper (`apps/claw-connect/`, see [`apps/claw-connect/README.md`](apps/claw-connect/README.md)) connect a user's Windows PC so commands can run there under the owner's account and results return through the same result path; the design umbrella is #9124. Generic Agent/Tool/Skill/approval/recovery semantics belong to Core, with Engine as the cross-runtime boundary and B14 as model execution authority.

### Other named products

B61 StoryMemory owns reader/domain semantics (canonical locators, reading progress, knowledge ceiling, annotations, spoiler behavior). B53 Padiem Sidecar is the commercial product; IP-SIDECAR is the separate reusable embedded runtime under `packages/padiem-embedded-runtime/` (S2 source, non-production). B14 owns the Provider/model registry, credentials, route validation, and upstream execution; see [`apps/korean-ai-platform/README.md`](apps/korean-ai-platform/README.md). The portfolio console (`apps/portfolio-console/`) is the private owner/operator control tower, not the user-facing portal; see [`apps/portfolio-console/README.md`](apps/portfolio-console/README.md).

## Repository model

Product/runtime workspaces live under `apps/`; shared packages live under `packages/` (`padiem-ai-core/`, `padiem-control-plane/`, `padiem-embedded-runtime/`, `padiem-auth-verify/`, `padiem-conversation-ui/`); canonical docs and evidence/history live under `docs/`; bounded review work may remain under `reference/`. `apps/padiem-ai-engine/` is IP-ENGINE despite living under `apps/`. Workspace existence alone creates no numbering, approval, authorization, or Production readiness. Some source-of-truth projects remain in external repositories and are tracked in `docs/portfolio/EXTERNAL_PORTFOLIO_PROJECTS.md` rather than recreated as placeholders.

## Deployment

Production deploys pin an exact main SHA and ship only what changed. The host procedure is `deploy/host-com2/deploy_from_main.sh` (see [`deploy/host-com2/README.md`](deploy/host-com2/README.md)): it refuses any SHA that is not current `origin/main`, plans by default, prints the changed paths, and deploys or skips each service from that diff. The Chat release command is `deploy/chat-release/release_chat.ps1` (see [`deploy/chat-release/README.md`](deploy/chat-release/README.md)): it fixes the SHA, runs the host deploy, publishes the front assets, verifies the result, and rolls back to the recorded version on failure. Direct/manual deployment, DNS changes, credential mutation, and rollback require the applicable release policy and explicit authority; see `docs/operations/DIRECT_PRODUCTION_DEPLOYMENT_AND_ROLLBACK_POLICY.md`.

## CI and tests

On Chat app changes, the full B62 Chat pytest suite runs as four shards split by measured time that together cover every test file exactly once (`.github/workflows/b62-padiem-chat-ci.yml`, `.github/scripts/b62_chat_pytest_shards.py`). Browser tests run nightly over the whole browser-test set in four shards and in observation mode after each relevant main push (`.github/workflows/b62-chat-browser-nightly.yml`), and a nightly workflow runs each app suite against latest main (`.github/workflows/nightly-main-full-suite.yml`). Structural guards — the structure ratchet, test/source file-size caps, and the tier-limit guard (`.github/workflows/tier-limit-guard.yml`) — fail closed when numbers grow instead of shrinking.

## Working rules

- CSS ships through component and theme sheets with tokens only: no override stacking and no `!important` outside the single documented accessibility exception; see [`docs/operations/CHAT_CSS_STRUCTURE.md`](docs/operations/CHAT_CSS_STRUCTURE.md).
- Ratchet, file-cap, and tier-limit numbers are alarms, not budgets to raise: new work goes in new modules/files, and expectations are not lowered to pass. See [`docs/operations/AI_DEVELOPMENT_OPERATING_POLICY.md`](docs/operations/AI_DEVELOPMENT_OPERATING_POLICY.md) and [`docs/operations/TEST_SCOPE_AND_DELIVERY_POLICY.md`](docs/operations/TEST_SCOPE_AND_DELIVERY_POLICY.md).
- Record the evidence subset that applies (base/head SHA, changed files, acceptance criteria, CI status) before implementation, review, and merge. CI proves only what it actually executes; an accessible URL or HTTP 200 does not prove the intended reviewed revision.

## Source readiness is not Production activation

```text
SOURCE_PRESENT != CONTRACT_AVAILABLE != BINDING_CONFIGURED
!= PROVIDER_READY != DEPLOYED != PRODUCTION_ACCEPTED
```

A class, route, manifest entry, UI control, or passing unit test does not by itself prove a live Provider, secret, database, connector, or Production binding.

The goal is not to prove that one model is best. The goal is to determine whether AI-native production can create products and economics that would not be viable with conventional human production alone.
