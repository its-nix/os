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
- **Cache.** Valid rules are cached under `<state>/rules/<sha>.json`. If kit is unreachable or invalid, the
  newest cached rules are used and an `error` lifecycle event (`upstream`) is logged. With no cache the
  review runs without rules and the summary says `rules: unavailable`. Kit problems never fail a review.
- **Sticky per PR.** The first review stores kit's SHA for the PR in `<state>/pr-rules.json`. Every later
  push uses the same rules until the PR closes (entries of closed PRs are pruned on each repository sweep).
- **No re-reviews.** The rules SHA is never part of `policy.version` or a verdict binding. A kit change does
  not invalidate a verdict or create a check run. New rules apply to PRs first reviewed afterwards.

## Tiers

- `R-n` rules are blocking. A finding must carry `"rule":"R-n"` and cite changed lines.
- `A-n` rules are advisory. Findings citing them are always non-blocking.
- Code enforces this (`enforceRules`): a blocking finding that cites an `A-` or unlisted rule is demoted. If
  every blocking finding is demoted, the verdict becomes APPROVE.
- Findings without a `rule` are ordinary defect findings and are not touched.

## Configuration

`REVIEW_RULES` selects the mode. Unset or unknown means `advisory`.

| Value | Effect |
|---|---|
| `off` | No rules are fetched or sent. |
| `advisory` | Rules are sent; every finding that cites a rule is non-blocking. Use this to observe. |
| `on` | `R-` rules may block. |

## Adding or changing rules

Edit `rules/` in kit and merge. Add a skill's principles as one short `rules/<skill>.md` written and
reviewed by Nix; never copy third-party skill text. Roll back a bad rule by reverting in kit. For an urgent
stop, set `REVIEW_RULES=advisory` or `off` and restart the container.
