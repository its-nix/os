# Shared engineering rules for implementers and the Nix reviewer

Status: draft for approval. Date: 2026-12-01.
Spans two repos: `its-nix/kit` (rules and implementer side) and `its-nix/os` (reviewer, `deploy/reviewer/`).

## Intent and why

Nix is at the start of building its codebases. The goal is **scalable codebases, built fast**.
The independent reviewer (the Nix reviewer GitHub App) decides whether a PR may merge. Today its
criteria live only inside the reviewer. Implementers (Claude Code, Codex, OpenCode, Pi, Grok, AGY, Hermes)
cannot see them, so they find out what the reviewer wants by being rejected. Each rejection is a review
round: more time, more tokens. We want implementers to know the rules before they write the code, and the
reviewer to enforce the same rules, so that scalable practice (clean code, SOLID, KISS, YAGNI) is
promoted without extra rounds.

## Goals

1. **One rulebook, written once, in `its-nix/kit`.** Implementers read it through their global
   `CLAUDE.md` / `AGENTS.md`. The reviewer reads the same text. No copy of the rules lives in `os`.
2. **Fewer review rounds.** An implementer who follows the rulebook should not be blocked by a rule they
   could not have known. Blocking findings are complete on the first pass.
3. **Scalable practice enforced where it can be enforced reliably**, and encouraged where it cannot.
4. **New practice is cheap to adopt.** Adding a rules file to kit is the only step needed for the
   reviewer and implementers to pick it up. Nobody maintains a second copy or bumps a version.

## Non-goals

- Replacing linters, formatters or type checks. Ruff and similar tools stay the authority on style.
- Auto-fixing code, or a new orchestration framework.
- Reviewing code the diff does not show. The reviewer sees the diff and the PR text, not the repo.
- Installing the whole kit skill catalogue into the reviewer.

## Anti-goals (this fails even if it technically works)

- The reviewer blocks PRs on subjective opinions (SOLID, KISS) and rounds go **up**.
- A rules change silently re-reviews every open PR (token storm), or changes the rules a PR is judged by
  midway through its life.
- Rules text exists in two places and disagrees.
- A kit outage, bad rules file, or oversized file stops reviews or silently turns the rules off.
- Third-party skill text is injected into the reviewer's trusted policy channel unreviewed.

## Constraints from the current system

- The reviewer prompt (`buildPrompt`) says "Request changes for real defects, not style" and "Do not use
  tools". The reviewer can only judge what the diff and PR text show.
- Repo policy is trusted only when it comes from the default branch of a repo. A per-repo addendum
  `.github/nix-review.md` exists, is capped at 8 KB, and no repo has one today.
- Each verdict is bound to the policy: `verdictId` hashes `cfg.policy.version`. Anything that changes
  `policy.version` invalidates existing verdicts and forces re-review. The rules version must therefore
  **not** feed `policy.version`.
- `parseVerdict` drops unknown finding fields. Blocking findings are carried into later reviews as
  "prior blocking findings" and must each be resolved. Non-blocking findings are not carried.
- Third-party skills in kit are **downloaded** into `.agents/skills/` and not committed. Only first-party
  files committed in `its-nix/kit` can be fetched from GitHub by the reviewer.
