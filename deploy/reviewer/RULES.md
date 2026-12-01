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
- **Rules unavailable.** In `advisory` mode the review runs without rules and the summary says
  `rules: unavailable`. In `on` mode the PR is never approved without the blocking rules: the check fails as
  `No reviewer available` and is retried automatically after 30 minutes.
- **Size.** In `advisory` mode rules that would push the prompt over its limit are dropped for that review
  (`rules: skipped (size)`). In `on` mode they are never dropped; the PR is reported as too large to review.
- **No re-reviews.** The rules SHA is never part of `policy.version` or a verdict binding. A kit change does
  not invalidate a verdict or create a check run. New rules apply to PRs first reviewed afterwards.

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

- **Stop using the rules immediately:** set `REVIEW_RULES=off` and restart the container. Nothing is fetched or
  sent, and reviews behave as before this change.
- **Undo the code:** revert this change and redeploy. The state files are additive: `<state>/rules/` is a cache
  and `<state>/pr-rules.json` holds pins. Both are safe to delete, and older code ignores them. There are no
  migrations.
- **A bad rules commit in kit:** revert it in kit. PRs already pinned to the bad commit keep it, so delete the
  pin file (or the affected `repo#number` entries) and the cached `<state>/rules/<bad-sha>.json`; those PRs then
  pick up kit's current head on their next review.
- **Verdicts already published:** the rules version is not part of a verdict binding, so existing checks stay
  valid. To re-evaluate a PR, an authorized user comments `/review` on it, which supersedes the earlier verdict.
- **Merges made on the strength of a check that a bad rule affected** need a normal revert PR.
