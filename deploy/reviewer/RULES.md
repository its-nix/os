# Shared engineering rules

The reviewer and every implementer use one rulebook, written only in `its-nix/kit` (`rules/`). This module
(`rules.mjs`) fetches it; `os` holds no copy. Design: `docs/superpowers/specs/2026-12-01-shared-engineering-rules-design.md`.

**The rules are guidance for the reviewing model, not a gate.** The base review criteria (changed behavior has
tests, no correctness, security or data-loss defect, no weakened safety property) are unchanged and always
apply. The rules add scalable-code practice on top. If they cannot be loaded, the review runs on the base
criteria alone and says so. Nothing in the rules path can make a review pass that would otherwise fail.

## What the reviewer does

- **Fetch.** On a PR's first review it reads `rules/manifest.json` and the listed files from kit's default branch
  head (`GET /repos/its-nix/kit/commits/HEAD`, cached 5 minutes), by commit SHA, with the installation token.
  The reviewer's GitHub App must be installed on `its-nix/kit` with contents read access.
- **Validate.** At most 12288 bytes in total, at most 6144 bytes of blocking rules, unique IDs, at least one
  blocking rule, every rule has `Violation:` and `Instead:`, and the manifest's `blocking` list equals the `R-`
  rules. An invalid commit is ignored. A cached entry is served only if its text parses into exactly the listed
  rules within the same limits.
- **Cache.** Valid rules are cached under `<state>/rules/<sha>.json`. A PR that is not pinned yet falls back to
  the newest cached rules if kit is unreachable or invalid, and an `error` lifecycle event (`upstream`) is logged.
- **Pin per PR (best effort).** The first review stores kit's SHA for the PR in `<state>/pr-rules.json`; later
  pushes reuse it, so a PR is normally judged by one rules version. A pinned PR is never reviewed under a
  different SHA: if its SHA cannot be read, the rules are unavailable. A lost, unreadable or unwritable pin file
  only means a PR may see kit's current rules. Entries of closed PRs are pruned on each repository sweep.
- **Unavailable or too large.** The review runs without the rules block and the summary says `rules: unavailable`
  or `rules: skipped (size)`. The rules never make a reviewable PR unreviewable.
- **No re-reviews.** Neither the rules SHA nor the rules mode is part of `policy.version` or a verdict binding.
  A kit change or a mode change does not invalidate a verdict or create a check run.

## Tiers

- `R-n` rules are the blocking tier. A finding that comes from one carries `"rule":"R-n"` and cites changed lines.
- `A-n` rules are the advisory tier. The model is told never to request changes because of one alone.
- A real defect that breaks behavior, security or data is reported without a rule tag and blocks as before.
- Code only removes a `rule` tag that is not in the loaded rules, so an invented ID is never shown as if a rule
  backed it. It never changes a severity or a verdict.

## Configuration

`REVIEW_RULES` selects the mode. Unset or unknown means `advisory`.

| Value | Effect |
|---|---|
| `off` | No rules are fetched or sent. |
| `advisory` | Rules are sent; the model is told they add no blocking grounds. Use this to observe. |
| `on` | Rules are sent; the model may block on `R-` rules. |

## Adding or changing rules

Edit `rules/` in kit and merge. Add a skill's principles as one short `rules/<skill>.md` written and reviewed by
Nix; never copy third-party skill text.

## Rollback plan

Set `REVIEW_RULES=off` and restart the container: nothing is fetched or sent and reviews behave as they did
before this change. To undo the code, revert the change and redeploy. `<state>/rules/` (cache) and
`<state>/pr-rules.json` (pins) are additive, ignored by older code, safe to delete, and need no migration.
Because the rules cannot make a review pass that would otherwise fail, existing checks stay valid after a
rollback. A bad rule is reverted in kit; PRs pinned to it keep it until their pin entry (or the file) is
deleted. Delete pins and restart the service together, since it keeps pins in memory.