- Kit already links one shared `AGENTS.md` into `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, opencode, pi,
  grok and agy via `install.mjs --instructions`. Hermes is installed separately and gets no instructions
  link today.
- The reviewer's GitHub App token reads other repos' contents using the App installation. The App has
  reviewed `os`, `algua`, `meabeclick`, `nixvert` and `pulse` in the last 24 hours; kit did not appear.
  Whether the App is installed on `its-nix/kit` is **unverified**.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| A | Rules written once in kit; the reviewer fetches them from kit | One source of truth, no drift. Adds a runtime dependency on kit. **Chosen.** |
| B | A `.github/nix-review.md` in every repo | Existing mechanism, but copies drift and the 8 KB cap bites. |
| C | Rules hardcoded in the reviewer plus a copy in kit | Quickest; two sources that diverge. |

Within A, the owner chose that the reviewer follows kit's **latest** rules without a pinned copy in `os`,
to remove update chores. Three guards make that safe (see Design, section 3). A pinned commit with a
bump PR was considered and declined.

Installing the full kit into the reviewer was considered and declined: it puts about 78 mostly
third-party skills, written for agents doing tasks, into a trusted and size-limited channel.

## Design

### 1. The rulebook (kit)

`rules/` in `its-nix/kit`, committed, first-party:

- `rules/manifest.json`: ordered list of rule files, plus the IDs of the **blocking** rules.
- `rules/core.md`: the base rules (below).
- `rules/<skill>.md`: optional, one per adopted skill (for example `ponytail.md`): a short, curated
  distillation of that skill's review-relevant principles, written and reviewed by Nix and citing the
  source skill and its pinned revision. Adopting a skill's principles means adding this one file.
  Skill text is **never** passed to the reviewer directly.

Each rule has an ID (`R-1`, `R-2`, ...), a one-line statement, what a violation looks like **in a diff**,
and what the implementer should do instead. Two tiers:

- **Blocking tier.** Only rules a reviewer can check from the diff and that reasonable people would agree
  on. A finding must cite the rule ID and the changed lines.
- **Advisory tier.** Principles that need judgment (SOLID, KISS, cohesion, naming, function size). The
  reviewer may raise them, always as **non-blocking**.

Kit CI validates: manifest matches files, IDs unique, blocking rules have a diff-level check, total size
within the reviewer's rules limit (see section 3).

**Initial content (the owner's calls to refine):**

Blocking:
- `R-1` Changed behaviour has a test (already in the reviewer prompt; restated so implementers see it).
- `R-2` No speculative generality: no new interface, option, parameter, config key or abstraction layer
  that has no caller in the diff.
- `R-3` No dead code: no commented-out code, unused functions, exports or parameters introduced by the diff.
- `R-4` No visible duplication: a block the diff copies from code the diff also shows.

Advisory: Single Responsibility, Open/Closed, Liskov, Interface Segregation, Dependency Inversion; KISS
(simplest design that meets the requirement); clean-code naming and function size; cohesion and coupling.
YAGNI is covered by `R-2`; the advisory entry points to it.

### 2. Implementer side (kit)

- Kit's `AGENTS.md` gains a short "Engineering rules" section: read `rules/` before writing code, and
  self-review the diff against the blocking tier before opening a PR. Existing links already carry it
  into every native harness's global instructions.
- A new first-party skill `self-review` (committed under `skills/`): runs the blocking checklist
  against the implementer's own diff (`git diff <base>...HEAD`) and reports violations with rule IDs, so
  they are fixed before the PR exists.
- Hermes gets no `AGENTS.md` link today. The plan must either extend the installer for it or document
  that gap.

### 3. Reviewer side (`os`)

New module `deploy/reviewer/rules.mjs`, wired into `reviewOne`:

1. **Fetch.** Resolve kit's default branch head SHA, then fetch `rules/manifest.json` and the listed
   files at that SHA through the GitHub contents API with the installation token. Cache by SHA in the
   reviewer state directory.
2. **Limits.** Total rules text is capped (my call: 12 KB, blocking tier within the first 6 KB). Missing
   or oversized files fail validation, and the reviewer uses the last good version instead.
3. **Sticky per PR.** The rules SHA used by a PR's first review is stored (state directory, keyed
   `repo#number`) and reused for every later push to that PR until it is merged or closed. New rules
   apply to PRs opened afterwards.
4. **Verdicts are not invalidated.** The rules SHA is excluded from `policy.version` and from every
   binding. A kit change never re-reviews an open PR with an existing verdict.
