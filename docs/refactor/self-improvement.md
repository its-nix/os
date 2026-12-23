# Self-improvement loop

How Nix OS gets better at real work, with less and less correction from the founder. This is the design for Phase 8 of the [refactor plan](plan.md#self-improvement-8a-now-8b-after-the-slice). IDs such as `T18` refer to the [capabilities register](capabilities.md).

- **8a, now:** count how often the founder corrects an agent, every week.
- **8b, after M1:** the loop. Fix the correction that repeats most, then check whether it comes back.

Numbers on this page that are not under [Founder decisions](#founder-decisions) are starting defaults.

## The metric

**Correction rate:** founder corrections per 100 founder messages, per week, across every agent in T3.

A correction is a message that says or clearly implies an agent did, proposed, claimed or assumed something wrong. Each one gets one type: unclear, incorrect, overbuilt, wrong approach, poor quality, asked when it should act, stalled, ignored an instruction, or wrong scope.

| Also counted | Why |
| --- | --- |
| Whether one type of correction comes back after a fix | Judges a single fix. Weekly totals are too noisy for that |
| Chases, such as "status?" | The founder should not have to ask |
| Abandoned or reworked tasks (not measured yet) | Silence can look like success |

**How it is counted.** A weekly job reads T3's message database, read-only. An agent labels each new founder message with a written guide. In the first run a second labeller repeated a random sample of 120 messages, and the two agreed on 99% of them about what is a correction. Repeat that check whenever the guide or the labelling model changes.

**Privacy.** Messages, labels, scripts and reports stay in private state on the founder's Mac. This repository is public, so it holds only the method.

## The loop

1. **Count.** The weekly job labels the new messages and reports the rate, the types and the fixes being judged.
2. **Pick.** Take the type that repeats most and that an agent could have avoided.
3. **Fix the cause.** One PR changes one thing: an instruction, a skill, a tool or a check. Removing something is a fix too, and is the first thing to try for "overbuilt".
4. **Merge.** The PR merges by itself when required CI is green.
5. **Judge.** After two weeks, compare that type's rate before and after. If it did not drop, undo or rewrite the fix. If there are too few messages to tell, wait two more weeks.

One fix per correction type at a time, or the result cannot be read.

**Ideas for fixes** come from two more sources, which run separately. The skill scout is tactical: it looks for a skill that solves a repeated correction. The AI Engineer MCP is strategic: it is searched for talks about the same problem. Both read untrusted public text, so they treat it as data, run read-only and may only open issues.

In 8b, steps 2 to 5 become T3 workflows in Git (T17, T18): `improve-internal` for the count and the pick, `improve-scout`, `improve-strategy` and `improve-execute`. Each starts with a code step that stops when there is nothing to do.

## Rules that do not bend

1. **A fix never edits what judges it.** The labelling guide, the count, CI and the risk rules change only in their own PR or on the founder's word, never as part of a fix.
2. **Only revertible changes merge by themselves.** Emails, posts, payments and DNS are not revertible.
3. **High-tier PRs still wait** for the founder's environment approval, because that job is part of required CI.
4. **A skill from outside** enters only at a pinned, licensed revision, through a PR.
5. **Off switch:** pausing the weekly job and the `improve-*` workflows stops the loop.

## Founder decisions

Given in the T3 thread "Explore Repository Contents", and in the [progress log](PROGRESS.md#decisions) where it has a matching row.

| Date | Decision |
| --- | --- |
| 2026-12-14 | Two signal sources, run separately: the AI Engineer MCP is strategic, the skill scout is tactical |
| 2026-12-15 | No separate registry of guards |
| 2026-12-15 | 8b starts after M1 |
| 2026-12-15 | The metric is how often the founder corrects agents, read from past sessions, and whether it falls over time. It replaces the coding evals as the judge |
| 2026-12-15 | Loop PRs merge on green required CI alone, and are undone if the correction returns. This replaces the eval condition of 2026-12-14 |

## Steps

| Step | When | Scope | Done when |
| --- | --- | --- | --- |
| 8a.1 | Done | Label past sessions and get the first rate | The rate and types are known, and the labels were checked twice |
| 8a.2 | Now | The weekly count, and the first fix: a plain-writing rule for every agent | The fix is judged from 2026-12-30 |
| 8b.1 | After M1 | The loop as T3 workflows | One fix goes from pick to keep or undo with no founder action |
| 8b.2 | After 8b.1 | `improve-scout` and `improve-strategy` | One idea from each source was tried |

**The loop works when** the correction rate falls over eight weeks while the work done does not.

## Coding evals: parked

The runner in [`evals/`](https://github.com/its-nix/os/blob/05defa9/evals/README.md) and a private set of tasks from merged venture PRs were built, then removed from the repository to keep it small. They show whether an agent can write code that passes tests, not what the founder corrects. No container, baseline or threshold will be built unless a question comes up that only they can answer.

## Open decision: actions outside the system

Outbound email, public posts and spend stay with the founder today ([Governance](plan.md#governance)).

**Proposal:** autonomy is earned one type of action at a time. After the founder approves 20 previews of one type in a row without edits, the system may ask once to make that type automatic, within a budget per venture.

This must be decided before 8b.1 closes.
