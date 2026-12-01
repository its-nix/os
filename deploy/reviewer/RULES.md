# Shared engineering rules

The reviewer and every implementer use one rulebook, written only in `its-nix/kit` (`rules/`). This module
(`rules.mjs`) fetches it; `os` holds no copy. Design: `docs/superpowers/specs/2026-12-01-shared-engineering-rules-design.md`.

## What the reviewer does

- **Fetch.** On a PR's first review it reads `rules/manifest.json` and the listed files from kit's default
  branch head (`GET /repos/its-nix/kit/commits/HEAD`, cached 5 minutes), by commit SHA, with the installation
  token. The reviewer's GitHub App must be installed on `its-nix/kit` with contents read access.
- **Validate.** At most 12288 bytes of rules in total, at most 6144 bytes of blocking rules, unique IDs, every
  rule has `Violation:` and `Instead:`, and the manifest's `blocking` list equals the `R-` rules. An invalid
  commit is ignored.
- **Cache.** Valid rules are cached under `<state>/rules/<sha>.json`. For a PR that is not pinned yet, an
  unreachable or invalid kit falls back to the newest cached rules and an `error` lifecycle event (`upstream`)
  is logged.
- **Sticky per PR.** The first review stores kit's SHA for the PR in `<state>/pr-rules.json`. Every later
  push uses exactly that SHA until the PR closes (entries of closed PRs are pruned on each repository sweep). A
  pinned PR is never reviewed under a different SHA: if its SHA cannot be read, the rules are unavailable.
- **Pin must persist (on mode).** In `on` mode the rules only count once the PR's pin is on disk. An unreadable
  `pr-rules.json` or a failed first-pin write means the rules are unavailable (below), because a lost pin could
  move the PR to other rules. A cached rules entry is served only if it is complete and within the size limit.
- **Rules unavailable.** In `advisory` mode the review runs without rules and the summary says
  `rules: unavailable`. In `on` mode the PR is never approved without the blocking rules: the check fails as
  `No reviewer available` and is retried automatically after 30 minutes.
- **Size.** In `advisory` mode rules that would push the prompt over its limit are dropped for that review
  (`rules: skipped (size)`). In `on` mode they are never dropped; the PR is reported as too large to review.
- **No re-reviews from kit changes.** The rules SHA is never part of `policy.version` or a verdict binding. A kit
  change does not invalidate a verdict or create a check run. New rules apply to PRs first reviewed afterwards.
- **Enabling `on` mode re-reviews once.** The enforcement mode (not the SHA) is part of the binding as
  `:rules-on`, so a verdict made without enforced blocking rules is not reused after `REVIEW_RULES=on`, and
  verdicts made under `on` are not reused after switching away from it.

## Tiers

- `R-n` rules are blocking. A finding that comes from one carries `"rule":"R-n"` and cites changed lines.
- `A-n` rules are advisory. The model is told never to request changes because of one alone.
- Code never makes a review easier to pass. `enforceRules` only removes a `rule` tag that is not in the loaded
  rules, so an invented ID is never shown as if a rule backed it. Severities and verdicts are the model's alone.
- A real defect that breaks behavior, security or data is reported without a rule tag and blocks as before. The
  base criteria (including "keeps or adds tests for changed behavior") are unchanged by the rules.

## Configuration

`REVIEW_RULES` selects the mode. Unset or unknown means `advisory`.

| Value | Effect |
|---|---|
| `off` | No rules are fetched or sent. |
| `advisory` | Rules are sent and the model is told they add no blocking grounds. Use this to observe. |
| `on` | The model may block on `R-` rules. |

## Adding or changing rules

Edit `rules/` in kit and merge. Add a skill's principles as one short `rules/<skill>.md` written and
reviewed by Nix; never copy third-party skill text. Roll back a bad rule by reverting in kit. For an urgent
stop, set `REVIEW_RULES=advisory` or `off` and restart the container.

## Rollback plan

The reviewer arms auto-merge on every eligible PR, so a check that is already green can merge while you recover.
Contain first, then stop the service, then clear state. Never edit the state files while the service runs: it
keeps pins and kit's head SHA (cached 5 minutes) in memory.

1. **Stop merges.** For each open PR whose check may be affected: `gh pr merge <number> --disable-auto`
   (or add the `hold` label).
2. **Stop the service.** `docker stop nixos-reviewer`.
3. **Clear state.** Delete `<state>/pr-rules.json` and the bad `<state>/rules/<sha>.json` (or all of
   `<state>/rules/`). Both are only a cache and pins; older code ignores them and there are no migrations.
4. **Fix the cause.** Revert the bad commit in kit, or revert this change in `os` and redeploy.
5. **Start with the mode you want.** `REVIEW_RULES=off` stops all rule use. Switching into or out of `on` changes
   the verdict binding, so every open PR with a verdict made under `on` is reviewed again on start and its green
   check is replaced. A verdict made under the same mode and a bad SHA stays valid, so comment `/review` on
   those PRs to supersede it.
6. **Re-enable merging.** The reviewer re-arms auto-merge once a PR has a passing review.
7. **Merges already made on an affected check** need a normal revert PR.
