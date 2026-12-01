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

- `R-n` rules are blocking. A finding that comes from one carries `"rule":"R-n"` and cites changed lines.
- `A-n` rules are advisory. The model is told never to request changes because of one alone.
- Code never makes a review easier to pass. `enforceRules` removes a `rule` tag that is not in the loaded rules
  (the finding keeps its severity), and when the model's verdict is already APPROVE it turns an advisory (`A-`)
  finding it listed as blocking into non-blocking. A REQUEST_CHANGES verdict is never changed.
- A real defect that breaks behavior, security or data is reported without a rule tag and blocks as before. The
  base criteria (including "keeps or adds tests for changed behavior") are unchanged by the rules.
- If rules would push the prompt over the size limit they are dropped for that review (`rules: skipped (size)`).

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
