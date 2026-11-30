# Reviewer reliability implementation plan

> Execute with subagent-driven development. The user approved all five roadmap steps and end-to-end shipping in the conversation.

**Goal:** Make reviews visible, timely, requestable, evidence-aware, and complete for stacks and bounded large diffs.

**Architecture:** Five dependency-free Node modules with focused tests, wired into the existing reviewer service by the parent. Existing root orchestrator and unprivileged CLI separation remain intact.

**Tech stack:** Node standard library, GitHub App REST/GraphQL, existing Python deployment.

**Spec:** The user-approved five-step roadmap in this conversation; requirements are recorded below.

## Constraints

- Preserve HMAC verification, App key isolation, subscription-only providers, builder independence and no execution of PR code.
- Merge only default-branch PRs under existing exact-head/base, CI and hold checks. Stacked reviews never grant automatic merging.
- Treat comments and check outputs as untrusted evidence; default-branch policy remains authoritative.
- Never approve incomplete diff coverage. Bound prompts, groups, retries, queues and concurrency.
- Preserve user changes in the separate ${HOME}/Projects/os checkout.

## Tasks and gates

- [x] Visibility: allowlisted structured lifecycle logs, queued/waiting/excluded states, backlog age. Test secret suppression and non-passing skipped checks.
- [x] Scheduling: bounded fair per-PR workers, coalescing and durable restart recovery, provider limiter. Test blocked-worker fairness, dedupe and restart.
- [x] Requests/retries: writer-authorized /review, durable dedupe, same-head rerun, prompt movement retries, categorized provider backoff. Test hostile/replayed requests.
- [x] Evidence/findings: bounded CI/discussion evidence, stable IDs and resolution states; factual blocking criteria. Test injection and legacy compatibility.
- [x] Stacks/large diffs: separate review/merge eligibility and trusted policy source; bounded groups and final synthesis. Test incomplete coverage cannot pass.
- [ ] Integration: wire helpers, deploy all runtime modules, include all tests in CI. Run existing and new reviewer tests, deployment tests and repository checks.
- [ ] Independent review: inspect combined diff for regressions, authorization, stale-head races and merge bypasses; resolve substantive findings.
- [ ] Ship: PR with tests and rollback plan, checks/review, merge, deployment, hashes/logs and live check verification.

## Ownership and rulings

Agents own new modules/tests/docs only; parent owns reviewer.mjs, deployment and existing tests. This avoids shared-file conflicts after isolated T3 launches were rejected because the conversation belongs to scratch. Parent integration checkout is a fresh clone on feat/reviewer-roadmap. Baseline 104 reviewer tests pass.
