# Nix OS

This repository installs Nix's agent server, one per person on their own VPS. It is public, and merged changes reach every server at its next update.

## Rules

- Never commit secrets, customer or personal data, host names, IP addresses, chat IDs or email addresses. Security findings and infrastructure detail go to the private `its-nix/brain`.
- Work on a branch or worktree from `origin/main` and open a pull request. Never push to `main`.
- Never weaken a permission, an approval rule, a test or an eval threshold to make something pass.
- Prefer a native feature of T3 Code, GitHub or the harness over custom code. Add custom code only when real use shows a gap.
- Stop and get the founder's approval before you stop or delete a production service, create or rotate a credential, change permissions, spend money, or send a message outside the company.
- `AGENTS.md` is the only instruction file. Do not add a `CLAUDE.md`: it would hide this one from Claude Code.

## Where things live

| Path | What |
| --- | --- |
| `install/` | The installer and pinned tool versions |
| `.agents/skills/` | Repository skills. Each has one symlink in `.claude/skills/` |
| `automation/risk/rules.json` | Which paths make a pull request medium or high risk |
| `docs/AUTHORITY.md` | What agents may do, and what needs the founder |

## Verify

Commit first, because the checks need a clean tree:

```bash
python3 -m unittest discover -s tests
python3 scripts/verify.py
```

CI sets a risk tier for each pull request. A high-tier pull request needs a rollback plan and runs the `high-stakes` job, which waits for the founder. Never write a review line for a review that did not happen.
