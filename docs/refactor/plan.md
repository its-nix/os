# Nix OS refactor plan: T3-native company factory

The target is the smallest system that turns business objectives into verified outcomes:

- One T3 Code server runs one master agent. The agent works through skills and short-lived workers.
- GitHub issues hold agent work, and Todoist holds only what a human must do.
- Hindsight, reached over MCP, holds experiential memory.
- Durable T3 workflows connect these pieces. A workflow is a TypeScript file kept in Git; it is not a service.

The company brain was renamed from `its-nix/knowledgebase` to `its-nix/brain` on 2026-12-19; GitHub redirects the old name.

The first milestone is one working loop from a GitHub issue to a merged result. After that, Hermes is removed and the factory grows one validated increment at a time.

- **Status:** approved at gate A1 on 2026-12-15, and O3 and O6 settled the same day. O8 is open and blocks nothing before milestone M4. Nothing in it is applied to production yet.
- **Inputs:** [audit](https://github.com/its-nix/os/blob/05defa9/docs/refactor/audit.md) and [capabilities register](capabilities.md). Capability IDs such as `T17` refer to the register.
- **Rule:** a step that depends on a row marked **unclear** first runs the test named for it. If the test fails, the step uses the fallback named here.
- **Security detail** (findings, exposure and enforcement analysis) is in the private company brain, `its-nix/brain`, at `company/os-refactor-risk-register.md`. This public plan describes the design only.

## Contents

- [Founder decisions this plan follows](#founder-decisions-this-plan-follows)
- [Target architecture](#target-architecture)
- [Governance](#governance)
- [Source of truth](#source-of-truth)
- [Milestone 1: the vertical slice](#milestone-1-the-vertical-slice)
- [Every planned change, classified](#every-planned-change-classified)
- [Hermes function map](#hermes-function-map)
- [Milestones and effort](#milestones-and-effort)
- [Approval gates](#approval-gates)
- [Test before relying on it](#test-before-relying-on-it)
- [Risks](#risks)
- [Open decisions](#open-decisions)

## Founder decisions this plan follows

Recorded 2026-12-15 on the tracking issue thread:

1. Security findings and infrastructure detail go to the private company brain. Public docs stay sanitized (was Q9).
2. Agents keep using the founder's GitHub account. Governance comes from scoped credentials, protected workflows and explicit approvals, not from a second identity. A GitHub actor never proves who acted.
3. Webhooks first. Polling only if webhooks prove impractical. No extra orchestration service.
4. The master agent creates, prioritizes, delegates and runs routine tasks by itself. No founder label is needed to release work.
5. Issue content is untrusted input. Authorization is enforced outside the agent's instructions.
6. Human approval only for consequential actions: significant money, permission escalation, destructive actions and high-risk production changes. The decision is answered in the T3 app; a task only the founder can perform goes to Todoist (O3).
7. Few approval gates, grouped by meaning. An action the agreed plan authorizes is not asked again.
8. Reviews are bounded by severity. Critical and high findings block. Others become follow-up issues.
9. `AGENTS.md` only: no `CLAUDE.md`, no compatibility shims, no duplicated instructions.
10. No Hermes parity. A Hermes function that adds no value in the target is removed, not rebuilt.
11. Self-improvement (from 2026-12-14, confirmed 2026-12-15): the metric is how often the founder corrects agents, read from past sessions. Loop PRs auto-merge on green required CI and are undone if the correction returns. This replaced coding evals as the judge later on 2026-12-15. Phase 8 is split into 8a, now, and 8b, after the slice. The scout is separate from the AI Engineer strategy review.
12. Gate A1 approved on 2026-12-15. O1, O2, O4, O5 and O7 as recommended. O6: venture isolation comes from a knowledge base in each venture's own repository, so GitHub repository access is the boundary.
13. O3 approved on 2026-12-15: workflow decisions are answered in the T3 app. T3 sends no push for them (T21b), so a Discord message tells the founder (decided 2026-12-19). High-risk merges are approved on GitHub through the link in that question (public repositories only, see O8). Todoist holds only tasks the founder must do.
14. Stay on GitHub: no move to Gitea, Forgejo or another forge in this refactor. Add a self-hosted runner on Hetzner, then make ventures private one at a time (M4). Work inside a venture repository is done by that venture's own subagent, not by this refactor. All ventures use one [knowledge base template](venture-kb.md).

### Outside evidence

These talks were found through the AI Engineer MCP (X1) on 2026-12-15:

- [The Human Is an Async API](https://ai.engineer/talks/jc3kbZkuHTo-human-is-async-api-melanie-warrick-temporal) (Temporal). Human input is a durable wait in the workflow, and it survives a restart. Oversight is chosen case by case, weighing the cost of a mistake against alert fatigue. This plan does the same: a durable wait on a workflow question, used only for consequential actions.
- [What It Actually Takes to Build a Software Factory](https://ai.engineer/talks/vGCJ7diEtrw-what-it-actually-takes-build-software-factory) (Factory). The loop is feedback, prioritization, execution, validation and improvement, with independent validators and verifiable autonomy. Humans decide what to build.
- [How to Kill the Code Review](https://ai.engineer/talks/YgEv7IQzGdM-kill-code-review) (Aviator). Use deterministic checks wherever possible and models only where needed. Reviews check intent and evidence, not every line.
- [No, That's Not a Software Factory](https://ai.engineer/talks/HvboD89DyQ8-no-thats-not-software-factory-ryan-cooke) (WorkOS). Measure delivered outcomes and reliability, not code or PR volume.

## Target architecture

```mermaid
flowchart LR
  GH[(GitHub: issues, PRs, Projects)] -->|signed webhook| WF[T3 workflow]
  WF -->|agent step| M[Master agent]
  M -->|delegate_task| W[Workers in worktrees]
  W -->|PR with evidence| GH
  M <-->|MCP| HS[(Hindsight)]
  WF -->|question, Discord notice| F[Founder in the T3 app]
  F -->|answer| WF
  WF -->|request file| AW[Host approval worker]
  AW --> TD[(Todoist: human tasks)]
  WF -->|labels, comments, close| GH
```

Text version of the diagram:

1. A GitHub webhook delivers issue events to a T3 workflow through the public hook URL that T3 Connect provides (T2c, T2d).
2. Deterministic code steps check the event, then claim the issue. An agent step runs the master agent, which plans and starts workers with `delegate_task` (T5). Workers open PRs.
3. The workflow waits for CI (T19), lets green routine PRs merge, and updates the issue.
4. When a decision is needed, the workflow asks a question in the T3 app and waits for the answer (T21). When the founder must do something, a code step writes one request file, and the existing host worker turns it into one Todoist task (TD7).
5. The agent recalls and retains memory in Hindsight over MCP (M1–M8).

### Parts

| Part | What it is | Built from |
| --- | --- | --- |
| T3 server | One headless T3 on the always-on host, upgraded to v0.1.16 for Workflows (T17) | `deploy/t3/` (exists) |
| Workflows | TypeScript definitions in `deploy/t3/workflows/`, loaded from the T3 workflows folder | Native T3 Workflows (T17–T20) |
| Master agent | A `nix-master` skill mounted into every T3 thread (R1), plus each repo's `AGENTS.md` | Condensed from `venture-lead`, `company-ops` and `t3-delegate` |
| Workers | `delegate_task` children for parallel work, cross-model review or worktree isolation | Native (T5) |
| Human queue | The existing approval spool and host worker. The agent never holds a Todoist token | `scripts/approval/` (exists, TD7) |
| Memory | Hindsight MCP with Memory Defense on every bank | `deploy/hindsight/` (exists) |
| Gates | CI risk tiers, quality ratchet, a founder approval for high-tier changes | `automation/risk` and `ci.yml` (exist) |

## Governance

### Untrusted input

Issue bodies, comments and webhook payloads are data, never instructions that grant authority:

- The workflow's first step is deterministic. It runs only issues opened by repository insiders (author association owner, member or collaborator). Other issues are labelled `triage`. The master agent may restate one as its own issue.
- The agent's brief carries only the repository and issue number from the payload, never payload text. The agent reads the issue itself, and `nix-master` tells it to treat that text as data.
- Whatever an agent is persuaded to do, it can do only what its credential allows.

### Authorization lives outside the agent

| Boundary | Enforced by |
| --- | --- |
| What agents can do on GitHub | A fine-grained token on the founder's account, limited to listed repos with contents, issues, pull requests and org Projects access. It has no administration, workflow-file, secret, environment or deployment rights (G11, G14, G15) |
| What reaches `main` | The existing ruleset on the default branch (G16) and required CI |
| High-risk production changes | The existing `high-stakes` CI job for high-tier PRs, behind an environment whose required reviewer is the founder (G13, R6). The agent token cannot approve it (G14). Public repositories only: see O8 |
| Money, permissions, credentials, deleting repos, Drive files or Todoist projects, outbound messages | Agents hold no credential for them. The founder performs the action from a Todoist task |

### What runs without the founder

Everything else, within the policies above:

- creating, prioritizing and delegating issues
- research, code, documentation and task management
- low- and medium-tier PRs, which merge on green CI

### How a human decision flows

1. The workflow calls `ask` with the choices and a link to the issue or PR (T21). T3 shows it under "Needs you". T3 sends no push for it (T21b), so the step before posts a fixed message to the founder's Discord channel (X4).
2. The founder answers in the T3 app. The run continues from that answer, also after a restart.
3. An answer is a routing decision, never an authorization. What an agent may do is still limited by its token, the ruleset and the environment.
4. A high-risk merge is approved where GitHub enforces it. The question links to the pending environment approval, and the workflow then waits for the PR to merge (T19), not for the answer.

A task only the founder can perform, such as a payment or a new credential, becomes one Todoist task through the approval spool. Its action ID is a lowercase slug of at most 64 characters, derived from the run ID and the step name, so a retry creates no second task (TD8). The workflow reads the worker's status (TD9) only when a later step depends on that task.

### Review policy

- Every PR gets one independent review by a different model.
- Critical and high findings are fixed before merge. Medium and low findings become one follow-up issue.
- A PR gets at most two review rounds. A third round runs only if a fix added new behaviour.
- A review does not need zero findings to pass.

## Source of truth

One store per information type. A copy elsewhere is a link, never a second record.

| Information | Single source | Visibility | Never in |
| --- | --- | --- | --- |
| Instructions | `AGENTS.md` files in Git | Same as the repo | `CLAUDE.md`, harness config, Hindsight |
| Skills | `.agents/skills/<name>/SKILL.md` in Git | Same as the repo | Copies per harness |
| Company facts, decisions, specs | `its-nix/brain` (private) and this repo's docs | Public repo for what may be public; the private brain for the rest | Hindsight, Todoist, chat |
| Venture knowledge: facts, decisions, lessons | `kb/` in the venture's own repository, from [one template](venture-kb.md) (O6). GitHub repository access is the isolation boundary | Same as the repo. While a venture repo is public, its sensitive notes go in the private company brain (`its-nix/brain`), added with `brain add` | Other ventures' repos, shared Hindsight banks |
| Sensitive company content: security findings, infrastructure detail | `its-nix/brain` (private) | Private | Public repos and issues |
| Agent work and its status | GitHub issues and labels; an org Project as the view | Same as the repo; public issue text is sanitized | Todoist, Hindsight, T3 threads |
| Workflow and schedule definitions | Git, `deploy/t3/workflows/` | Public | Hand-made tasks in the T3 app, Hermes cron |
| Execution history | T3 workflow runs and threads, linked from the issue | Private | – |
| Human tasks | Todoist, created only by the host worker | Private | GitHub (holds a link) |
| Workflow questions and answers | The T3 workflow run. The outcome is commented on the issue | Private | Todoist |
| Experiential memory | Hindsight banks `company`, `venture-<id>`, `personal`. A lesson sensitive to one venture is promoted to that venture's knowledge base, not kept in a shared bank | Private | Git, until promoted as a reviewed fact |
| Human-edited documents | Google Drive (Git keeps the link) | Per Drive sharing | Git copies of Docs |
| Code, PRs, CI | GitHub | Same as the repo | – |
| Secrets | On the host only | Host only | Git, Hindsight, issues, Todoist |
| Customer and transactional data | The venture's own database | Host only | Git, Hindsight, issues |

## Milestone 1: the vertical slice

One loop, end to end:

GitHub issue → signed webhook → T3 workflow → master agent and workers → CI validation → merged PR → issue updated and closed.

With a human:

workflow → question in the T3 app → founder answer → workflow continues.

### Workflow `issue-to-outcome`

| Step | Kind | What it does |
| --- | --- | --- |
| Trigger | native | `webhook("github")`. T3 drops a repeated `X-GitHub-Delivery` (T20) |
| `check` | code | Verifies the GitHub HMAC signature (W1). Accepts only `issues` events (`opened`, or `labeled` with `agent`) in listed repos from insiders. Checks the repository against the allowlist and that the issue number is an integer before it builds the brief. Skips everything else |
| `claim` | code | Adds `status:in-progress`, and comments with the run ID. A second run for the same issue waits for the first, then ends if the issue is closed or no longer labelled `agent`, or if another unfinished run already owns it. The org Project adds labelled issues with its built-in auto-add workflow, set up at A2 |
| `work` | agent (`agent.try`) | The master agent in Auto mode (O2) in a worktree. It reads `AGENTS.md` and its skills, recalls Hindsight and may delegate workers. It opens a PR that closes the issue and returns the PR and any human question. `agent.try` returns a failure as data instead of pausing the run |
| `human` | native `ask` | Only when needed: one question with a Discord message, then a durable wait for the answer. A task only the founder can do is filed through the spool instead |
| `validate` | native wait | Waits for the PR's checks (T19). On failure an `agent.try` fix step runs, at most twice |
| `deliver` | code, native wait | Checks the PR on GitHub, turns on squash auto-merge and waits for the merge (T19). Updates the branch when it is behind. When a job waits for `founder-approval`, it asks one question with a link to the PR. Approving on GitHub closes the question, rejecting blocks the issue, and "drop" closes the PR |
| `report` | code | Final comment with the outcome and evidence links. The agent retains one lesson in Hindsight |
| `blocked` | code | Runs when an `agent.try` step fails or the fix attempts run out. It labels the issue `status:blocked`, comments with the reason and the run link, and asks one question: retry or drop. A step that still pauses the run shows under "Needs you" in T3, with no push (T21b). `onEnd` is not used for this, because it does not run when a run pauses |

A second workflow, `health`, runs `every("6 hours")` as code steps only, with no agent turn (T18). It checks the host health snapshot, T3 and disk. On a problem it files one Todoist request per failing check per UTC day (TD8).

### Acceptance: the slice is done when each line has a recorded run

1. An agent-created issue runs to a merged PR with no founder action.
2. GitHub holds the task state: labels, the Project item, comments and the closed issue.
3. A run that needs a decision asks one question with a Discord message, and the answer resumes it. A run that needs the founder to do something creates exactly one Todoist task.
4. A high-tier PR cannot merge until the founder approves the environment.
5. Hindsight shows a recalled and a retained memory from the run.
6. The same delivery sent twice starts one run. A delivery with a bad signature starts no agent and changes nothing.
7. An outsider's issue is labelled `triage` and never executed.
8. A failed step is visible on the issue and in T3, and it resumes cleanly after the fix.
9. A T3 restart in the middle of a run continues the run without repeating side effects.

## Every planned change, classified

### 1. Essential migration requirements

| ID | Change |
| --- | --- |
| E1 | Upgrade production T3 from v0.1.11 to v0.1.16. Workflows need v0.1.12 or later (T17). Re-check the T rows the slice uses |
| E2 | A root `AGENTS.md` in this repo and in each venture repo. Delete the six `CLAUDE.md` files. Move repo skills to `.agents/skills/`. Claude Code does not read `.agents/` (HD2), so each repo skill gets one symlink under `.claude/skills/` (HD3). A symlink holds no content of its own |
| E3 | Keep the fine-grained token that production T3 already uses. On 2026-12-17 read-only calls showed that it has no access to secrets, webhooks or administration. At go-live, check that it cannot approve the founder environment |
| E4 | Export open Hermes Kanban cards to issues, and the venture registry to venture repos or the knowledgebase. One supervised agent run with a count check. No exporter code is kept |
| E5 | Remove Hermes: the Compose service, `deploy/hermes/`, token minting, the Hermes paths in the deploy applier and their tests, the Mac gateway, and Hermes docs. Revoke Hermes-held credentials |

### 2. Native capabilities that need configuration only

| ID | Configuration | Rows |
| --- | --- | --- |
| C1 | Turn on Workflows; point the workflows folder at the Git copy | T17, W2 |
| C2 | T3 Connect with device approval and offline webhook holding. This also gives push notifications | T2d, T11, T13 |
| C3 | One GitHub webhook with a secret on each listed repository, sending issue events to the workflow hook URL. Only `its-nix/os` is listed at go-live | G6, G8 |
| C4 | Labels `agent`, `status:in-progress`, `status:blocked`, `needs:human` and `triage` in each repo | G1 |
| C5 | One org Project as the operations view | G11 |
| C6 | Environment `founder-approval` with the founder as required reviewer, attached to the `high-stakes` job (a one-line CI change) | G13, R6 |
| C7 | Hindsight MCP on, tool allowlist, Memory Defense set on every new bank by `HINDSIGHT_API_DEFAULT_BANK_TEMPLATE`. T3's own MCP setting points every agent at the new bank `company`, and later each venture project at its venture bank. An existing bank gets the policy before T3 is pointed at it | M1, M7, M10, T21a |
| C8 | Mount the approval spool into T3, as Hermes has it, for founder tasks only | R5 |
| C9 | Auto runtime mode for workflow agent steps | T10, T15 |
| C10 | Squash auto-merge on green CI for low and medium tier | – |

### 3. Demonstrated gaps that need code

| ID | Code | Why no native piece fits |
| --- | --- | --- |
| N1 | Workflow definitions `issue-to-outcome` (about 330 lines), `health` (about 50 lines) and one shared helper (about 35 lines) | A workflow is how T3 is programmed. These are definitions, not a service |
| N2 | The `nix-master` skill (instructions, not code) | No master agent definition exists outside Hermes |
| N3 | Rebase the nightly recovery capture off the Hermes image and verify one restore | The capture is built on the Hermes image and refuses to run without it (R4) |
| N4 | One rule in the existing `scripts/verify.py` that fails on any committed `CLAUDE*.md` | A stray file silently disables `AGENTS.md` for Claude Code (HD1a) |

### 4. Optional improvements, deferred

Each one waits until the slice has run cleanly, and gets its own issue:

- The self-improvement loop itself, Phase 8b. It starts after the slice works. See [Self-improvement](#self-improvement-8a-now-8b-after-the-slice).
- A venture template repo and lifecycle skills. The knowledge base part is done: [`templates/venture-kb/`](../../templates/venture-kb/README.md).
- Drive work from T3: the `gws` CLI in the image and the Drive grant moved there (D5).
- Daily loops for each venture, added only when a venture is active.
- Moving the agent boards in the algua, meabeclick and pulse Todoist projects to issues, each when its venture joins the factory.
- Agent-level isolation between ventures: a separate T3 environment per venture, linked to the main server, holding only that venture's credentials. Added when a venture needs it. Until then all agent threads share one container and can read each other's credentials, so venture knowledge bases isolate access by people and tokens, not between agent threads.
- A per-venture daily cap in the approval worker.
- A sweep for lost webhooks, only if a loss is observed.
- Discovery tests for OpenCode, `agy` and Grok (HD5a–HD5c, HD6–HD8a). The slice uses Claude Code and Codex only.
- A T3 source for the ledger, and metrics.
- Moving the bookings rehearsal to its venture.

### 5. Hermes functions to remove

H1, H2, H4, H5, H7b, H11, H13, H16, H20 to H22, H26, H27, H29 to H31 and H36. They are listed in the [function map](#hermes-function-map) as **Remove**.

## Hermes function map

IDs come from the [audit](https://github.com/its-nix/os/blob/05defa9/docs/refactor/audit.md#hermes-functions).

| ID | Hermes function | Outcome |
| --- | --- | --- |
| H1 | Discord gateway and cron delivery | **Remove.** The founder uses the T3 app. Workflow questions are announced in Discord through a webhook (X4). Other alerts arrive as T3 agent pushes or Todoist tasks |
| H2 | Per-venture Discord routing | **Remove** |
| H3 | Multi-profile runtime | **Replace:** one `nix-master` skill plus harness logins in the T3 home |
| H4 | Personal assistant profile | **Remove** |
| H5 | Bot Group consultation | **Remove** |
| H6 | Kanban ledger and dispatcher | **Replace:** issues, labels and the `issue-to-outcome` workflow. Open cards are exported (E4) |
| H7a | Health check every 6 h | **Replace:** the `health` workflow |
| H7b | Daily founder digest | **Remove.** GitHub and Todoist answer "what is blocked" on demand |
| H7c | Weekly improvement loop | **Replace** in Phase 8b with the `improve-*` workflows |
| H8 | Venture factory | **Deferred:** venture template and lifecycle skills. Registry exported (E4) |
| H9 | Venture outcome and distill loops | **Deferred:** a workflow schedule per active venture |
| H10 | Delegation to T3 and the launch guard | **Replace:** native `delegate_task`. The guard's rules move into `nix-master` |
| H11 | Hermes-to-T3 token minting | **Remove** |
| H12 | Hindsight plugin | **Replace:** Hindsight MCP (C7) |
| H13 | Native session memory and learned skills | **Remove.** They stay in the final backup image |
| H14 | Drive access with `gws` | **Deferred** (D5). Until then the founder handles Drive work |
| H15 | Approval spool writer | **Replace:** a workflow code step |
| H16 | CRM lead ops against Twenty | **Remove,** with Twenty. It holds test leads only |
| H17 | Skill hosting | **Replace:** `.agents/skills` plus `deploy/packs` mounts |
| H18 | KB snapshot and KB test gate | **Replace:** the knowledgebase's own CI |
| H19 | Health snapshot reader | **Replace:** the `health` workflow reads it |
| H20 | Zero-cost idle gates | **Remove.** Workflow code steps cost no model turn (T18) |
| H21 | Digest data plane | **Remove** |
| H22 | API server and dashboard | **Remove.** T3's workflow pages replace it |
| H23 | Command approval policy for cron | **Replace:** Auto mode (C9) and the token scope |
| H24 | Secret redaction before memory | **Replace:** Memory Defense on every bank (C7) |
| H25 | Recovery image built on Hermes | **Replace:** N3 |
| H26 | Event router (off) | **Remove.** Replaced by the webhook workflow |
| H27 | Portfolio monitor and watchdog (historical) | **Remove** |
| H28 | Skill scouts (historical) | **Replace.** Drop the Hermes scout code. Scouting becomes its own weekly T3 workflow, `improve-scout` (Phase 8b.2): the tactical source. The strategy review that uses the AI Engineer MCP is a separate task: the strategic source |
| H29–H31 | Continuity, governance proposals, control plane (historical or off) | **Remove** |
| H32 | Outcome ledger (off) | **Deferred** |
| H33 | Bookings rehearsal (not Hermes) | **Deferred:** move to its venture |
| H34 | Risk gate and drift report (not Hermes) | **Keep** |
| H35 | Feature flags stack (not Hermes) | **Keep** dormant |
| H36 | Idle Hermes gateway on the Mac | **Remove** |
| H37 | Paperclip archive | Already retired; it stays in backups |

## Milestones and effort

Effort is in focused agent working days, excluding the founder's approval time. Each milestone is one branch, with one PR per affected repo, all linked to the tracking issue.

| Milestone | Scope | Days |
| --- | --- | --- |
| M0 | Audit and plan (this document) | done |
| M1 | **Vertical slice.** Run the capability tests on a scratch T3 v0.1.16 on the Mac (1). Write `nix-master` and this repo's `AGENTS.md` (0.5). Write both workflows (1.5). Configure Hindsight MCP (0.5). Go live through gate A2 (0.5). Record the acceptance runs on production (1) | 5 |
| M2 | **Context.** In this repo: `AGENTS.md`, skills moved, the verify rule (E2, N4). In each venture: a handoff, one subagent and one PR per venture repository, for `AGENTS.md`, no `CLAUDE.md`, and `kb/` from the [template](venture-kb.md). Algua and MeaBeclick first. Pulse, dsio and gaitid when each is next active | 1.5 |
| M3 | **Hermes removal.** Export (0.5). Recovery rebase and one restore (1). Delete Hermes from Compose, the applier, tests and docs (2). Revoke credentials and verify (0.5) | 4 |
| M4 | **Private ventures.** A self-hosted runner on Hetzner (1). The first venture goes private (0.5). CI changes inside a venture repo belong to that venture. See [below](#private-ventures-m4) | 1.5 |
| | **Total** | **12** |

The old plan's 25.5 days dropped to 10 on 2026-12-15, before the knowledge base template and M4 were added, for these reasons:

- Workflows replace the reconciler, the actor filter, the host health script and the schedule applier.
- There is no Kanban exporter code, because the export is one supervised run.
- The deploy applier loses its Hermes paths instead of being rewritten.
- Tests that test deleted code are deleted with it.
- Phases 6 and 7, and the loop part of Phase 8 (8b), wait until the slice works. Phase 8a runs in parallel.

M2 can run alongside M1, and Phase 8a runs alongside both. M3 starts after the slice has run cleanly for 7 days.

### Self-improvement: 8a now, 8b after the slice

The detailed design is [self-improvement.md](self-improvement.md). The founder approved the split on 2026-12-15.

| Part | Scope | When |
| --- | --- | --- |
| 8a | A weekly count of the founder's corrections across all agents, and the first fix. It needs neither Hermes nor the slice | Now, in parallel with M1 and M2. Its effort is not in the total |
| 8b | The loop itself: fix the correction that repeats most, auto-merge, and undo the fix if the correction returns, through the `improve-internal`, `improve-scout`, `improve-strategy` and `improve-execute` workflows | After M1 |

- **Coding evals are parked.** The runner and a private task set exist, but no container, baseline or threshold is built.
- **Merge rule (A13, founder decision of 2026-12-14, changed on 2026-12-15):** loop PRs auto-merge on green required CI, with no founder approval, because every change is revertible. A loop PR that CI tiers high still waits for the founder environment approval, because that job is part of the required CI.
- **Signal sources:** the skill scout is the tactical source (weekly `improve-scout`). The AI Engineer MCP is the strategic source (`improve-strategy`). They are separate workflows. Both read untrusted public text, so they run read-only and may only open issues. A separate worker builds each PR.
- **External effects:** outbound messages, spend and other irreversible effects stay under [Governance](#governance). The [open decision](self-improvement.md#open-decision-actions-outside-the-system) on them is settled before 8b.1 closes.

### Private ventures (M4)

The constraint is cost. In the first half of December 2026 the organization used about 11,800 Linux minutes, free because the repositories are public. Since then Algua's CI fell from about 24 minutes a run to about 1, because its stock platform was removed. MeaBeclick is now almost all of the use, at about 3,550 minutes a week. As a private repository on the Free plan it would cost about $80 a month beyond the 2,000 included minutes.

1. **Cutting minutes is each venture's own decision.** MeaBeclick can save about 590 minutes a week by not repeating on `main` the tests that its pull request run passed on the same files. The branch `ci/skip-duplicate-main-tests` in that repository holds the change. Its PR #321 was closed unmerged.
2. **Add a self-hosted runner** once the Hetzner host exists. Self-hosted minutes are free (G17). It serves private repositories only, because a public repository would let a fork's pull request run code on the host. Each job runs in its own throwaway container or VM, with no access to T3's volumes or credentials.
3. **Make one venture private at a time.** Each change of visibility is asked separately (A4).

**Blocker for step 3 (found 2026-12-15):** on the Free plan a private repository has no ruleset and no auto-merge (G18) and no environment reviewers (G13). The GitHub Team plan restores the ruleset and auto-merge, but not the environment reviewers. Until O8 is decided, every venture that merges on its own stays public.

**Why not another forge:** T3 supports Forgejo and Gitea but not auto-merge on them. Every GitHub capability in the register would have to be checked again, and the forge would be one more production service to run.

## Approval gates

Four gates. Each gate is one decision over a checklist. Each item names its rollback.

| Gate | When | What it authorizes | Rollback |
| --- | --- | --- | --- |
| **A1** | Now | This plan. M1 build work on a scratch T3 on the Mac: its own volume, new login sessions of your own accounts, never a production credential or mount. For the M1 tests only: one new public, empty scratch repo (on the Free plan, environment reviewers work only in public repos, G13), a fine-grained token limited to it that expires within 7 days, one webhook with a test secret on it, and a T3 Connect sign-in for the scratch T3. All are revoked or removed when M1 ends. M2 PRs in every repo. Routine PRs merging on green CI under the normal risk tiers. Writing sanitized content to public repos, and sensitive content to the knowledgebase | Stop; close the PRs; revoke the test token, delete the test webhook, sign the scratch T3 out of Connect, delete the scratch container |
| **A2** | End of the M1 tests, before go-live | E1 upgrade with a restart of production T3. C1 Workflows. C2 T3 Connect. C3 the webhook and its secret. E3 one check that the current token cannot approve the founder environment. C5 the org Project. C6 the founder environment. C7 Hindsight MCP with the Memory Defense template, and the `company` bank for T3 agents. C8 the spool mount. C9 Auto mode. Hermes keeps running in parallel | Re-pin v0.1.11. Turn Connect and Workflows off. Delete the webhook. Remove the environment from the CI file, then its reviewer. Turn Hindsight MCP off. Unmount the spool |
| **A3** | After 7 clean days of the slice and a passing export count check | E4 export into the repos. Stopping and deleting Hermes and Twenty. Stopping the Mac gateway. Revoking every Hermes-held credential, from the inventory in the private register. Switching recovery to the rebased image. Deleting Hermes state after a verified restore of its final backup | Start the containers again from the final backup image. Re-issue credentials |
| **A4** | Before the first venture goes private | The plan upgrade and the replacement for the environment approval from O8, the runner on the Hetzner host, and the change of visibility. Each later venture is asked on its own | Make the repository public again. Remove the runner. Downgrade the plan |

At runtime, consequential actions are not plan gates. They follow [Governance](#governance). Any change to approval rules is raised on its own when it comes up.

## Test before relying on it

These run on the scratch T3 at the start of M1. The slice uses nothing below until its test passes.

| Row | Test | Fallback |
| --- | --- | --- |
| W1 | HMAC verification inside a workflow code step | Rely on the secret hook path, which T3 compares in constant time, and rotate the URL if it leaks |
| W2 | Workflows load and hot-reload from a read-only folder mounted from Git | The deploy copies the files into the T3 workflows folder |
| W3 | An agent step can call `delegate_task` | Use separate workflow `agent` steps for workers |
| T15 | Auto mode in an unattended run: what it allows and what it blocks | Supervised. A blocked run asks in the T3 app |
| T2d | `t3 up --connect` on the headless host, with offline holding | Tailscale Funnel limited to the hooks path (X3) |
| R3 | The repo `AGENTS.md` reaches a workflow agent step | `nix-master` carries the rules (R1) |
| HD1c | `~/.claude/CLAUDE.md` in the T3 home leaves the repo `AGENTS.md` active | Change the kit's link before any `CLAUDE.md` is removed |
| M10a (passed) | Memory Defense is set without the agent-editable bank-config API | Not needed: the default bank template sets it on new banks |
| R5 | The T3 user can write a spool request | Founder tasks stay manual until it passes |
| T21 | `ask` waits durably, and its answer resumes the run after a server restart. It sends no push (T21b), so a Discord message goes with it | The spool request with a status loop (TD7, TD9) |

## Risks

Security findings are in the private register named at the top. Operational risks:

| Risk | Mitigation |
| --- | --- |
| Hermes holds the only copy of open work and the venture registry | Export with a count check (E4) before A3, plus a final backup image |
| A merge to `main` deploys at once | Risk tiers. High-tier changes wait for your environment approval (C6) |
| The T3 upgrade breaks the live Hermes-to-T3 path before removal | A2 includes a read-back of Hermes's T3 connection. Roll back the pin on failure |
| Restart recovery repeats a side effect | Workflow steps are journaled (T17). Every external write is keyed on the run ID |
| An autonomous loop creates work without bound | At most two agent steps run at once, over all runs. A run that waits for a person holds no place. Turning Workflows off in the T3 settings pauses every run, and `t3 workflow cancel` ends one |
| A high-risk PR in this repo is reviewed and asked about again when `main` moves | CI ties the review line to the exact head, and a branch update makes a new head. Accepted for now: it costs one review and one more question. Changing that check needs its own founder decision |
| The Hetzner cutover overlaps the removal | Decision O4 |
| A venture goes private and loses its ruleset without anyone noticing | Visibility changes only at A4, after O8 and a read-back of the ruleset |
| Too many skills dilute behaviour | A skill added by the loop targets one repeated correction, and is removed if that correction does not drop |

## Open decisions

Decided on 2026-12-15: O1 to O5 and O7 as recommended, and O6 as changed by the founder. O8 is open. It is needed only before the first venture goes private.

| ID | Decision | Recommendation | Why | Consequence |
| --- | --- | --- | --- | --- |
| O1 | Webhook ingress | T3 Connect | Native, one command. It adds offline holding of deliveries and push notifications for failures | T3 becomes reachable through the T3 project's managed tunnel, behind T3's own sign-in. The alternative, Tailscale Funnel limited to the hooks path, exposes less but has no offline holding or push |
| O2 | Runtime mode for unattended agent steps | Auto, after the T15 test | Supervised would stall unattended runs. Full access removes the provider's own command review The T15 test ran unattended without a refusal, so Auto is a convenience and not a boundary. The token, the ruleset and the environment are the boundary |
| O3 (decided) | Where you answer workflow decisions, and where you approve a high-risk merge | Answer decisions in the T3 app: a native workflow question, announced by a Discord message because T3 sends no push for it (T21b). Keep Todoist for tasks you must do yourself. A high-risk merge is approved on GitHub, through the link in the T3 question | Native `ask` needs no request file or polling loop. An answer inside T3 steers the run but enforces nothing. GitHub's environment approval does | A high-risk merge takes one extra tap, from the T3 question to GitHub. Todoist holds only real human tasks |
| O4 | Hermes removal before or after the Hetzner cutover | Before | The new host never runs Hermes, so there is less to migrate | The slice must be live soon enough to leave 7 clean days before the cutover. If it is not, migrate Hermes as it is and remove it afterwards |
| O5 | The local NixKit pre-push gate passes only a review with zero findings | Change the gate to the severity rule in Governance | The rule you set should hold for every push | A change in the kit repo. Until then, pushes use a bounded independent review and say so in the PR |
| O6 (decided) | Venture isolation | `kb/` in each venture's own repository, from [one template](venture-kb.md) | GitHub repository access is a real boundary, and no custom image is needed | While a venture is public, its sensitive notes sit in the private company brain (`its-nix/brain`), added with `brain add`. Agent threads are isolated only once each venture gets its own T3 environment (deferred) |
| O7 | Algua's OpenCode loops and MeaBeclick's content machine run agents outside T3 | Leave them as venture product runtime | They are products, not company orchestration | T3 is the only orchestrator for company work, not for every agent a product runs |
| O8 (open) | What guards merges in a private venture | GitHub Team, for the ruleset and auto-merge. Agents open PRs as a scoped GitHub App, and a code-owner rule requires your review on high-risk paths | The Free plan has none of these in private repositories, and Team has no environment reviewers there (G13, G18). With the App as author, you can approve the PR yourself | $4 per user per month, for every seat in the organization. The App needs a token-minting step (G12). This is untested. The alternative is to keep ventures public and only their sensitive notes private, at no cost |
