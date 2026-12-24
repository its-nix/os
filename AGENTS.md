# Nix Spine

This repository installs Nix's agent server, one per person on their own VPS. It is public, and merged changes reach every server at its next update.

To install, update or remove a server, follow [install/GUIDE.md](install/GUIDE.md).

## Rules

- Never commit secrets, customer or personal data, host names, IP addresses, chat IDs or email addresses. Give security findings and infrastructure detail to the founder directly; keep them out of `its-nix/brain` too.
- Work on a branch or worktree from `origin/main` and open a pull request. Never push to `main`.
- Never weaken a permission, an approval rule or a check to make something pass.
- Prefer a native feature of T3 Code, GitHub or the harness over custom code. Add custom code only when real use shows a gap.
- `AGENTS.md` is the only instruction file. Do not add a `CLAUDE.md`: it would hide this one from Claude Code.

## Authority

The founder owns these rules. Every change goes through a pull request with a green `verify` check. It does not need the founder's review.

Agents prepare these and never perform them without the founder's approval:

- spending, paid campaigns, payments, pricing or contract commitments
- public posts and campaigns, or any message outside the company
- DNS, creating or rotating credentials, and consequential account or permission changes
- stopping or deleting a production service
- changes to these rules, GitHub rulesets or enforcement of checks

Ask in the thread or on the GitHub issue, with the exact effect, cost and target. A missing reply is not approval. Do not give agents credentials that could perform these actions: a prompt rule does not enforce anything that a credential allows.

## Where things live

| Path | What |
| --- | --- |
| `install/` | The installer, its guide and pinned tool versions |

## Verify

```bash
bash -n install/install.sh
```

On every pull request, `verify` also runs the installer twice on a clean Ubuntu machine and checks that T3 Code and every agent tool start.
