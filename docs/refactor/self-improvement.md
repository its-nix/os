# Self-improvement loop

How Nix OS gets better at real work without the founder in the loop. This is the detailed design for Phase 8 of the [refactor plan](plan.md#self-improvement-8a-now-8b-after-the-slice). IDs such as `T18` refer to the [capabilities register](capabilities.md).

- **8a, now:** measure. An eval runner, real tasks, a baseline.
- **8b, after M1:** the loop. Propose a change, test it, merge it, keep it or revert it.

The founder's decisions are listed [below](#founder-decisions). Every other number on this page is a starting default, not a founder decision.

## Goal and metric

The goal is that the system completes real venture work with no founder in the loop, and visibly gets better at it.

**Autonomous completion rate (ACR)** is the share of agent issues that close as completed with zero founder touches, per venture and per ISO week.

- **A founder touch** is an answered question, a Todoist task, an environment approval, or a founder fix on the same scope within 7 days. Agents use the founder's GitHub account, so a comment or commit by that account does not count on its own. The T3 workflow run records who answered a question (T21).
- **Completed** means the evidence is in a source system, such as a merged PR with green required checks. An agent's own claim never counts.

| Metric | Role |
| --- | --- |
| ACR | The number to raise |
| Eval pass rate on held-out tasks | Gate: a change must not lower it |
| Cost per completed issue | Guardrail: may not rise more than 20% without an ACR gain |

## Founder decisions

Given by the founder in the T3 thread "Explore Repository Contents", and in the [progress log](PROGRESS.md#decisions) where it has a matching row.

| Date | Decision |
| --- | --- |
| 2026-12-14 | Evals are seeded from real Algua and MeaBeclick work |
| 2026-12-14 | Loop PRs auto-merge on green required CI plus a non-regressing eval, with no founder approval, because every change is revertible |
| 2026-12-14 | Two signal sources, run separately: the AI Engineer MCP is strategic, the skill scout is tactical |
| 2026-12-15 | No separate registry of guards. The founder called the idea bloat on 2026-12-14, then approved the design without it. Removing a guard is one kind of hypothesis, judged by evals |
| 2026-12-15 | 8a runs now, in parallel with M1 and M2. 8b starts after M1 |

## Evals (8a)

The runner, the task format and two synthetic smoke tasks are in [`evals/`](../../evals/README.md). The real tasks are private and never in this repository.

**Where a task comes from.** Venture PRs rarely link an issue, so each task is built from a merged PR that changed both code and tests:

| Part | Source |
| --- | --- |
| Starting tree | The commit just before the PR merged |
| Brief | Rewritten from the PR: the problem, the expected behaviour, and any name the hidden tests rely on. Never how the PR solved it |
| Hidden tests | The PR's own test files, added only after the agent has finished |
| Known solution | The rest of the PR, used only to prove the task |

**A task is used only if it is proven:** its checks fail on the untouched tree and pass with the known solution. A brief is also read once by a different model, which answers one question: could a capable engineer pass the hidden tests from this brief alone?

**Splits.** At least 20 tasks per venture. A quarter are held out: the loop never sees them, and they decide keep or revert.

**Baseline.** Two runs of the current setup give the pass rate and how much it varies. The threshold is set once from those runs and is never lowered to make a change pass.

**Where evals run.** In a container that does not mount the task corpus and holds no production credential. The venture repositories are public, so network access is limited to the model provider and the package registries. Otherwise an agent could read the merged fix on GitHub.

## The loop (8b)

```mermaid
flowchart LR
  I[Own failures, weekly] --> Q
  S[Skill scout, weekly] --> Q
  A[AI Engineer talks, monthly] --> Q
  Q[(Hypothesis issues)] --> P[Worker PR]
  P --> E[Evals, before and after]
  E -->|not worse, CI green| M[Auto-merge]
  M --> W[7 days of real work]
  W -->|worse| R[Revert PR]
  W -->|kept| L[Lesson recorded]
```

Text version:

1. Three sources open hypothesis issues.
2. A worker builds one as a PR. Evals run before and after.
3. The PR merges by itself when CI is green and held-out evals are not worse.
4. After 7 days of real work, the change is kept, or reverted by a PR that also merges by itself.
5. The outcome is written on the issue, and the lesson is retained in Hindsight.

### Workflows

Each is a T3 workflow file in Git, like the plan's other workflows (T17, T18). Each starts on a daily trigger. A first code step checks whether the week or month is due and whether there is anything to do, so an idle run costs no agent turn.

| Workflow | Runs | Reads | Produces |
| --- | --- | --- | --- |
| `improve-internal` | Weekly | Blocked, reopened, reverted or founder-touched issues, and red CI | Up to 3 hypothesis issues |
| `improve-scout` | Weekly | Public skill registries, and the skills already in use | Up to 3 hypothesis issues |
| `improve-strategy` | Monthly, only when the talk archive has changed | The AI Engineer MCP, searched for this month's top failure causes | Up to 3 hypothesis issues, each citing a talk and timestamp |
| `improve-execute` | Daily | Open hypothesis issues | At most 2 PRs in flight, the 7-day checks, and reverts |

The scout and strategy agents read untrusted public text. They treat it as data, run read-only and may only open issues. A separate worker builds the PR.

### Hypothesis issues

One issue per hypothesis in `its-nix/os`, labelled `hypothesis`. The repository is public, so the text is sanitized and venture detail stays in the private knowledgebase. Each issue states:

- **Source**, with a citation: issue numbers, a skill at a pinned revision, or a talk and timestamp.
- **Change:** add, change or remove.
- **Claim:** one sentence that can be proved wrong.
- **Metric and expected change,** fixed before any work starts.
- **Outcome:** kept, reverted or inconclusive.

**Removing things counts as improvement.** When a new model or harness version is pinned, `improve-internal` proposes removing one guard, prompt rule or skill at a time. The removal stays if held-out evals still pass without it. Guards that protect CI, risk rules or irreversible actions are out of scope, because coding evals cannot show that removing them is safe.

## Rules that do not bend

1. **A PR never edits what judges it.** Changes to evals, thresholds, CI or risk rules go in their own PR, and are never made by the loop.
2. **Only revertible changes merge by themselves.** Repository changes are revertible. Emails, posts, payments and DNS are not.
3. **High-tier PRs still wait** for the founder's environment approval, because that job is part of required CI.
4. **A skill from outside** enters only at a pinned, licensed revision, through a PR.
5. **Off switch:** disabling the four `improve-*` workflows stops the loop.

## Steps

| Step | When | Scope | Done when |
| --- | --- | --- | --- |
| 8a.1 | Done (#195) | Runner, task format, smoke tasks | Two runs give identical results |
| 8a.2 | Now | Hidden tests and proving (#201), then the real tasks | At least 20 proven tasks per venture, a quarter held out |
| 8a.3 | After 8a.2 | The eval container and the baseline | The pass rate, its variation and the threshold are recorded |
| 8b.1 | After M1 | `improve-execute`, the eval check on PRs, the 7-day check, auto-revert | A drill: one deliberately bad change is reverted with no founder action |
| 8b.2 | After 8b.1 | `improve-internal`, `improve-scout`, `improve-strategy` | One hypothesis from each source has closed |

**The loop works when,** across four weeks in a row, ACR is above the baseline, at least three self-proposed changes were kept, and no loop PR needed the founder.

## Open decision: actions outside the system

Outbound email, public posts and spend stay with the founder today ([Governance](plan.md#governance)).

**Proposal:** autonomy is earned one type of action at a time. After the founder approves 20 previews of one type in a row without edits, the system may ask once to make that type automatic, within a budget per venture.

This must be decided before 8b.1 closes. Nothing in 8a depends on it.
