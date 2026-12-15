# Nix OS

This repository declares and deploys Nix's company operating system. It is public, and merging to `main` deploys to production.

## Rules

- Never commit secrets, customer or personal data, host names, IP addresses, chat IDs or email addresses. Security findings and infrastructure detail go to the private `its-nix/knowledgebase`.
- Work on a branch or worktree from `origin/main` and open a pull request. Never push to `main`.
- Never weaken a permission, an approval rule, a test or an eval threshold to make something pass.
- Prefer a native feature of T3 Code, GitHub or the harness over custom code. Add custom code only for a gap recorded in `docs/refactor/capabilities.md`.
- Stop and get the founder's approval before you stop or delete a production service, create or rotate a credential, change permissions, spend money, or send a message outside the company.
- `AGENTS.md` is the only instruction file. Do not add a `CLAUDE.md`: it would hide this one from Claude Code.

## Where things live

| Path | What |
| --- | --- |
| `docs/refactor/PROGRESS.md` | State of the running refactor. Read it first if your task touches the architecture |
| `docs/refactor/plan.md` | Target architecture, milestones and approval gates |
| `deploy/` | Compose services, pinned versions, T3 image and T3 workflows |
| `scripts/deploy-os.py` | The deploy applier that production runs |
| `.agents/skills/` | Repository skills. Each has one symlink in `.claude/skills/` |
| `automation/risk/rules.json` | Which paths make a pull request medium or high risk |
| `docs/runbooks/` | Operator procedures |

## Verify

Commit first, because the checks need a clean tree:

```bash
python3 -m unittest discover -s tests
python3 scripts/verify.py
```

CI sets a risk tier for each pull request. Medium and high tiers need a review by a different model, recorded in the pull request body. High tier also runs the `high-stakes` job, which waits for the founder once `founder-approval` is set up (plan gate A2). Never write a review line for a review that did not happen.
