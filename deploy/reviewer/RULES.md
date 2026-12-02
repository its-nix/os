# Shared engineering rules

Implementers and the reviewer read one rulebook, written only in `its-nix/kit` (`rules/`). `os` holds no copy.

**The rules are guidance, not a gate.** The grading in the reviewer prompt always applies. The rules add
scalable-code practice on top.

## What the reviewer does

- **Full reviews only.** A change gets one full review, which reads `rules/manifest.json` and the listed files at
  kit's default-branch head (head checked at most every 5 minutes, each commit read once per process). Follow-ups and
  kept approvals neither read nor send them.
- **Validation.** At most 12288 bytes in total and 6144 bytes of `R-` rules, unique IDs, at least one `R-` rule, every
  rule with `Violation:` and `Instead:`, and the manifest's `blocking` list equal to the `R-` rules.
- **Findings.** A finding from a rule carries its ID, shown as `[R-n]`. Code removes an ID that is not in the loaded
  rules. For a `maintainability`, `performance` or `other` finding, a rule also bounds the grade (table below).
  Findings about security, data loss, safety, behavior, claims and tests keep their grade.
- **Never in the way.** If kit cannot be read or is invalid, the review runs without rules and says
  `rules: unavailable`. Rules are added only to prompts that stay within the size limit (`rules: skipped (size)`
  otherwise), so they never change how a diff is split or whether it can be reviewed. If any prompt of a review went without them, no grade is bounded and no rule ID is shown.
- **No re-reviews.** A kit change or a mode change does not invalidate a verdict or a kept approval.

The reviewer's GitHub App needs contents read access to `its-nix/kit`.

## Configuration

`REVIEW_RULES` in `reviewer.env`; unset or unknown means `advisory`. Recreate the container after changing it.

| Value | `R-` design finding | `A-` design finding |
|---|---|---|
| `off` | no rules are read | no rules are read |
| `advisory` | at most medium, never blocks | at most medium, never blocks |
| `on` | at most high, can block within the cap | at most low |

## Changing rules

Edit `rules/` in kit and merge. Add a skill's principles as one short `rules/<skill>.md` written and reviewed by Nix;
never copy third-party skill text.

## Rollback

Set `REVIEW_RULES=off` and recreate the container: nothing is read or sent. To remove the code, revert and redeploy.
There is no stored state.
