# Local Superpowers review implementation plan

> For implementation use Superpowers executing-plans for native execution or subagent-driven-development for delegated execution.

**Goal** Gate each managed push on an independent local Superpowers review and keep automatic merge after deterministic CI passes.

**Architecture** Extend the installed requesting-code-review workflow with one NixKit skill containing its Git hook and local receipt handling. Use the installed harnesses for inference, credentials and fallback. Retire the hosted integration only after the replacement works on the developer Mac and the T3 push host.

**Stack** Git, Node.js, existing subscribed harnesses, GitHub rulesets and Actions.

**Spec** [Approved cutover design](../specs/2026-12-04-local-review-design.md)

## Constraints and review focus

No new service, engine, policy grader or independent provider scheduler. Tests exercise provider aliases, implementation provenance across sessions, moved bases, multiple outgoing refs, and existing hooks in linked worktrees. Keep provider calls out of CI. Local hooks govern cooperating managed clients. CI is the server-side merge gate.

## 1. Establish local identity and review evidence in NixKit

- [ ] In a disposable repo, demonstrate a harness-produced implementation record linking model, session, checkout and committed change. Check a second session and a squash. A thread's selected model or user-entered claim alone is insufficient. If no existing mechanism supplies provenance, test capturing authenticated harness metadata at the normal commit boundary before adopting it. Unknown provenance blocks.
- [ ] Add a failing test in tests/pre-push-review.test.mjs for unknown, aliased, multiple and identical implementation/reviewer models. Check an unavailable preferred provider falls back to a different eligible model. Run node --test tests/pre-push-review.test.mjs before and after implementation.
- [ ] In skills/pre-push-review/ use the installed upstream review template and a fresh restricted harness invocation. Select actual completing reviewer identity from the assistant response metadata. Verify a complete passing assessment before writing a private receipt via atomic rename. A failed attempt returns upstream feedback. Do not store prompts or full transcripts in receipts.
- [ ] Exercise a real subscribed model with an immutable Git diff and requirements, disconnected from development history, project settings, MCP and secret files. Test a sentinel outside the checkout and an attempted write. Verify the existing harness fallback on each supported push host. Commit only mechanisms proven by these checks.

## 2. Enforce outgoing ranges through Git

- [ ] Test actual pushes into a temporary bare repository from a linked worktree. Cover first push, unchanged reviewed range, amended change, changed target, stacked branch, multiple refs, force push, unsupported ref and concurrent receipt writes. Assert remote object IDs after allowed and blocked pushes and invocation counts for cache reuse.
- [ ] Install a pre-push entry point from the single local skill. Resolve and validate Git's stdin ref updates; use immutable target and outgoing object IDs and bind approvals to repository, destination, upstream review identity, models and range. Preserve existing hook stdin, arguments and failure behavior. Fail closed on ambiguous targets or unavailable reviewers.
- [ ] Register the local skill in sources.json and the existing installer tests. Exercise install, repeat installation and removal in a disposable prefix. Update NixKit agent guidance and shared rules to refer to upstream independent review. Run NixKit's existing Node, Python and shell checks; commit and obtain independent review.
- [ ] Run an end-to-end push on the Mac and inside the T3 development container. Verify review, reuse, invalidation, rejection, remediation and denied push when no eligible model exists. Record sanitized results for both hosts.

## 3. Switch PR ownership and retire the hosted implementation

- [ ] Inventory installed repos, default branches, expected checks, draft/hold behavior and settings with GitHub APIs. Verify CI runs on every PR class before requiring checks. Address missing PR workflows or path filters that leave checks pending. Confirm native auto-merge on public repos and checked-head merge by the owning agent on private repos.
- [ ] Update skills/t3-delegate/SKILL.md and its tests, replacing App check polling with local review evidence and deterministic checks. Remove reviewer-specific consumers, tests and deployment configuration from deploy/reviewer/, deploy/compose.yaml and scripts/deploy-os.py. Audit other matches by ownership. Run the repository's CI commands plus configuration validation. Open reviewed PRs with rollout order in the descriptions.
- [ ] Roll out to managed clones and prove a normal PR merges automatically after green CI; verify a red check, draft or hold prevents merge. Remove only the required check bound to App 5908700. Compare before/after rules, existing open PR state and CI check identities. Preserve the dedicated integration until the replacement gates have been verified.
- [ ] Remove the dedicated container, network, App webhook/socket/Funnel mapping and reviewer-specific key material. Uninstall and delete the GitHub App. Verify live absence, health of shared services/routes, and a second ordinary CI-gated merge after removal. Report any operator-only deletion with its exact remaining resource.
