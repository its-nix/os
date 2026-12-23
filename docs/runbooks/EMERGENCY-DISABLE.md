# Emergency disable — stop agent activity fast

Check the installed recovery unit before using these instructions. Run `systemctl show nixos-recovery.service -p ExecStopPost` on the VPS. If it lists a container restart command, the host still uses cold capture. Follow the [cold-capture runbook](https://github.com/its-nix/os/blob/a1052a850b0adb595a4832238fbe6a0a5d028893/docs/runbooks/EMERGENCY-DISABLE.md) for that installation. The hot-capture procedure below applies after the new capture code and unit have deployed together.

Operator runbook. Each layer is reversible and keeps native state. Work top to bottom (least to most disruptive) and stop as soon as the situation is contained. All container state is bind-mounted under `/srv/nix-clean` on the VPS; nothing in this runbook deletes it.

SSH access is the `nixos` operator alias used by the other guides. GitHub steps use the standard `gh` CLI or the web UI.

## At a glance

| # | Layer | Stops | Reversible by |
| --- | --- | --- | --- |
| 1 | [Hold PR auto-merge](#1-hold-pr-auto-merge) | merges of the held PRs (per-PR; a sustained freeze needs more) | remove label / mark ready |
| 2 | [Stop the approval worker timer](#2-stop-the-founder-approval-worker-timer) | new Todoist approval tasks | start the timer |
| 3 | [Turn off T3 Workflows](#3-turn-off-t3-workflows) | every issue run and scheduled workflow | turn Workflows on |
| 4 | [Stop containers](#4-stop-containers) | everything | `docker start`, re-enable timers, lift the deploy pause |
| 5 | [Revoke credentials](#5-revoke-credentials-at-the-provider) | the credentials themselves | re-issue each login |

## Hard rules

- Stop containers with `docker stop` only. State survives a stop.
- **Never** `docker compose down -v`. **Never** `docker system prune` or any image/volume prune. Images are built locally and pinned; the 2026-11-25 capture failed because the host auto-pruner removed the `nixos-*` containers ([REFACTOR](https://github.com/its-nix/os/blob/05defa9/docs/REFACTOR.md)).
- Never delete or regenerate a state directory under `/srv/nix-clean` to "reset" anything.
- Credential revocation (layer 5) is the last resort: it breaks recovery until each login is re-issued.

## 1. Hold PR auto-merge

Convert each affected PR to a draft, disable native auto-merge if armed, and label it so its owner can see the hold. Verify draft state and an empty auto-merge request before treating the PR as frozen.

```bash
gh pr ready <number> --undo
gh pr merge <number> --disable-auto
gh pr edit <number> --add-label hold
gh pr view <number> --json isDraft,autoMergeRequest
```

For a sustained freeze, record the repository's current auto-merge setting and disable it with `gh api -X PATCH repos/its-nix/os -F allow_auto_merge=false`. Draft already-armed PRs and verify the repository setting. A freeze covers automatic merges. If the incident requires blocking manual merges, restrict write access. Pause deployment separately in layer 4.

To resume, restore the recorded repository setting, remove the hold, and mark each PR ready. Its owner verifies the local review for the current base and head and re-arms auto-merge behind required CI.

## 2. Stop the founder approval worker timer

The host timer polls the founder-task spool that T3 writes to and creates Todoist tasks. Stopping it freezes the queue; already-spooled requests stay pending, and completing a task never executes anything by itself ([FOUNDER-APPROVAL-QUEUE](../FOUNDER-APPROVAL-QUEUE.md)).

```bash
sudo systemctl stop nixos-approval.timer              # pause now
sudo systemctl disable --now nixos-approval.timer      # also keep it off across reboot
```

- Stopping the timer does not stop a worker run the timer already triggered. The service is a short oneshot (`TimeoutStartSec=75s`, `scripts/approval/nixos-approval.service`) that only reconciles the spool into Todoist tasks: a run in flight is safe to wait out, and `sudo systemctl stop nixos-approval.service` ends it — interrupted or not, the next run reconciles by action id and duplicates nothing.
- **Verify**: `systemctl is-active nixos-approval.timer nixos-approval.service` — both print `inactive`.
- **Resume**: `sudo systemctl enable --now nixos-approval.timer` (or `start` if still enabled). The worker reconciles existing requests by action id, so nothing is duplicated.

## 3. Turn off T3 Workflows

Turn Workflows off in the T3 settings ([deploy/t3](../../deploy/t3/README.md)). Runs pause where they are, and no new issue run or scheduled workflow starts. Agent threads a person started by hand keep running until layer 4.

- **Verify**: the T3 Workflows page shows no run as active.
- **Resume**: turn Workflows on again. Paused runs continue where they stopped.

The Twenty CRM is stopped since 2026-12-19 and has no layer of its own. The deploy stops any Twenty container that runs, and the nightly capture refuses while one runs. Never start it.

## 4. Stop containers

Pause recovery and deploys before stopping the runtimes.

**The recovery timer.** The 03:17 UTC hot capture leaves containers running. Failed attempts retry every 15 minutes, up to three attempts in 2 hours.

```bash
sudo systemctl disable --now nixos-recovery.timer   # pause now, stay off across reboot
systemctl show nixos-recovery.service -p ActiveState -p SubState --value   # a capture the timer already triggered keeps running
```

- A stopped timer leaves a capture already in flight running. To stop an active attempt or cancel a pending retry during an emergency, use `sudo systemctl stop nixos-recovery.service`. The hot unit leaves containers alone when stopped.
- For a canary on the deployed hot unit, pause scheduling with `sudo systemctl stop nixos-recovery.timer` and wait for any active attempt to finish. Stop the service if a retry is pending. Record `docker inspect -f '{{.State.StartedAt}}' <container>` for each `nixos-*` container. Run `sudo systemctl start nixos-recovery.service`. Check that the container list and start times match, `last-success.json` has advanced with a verified digest. Resume scheduling with `sudo systemctl enable --now nixos-recovery.timer`.

**The GitHub deploy.** Do not disable the whole `ci` workflow: that also stops PR CI, including the `verify` check the merge ruleset requires, so every open PR stalls. Pause the deploy job itself. It runs only for `main` (push, schedule, manual dispatch) inside the `vps` GitHub environment (`.github/workflows/ci.yml`), which gives two levers:

- First record the environment's current protection so resume can restore it exactly: `gh api repos/its-nix/os/environments/vps > vps-environment-before.json` (keep it off the repo). Then require an approval in that environment (repo Settings → Environments → `vps` → Required reviewers). The gate is only as strong as its approvers: any listed reviewer can release a deploy, and administrators can when admin bypass is allowed. For the incident, set the reviewers to the founder alone and turn off admin bypass (in the same settings page: "Allow administrators to bypass"), then verify both with `gh api repos/its-nix/os/environments/vps`. Agents open PRs with the founder's GitHub token, so if agent access is the suspected problem this gate is not containment: revoke the token (layer 5). Disabling the workflow is not containment either: the same token can re-enable it. Every deploy — merge-triggered, the scheduled 05:17 UTC reconcile, a manual dispatch — then waits for an approval you simply do not grant, and PR CI is untouched. The same gate can be set through the environments REST API (verify the exact call before use).
- Cancel deploy runs already queued or in progress — they serialize in the `nix-os-vps` concurrency group (`cancel-in-progress: false`), so cancel each:

```bash
# every run not yet completed: queued, in_progress, waiting (environment gate), pending, requested
gh run list --workflow ci --branch main --limit 50 --json databaseId,status,event \
  -q '.[] | select(.status != "completed")'
gh run cancel <run-id>
```

- On the VPS, confirm remote deploy work has drained before stopping containers. A deploy runs `compose up`, which restarts what you stop. `deployment-attempt.json` alone is not enough: a deploy that was dispatched but is still waiting for `/run/lock/nix-os-deploy.lock` leaves the previous attempt's `healthy` or `failed` visible. Check for any process holding or waiting on the deploy lock: `sudo fuser -v /run/lock/nix-os-deploy.lock` must list nothing (a waiter opens the lock file before it blocks, and the recovery capture and approval worker use the same lock; do not use `pgrep -f deploy-os`, which also matches reviewer prompts that mention the file), and `sudo cat /srv/nix-clean/deployment-attempt.json` must not read `"status": "deploying"`. A cancelled GitHub run may leave the remote deploy executing; trust these checks, not the run state. If one is running, let it finish, then re-check both.
- Deploys restart stopped containers; that is why this pause comes before the runtimes. Disabling the whole workflow (Actions → disable workflow) remains the blunt last resort — it stops PR CI too.

**The runtimes.**

```bash
docker stop --time 90 nixos-t3
docker stop --time 90 nixos-hindsight
```

- `--time 90` matches the deploy's own stop grace; T3 shuts down gracefully inside it. A forced kill after the timeout still loses no state.
- **Verify**: `docker ps --filter name=nixos-` lists nothing running.
- **Resume**: once the repository-level merge freeze is verified (layer 1), start the runtimes with `docker start nixos-hindsight nixos-t3`. Then `sudo systemctl enable --now nixos-recovery.timer` — `Persistent=true` makes a missed 03:17 window fire the capture immediately on activation, so enable it only with the stack running — and lift the GitHub deploy pause above. The reviewed alternative to all of it is one deploy of current main, which starts and health-checks the whole stack.
- Stopped containers and everything on disk survive. Unpushed commits in T3 worktrees are only at risk on host loss, not on a stop.

## 5. Revoke credentials at the provider

For a pre-cutover host or recovery image, treat `reviewer/secrets/app.pem` and the logins under `reviewer/home` as exposed until revoked. Delete the App registration or its signing keys in the organization's GitHub App settings and revoke the dedicated sessions at their providers. Once the replacement deployment is healthy, stop and remove the old `nixos-reviewer` container and verify it is absent with `docker ps -a --filter name=^/nixos-reviewer$`.

Last resort: this breaks the stack until each credential is re-issued. Do it when a credential itself is the incident (leak, compromise). Rotate, then use [PROVIDER-AUTH-RECOVERY](PROVIDER-AUTH-RECOVERY.md) to restore logins.

| Credential | Where it lives | Revoke at the provider | Resume |
| --- | --- | --- | --- |
| Founder GitHub token (used by agents and the orchestrator for PRs) | `gh` logins on the operator's machine and any agent environment the founder signed in | GitHub → Settings → Developer settings → revoke the personal access token(s), and Settings → Applications → revoke the `gh` CLI OAuth grant; run `gh auth status` on each machine that held it | verify revocation: `gh api user` with that token must return 401 and an attempted `gh pr merge` must fail; then sign in again with a new token |
| Todoist API token (founder account) | `/srv/nix-clean/todoist/token` (root-only) | revoke the token in Todoist settings; also remove the file on the VPS | provision a fresh token via operator-controlled transfer and run the worker check ([FOUNDER-APPROVAL-QUEUE](../FOUNDER-APPROVAL-QUEUE.md)) |
| Harness logins (Claude Code, Codex, OpenCode, Antigravity, Grok) | `t3/home` | sign out / revoke the device at each provider | [PROVIDER-AUTH-RECOVERY](PROVIDER-AUTH-RECOVERY.md) |

## What each layer leaves behind

Every layer above is a pause. The approval spool, T3 threads, Hindsight memory and all logins stay under `/srv/nix-clean` and keep being captured by the recovery image once its timer runs again.

Resume in this order:

1. Re-issue revoked credentials: provider logins and the Todoist token ([PROVIDER-AUTH-RECOVERY](PROVIDER-AUTH-RECOVERY.md)).
2. Confirm the merge freeze is the repository-level one: `gh api repos/its-nix/os -q .allow_auto_merge` prints `false` (layer 1). Then start the containers (layer 4 resume), or run a single deploy of current main, which starts and health-checks the whole stack.
3. Re-enable the host timers: the approval timer (layer 2), then the recovery timer — `Persistent=true` makes a missed 03:17 window fire the capture immediately on activation, so enable it only with the stack running.
4. Lift the GitHub deploy pause (layer 4): restore the `vps` environment's protection exactly as `vps-environment-before.json` recorded it — the full required-reviewer list (re-add any you removed, drop any you added), the wait timer and the admin-bypass setting — then fetch `gh api repos/its-nix/os/environments/vps` and compare `protection_rules` and `can_admins_bypass` field by field with the snapshot. Or re-enable the `ci` workflow if it was disabled outright.
5. Turn T3 Workflows on again (layer 3).
6. Lift the merge freeze (layer 1): set repo auto-merge back to the value recorded before the freeze (`-F allow_auto_merge=<recorded value>`, verify it), then unhold and mark ready each PR.