5. **Last good fallback.** If kit is unreachable, rejected, or invalid, use the newest valid cached rules
   and log an `error` lifecycle event. Never skip the rules and never fail the review for this reason. If
   no cached version exists yet, review without the rules block and say so in the summary.
6. **Prompt.** A new `<engineering_rules>` block in the trusted policy section, with instructions:
   - Blocking findings from rules only for rules listed as blocking, and each carries the rule ID and changed
     lines. Advisory (`A-`) rules never justify requesting changes alone.
   - List **every** blocking finding found in the diff in this pass, not only the first few.
   - Advisory principles produce non-blocking findings only, and only when the diff clearly shows them.
   - The existing "defects, not style" line, the untrusted-input rules, and the founder-accepted-risk
     rules are unchanged and win over the rules block.
7. **Findings carry `rule`.** `parseVerdict` accepts an optional `rule` (`R-<n>`) per finding. Summaries
   and check output show it, and show `rules: <kit sha7>` so any rejection is traceable.
8. **Kill switch.** `REVIEW_RULES=off|advisory|on` in reviewer config. `advisory` tells the model the rules add no
   blocking grounds. Rollback of a bad rule is a revert in kit.

### 4. Data flow

```
kit PR merged -> rules/ on kit main
implementer: global AGENTS.md -> reads rules/, runs self-review -> opens PR
PR first review -> reviewer fetches kit@HEAD (cache by SHA) -> stores sha for the PR
every later push -> same sha -> same rules
```

## Rollout

1. Rules and `self-review` land in kit with the blocking tier small (four rules above).
2. Reviewer change lands with `REVIEW_RULES=advisory` for the first PRs, to read real findings and check
   that rule IDs and the first-pass completeness behave. Then `on`.
3. Measure review rounds per PR and tokens per PR before and after (the reviewer's lifecycle log already
   records starts and finishes).

## Success criteria

- Rounds per PR fall, and no PR is blocked on a rule that did not exist when it was opened.
- A kit rules change causes zero re-reviews of PRs that already have a verdict.
- Every blocking finding cites a rule ID. No blocking finding comes from the advisory tier.
- A kit outage causes zero skipped or failed reviews.

## Open items and what is left to the builder

- **Needs the owner (founder action):** confirm the Nix reviewer GitHub App is installed on `its-nix/kit`
  with read access to contents. If not, it must be added; the reviewer cannot read kit without it.
- Scope (my call): the rules apply to PRs in every repo the reviewer covers, including `os` and `kit`.
  Repos can still add their own `.github/nix-review.md`; it supplements the shared rules.
- Kit head SHA lookup is cached for 5 minutes (my call) so a burst of reviews makes one API call.
- Exact wording of each initial rule, and the 12 KB / 6 KB limits, are my calls and can be tuned.
- Whether the advisory tier shows in the GitHub check summary or only in the review log.
- Hermes instructions gap (section 2).
- Where per-PR rules SHA is stored if the state directory is lost: fallback is latest valid rules.

## Amendment after review (2026-12-01)

Reviews of the implementation (a whole-branch review and the independent reviewer) changed the design:

- **Code never makes a review easier to pass.** It only removes a rule tag that is not in the loaded rules.
  Severities and verdicts are the model's alone. The earlier idea that code demotes findings or flips
  REQUEST_CHANGES to APPROVE could approve a real defect and was dropped. `advisory` mode is prompt-only.
- **A pinned PR is never reviewed under a different rules SHA.** If its SHA cannot be read, rules are
  unavailable for that review.
- **`on` mode fails closed.** Unavailable rules give a retryable failure; rules are never dropped for size
  (the PR is reported as too large). `advisory` mode proceeds without rules and drops them for size.
- A rollback plan is part of `deploy/reviewer/RULES.md`.
- **In `on` mode a PR's pin must be persisted before its rules count**, cached rules entries must be complete, and
  the enforcement mode (not the SHA) is part of the verdict binding, so enabling `on` re-reviews once.
