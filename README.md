# Nix Company OS

An always-on company operating system. A self-hosted T3 Code server runs coding agents in five harnesses, takes GitHub issues to merged pull requests through its native workflows, and shares company memory through Hindsight. All runtime services run under the `nixos` Docker Compose project on the VPS. The running refactor and its decisions are in [docs/refactor/PROGRESS.md](docs/refactor/PROGRESS.md).

## What runs

| Part | Status | Where |
| --- | --- | --- |
| T3 Code (Dockerized, Claude Code, Codex, OpenCode, Antigravity CLI, Grok) | **Running** | `nixos-t3`, [deploy/t3](deploy/t3/README.md) |
| Issue to merged PR (`issue-to-outcome` workflow) | **Live since 2026-12-17** | [deploy/t3/workflows](deploy/t3/workflows), [go-live results](docs/refactor/PROGRESS.md#go-live-results) |
| Hindsight memory | **Running** | `nixos-hindsight`, [deploy/hindsight](deploy/hindsight/README.md) |
| Founder approval queue (Todoist) | **Running** | Host worker and T3 spool, [setup](docs/FOUNDER-APPROVAL-QUEUE.md) |
| Daily private recovery | **Running** | 03:17 UTC capture to a private Docker Hub repository, [runbook](docs/DOCKERHUB-RECOVERY.md) |
| Main-branch CI to VPS deploy | **Running** | `ci.yml` and a restricted `nixos` SSH forced command, [delivery](docs/OS-DELIVERY.md) |
| `main` ruleset, auto-merge and the `founder-approval` environment | **Active** | Agents open PRs with the founder's GitHub identity ([policy](docs/AUTHORITY.md)) |
| Twenty CRM | **Stopped** since 2026-12-19 | State kept under `twenty/` and in every backup until the founder decides on a CRM |
| Hermes | **Retired** on 2026-12-19 | Container, images and code removed. Its last state is in the backups of 2026-12-17 and 2026-12-19 |
| Paperclip | **Retired** in 2026-11 | State archived and captured in recovery |

Founder-only steps are one Todoist task in the private approvals project. Completing that task authorizes nothing by itself.

## Your own server

A teammate can run their own agent server on their own VPS, without Docker, as the Linux user `<name>-nixos`. It starts on the label `agent:<name>`, so several people work the same repositories in parallel. In a clone of this repository, ask your agent to "use the install-nixos skill" ([the skill](.agents/skills/install-nixos/SKILL.md)).

## Operate

- [Deployment and inputs](deploy/README.md) · [T3 container](deploy/t3/README.md) · [VPS access and CI/CD](docs/OS-DELIVERY.md)
- [Authority and change governance](docs/AUTHORITY.md): what agents do autonomously and what the founder executes
- [Recovery](docs/DOCKERHUB-RECOVERY.md): capture, verification, and restore on a new host
- [Emergency disable](docs/runbooks/EMERGENCY-DISABLE.md) and [provider login recovery](docs/runbooks/PROVIDER-AUTH-RECOVERY.md): operator runbooks
- [Hetzner move](docs/SCALE-READINESS.md): readiness, purchase steps and the cutover runbooks

```bash
ssh -l nixos vps 'sudo -n /usr/local/sbin/nix-os-deploy status'   # deployed revision
ssh -N -l nixos -L 3773:127.0.0.1:3773 vps                        # T3 at http://127.0.0.1:3773
```

**Emergency stop of all agent work.** Turn Workflows off in the T3 settings, then `docker stop nixos-t3` if needed. Native state is preserved. Never use `docker compose down -v`. The full procedure is in [Emergency disable](docs/runbooks/EMERGENCY-DISABLE.md).

## Repository layout

| Path | Role |
| --- | --- |
| `deploy/` | Compose, pins (`versions.json`), the T3 image and workflows, Hindsight |
| `scripts/deploy-os.{sh,py}` | Root deploy launcher and release application |
| `scripts/approval/` | Host worker for the founder approval queue |
| `automation/recovery/` | Hot capture, verified private publish, restore |
| `automation/risk/`, `quality/` | Pull request risk gate and lint baseline |
| `deploy/hetzner/` | Provisioning for the planned server move |
| `templates/venture-kb/` | Starting knowledge base for a venture repository |
| `.agents/skills/` | Repository skills, such as `nix-master`. The company brain reaches agents as a plugin (`its-nix/brain`), not from here |
| `.github/` | CI and deployment |

Credentials, memories, sessions and databases live in native stores on the VPS, never in Git.
