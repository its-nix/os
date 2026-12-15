# Hetzner cutover and rollback

This runbook moves Nix OS from Hostinger to the new Hetzner host and lists every way back. It puts the [rehearsal requirements](../superpowers/plans/2026-12-05-hetzner-cutover-rehearsal.md) into order and links to the procedures that already exist instead of copying them. The state of each workload, and the check that proves it moved, is listed in [`inventory.json`](../../deploy/hetzner/inventory.json).

**Rules for the whole window:**

- Hostinger stays intact and paid until sign-off (step 6). Nothing in this runbook deletes Hostinger state.
- Only one host may run services at a time. A host is **fenced** when CI is disabled with no run in flight, its timers are disabled, the cron jobs on the writer list are removed and its `nixos-*` containers are stopped. Host monitoring and workloads that are not moving keep running.
- Fence the other host before starting services anywhere.

**Status:** draft. The first real run of steps 1 and 3 is the cutover itself, because the rehearsal starts nothing. Correct this page from what step 1.4 finds before the window opens.

## 0. Before the purchase (no cost)

| Check | Done when |
| --- | --- |
| Restore rehearsal on Hostinger | Passed on 2026-12-13 ([observed status](../DOCKERHUB-RECOVERY.md#observed-status--2026-12-13), [CEO action 1](../SCALE-READINESS.md)) |
| Boot record | `apply --boot-record` needs a local VM boot and tailnet-join record at most 14 days old ([CEO action 2](../SCALE-READINESS.md), [format](../../deploy/hetzner/README.md#provision)). Not done yet: no record exists, and a boot with a tagged key is still needed |
| Monthly drive copy | The CEO has a copy on their own drive ([procedure](../DOCKERHUB-RECOVERY.md#monthly-copy-to-your-own-drive)) |
| Tailnet policy | `tag:nix-os` is restricted as in [CEO action 6](../SCALE-READINESS.md) |
| CI reaches the tailnet | Not done yet. Today `ci.yml` deploys over public SSH, but the new host accepts SSH only on `tailscale0`. This needs its own reviewed PR, owned by the operator: the deploy job joins the tailnet with an ephemeral tagged identity ([CEO action 6](../SCALE-READINESS.md), [plan: Network](../superpowers/plans/2026-12-05-hetzner-cutover-rehearsal.md#network)) |
| Decisions | Algua and `nixvert-validation`: move or stay ([CEO action 8](../SCALE-READINESS.md)). A move needs its own steps, written from their `inventory.json` entries: state, timers, and for Algua ports 443 and 80 through a reviewed change |
| Writer list | On Hostinger, a read-only inspection lists every writer, with the exact command that stops it and the one that starts it again. The writers are: host crontabs, venture loops ([pause each venture](EMERGENCY-DISABLE.md#3-pause-each-venture)), in-container Hermes cron ([pause Hermes cron](EMERGENCY-DISABLE.md#4-pause-remaining-hermes-cron-jobs)), T3 sessions, Hindsight extraction, Twenty sync and the Hermes Discord gateway. Mark which pauses are stored in state, because those travel with the capture. Mark which writers cannot be held while `nixos-hermes` runs: the Discord gateway answers until its container stops ([EMERGENCY-DISABLE](EMERGENCY-DISABLE.md#4-pause-remaining-hermes-cron-jobs)). Record the current `venture.py status` and each profile's `cron list`. Done when every writer has a stop command, a start command and a verify command. List the host cron jobs that move; `/opt/server/monitoring/health-monitor.sh` stays (`inventory.json`) |
| No container pruner | On Hostinger, nothing can remove stopped `nixos-*` containers. Check every crontab, `/etc/cron.d` and `health-monitor.sh`: only `docker builder prune` may run. The system prune was removed on 2026-11-25 ([refactor log](../REFACTOR.md)) |
| Operator | Name the administrator account that runs the root steps on each host |
| Rollback limit | The CEO accepts the limit in writing: until the open item in step 5.4 is closed, a rollback after real writes can go back only to Hostinger's state at cutover (step 2.5). A Hetzner capture proves the data was kept but cannot yet be started safely. If Hetzner is lost before then, that cutover state is the fallback. The CEO also accepts that the Discord gateway answers real users from the first start on Hetzner, before the checks pass (step 3, known risk) |
| Approval | The CEO approves the purchase (cx33, backups off, €12 cap) and, separately, the pre-cutover snapshot |

**Go/no-go:** every row is done, including the CEO's written acceptance of the rollback limit. If any row is not done, do not buy.

## 1. Build the host (Hostinger untouched)

1. After approval, the CEO supplies the read-write Hetzner project token and a single-use `tag:nix-os` node key through secret file delivery ([CEO actions 5 and 6](../SCALE-READINESS.md)). Run `apply` ([provision](../../deploy/hetzner/README.md#provision)). In the web console, check that `hcloud server reset-password` works.
2. Confirm that the operator Mac sees the host as `tag:nix-os` and Online. Record the host's SSH key from the web console's first-boot output, not from a scan, as the future `VPS_KNOWN_HOSTS` value. Record the real `server describe`, firewall and `tailscale status` JSON as fixtures.
3. Bootstrap as in [one-time operator setup](../OS-DELIVERY.md#one-time-operator-setup): the `nixos` key, sudoers, the launcher and the source link. For the CI key, authorize the **same** CI public key that Hostinger uses, so `VPS_SSH_KEY` never changes. Sign in to Docker Hub with a **Read & Write** token, and write `/etc/nixos/recovery.env` as in [operator installation](../DOCKERHUB-RECOVERY.md#operator-installation). Install no units yet.
4. Rehearse on Hetzner, using only the Docker Hub image and code from Git. Hetzner backups and snapshots are not used, and **nothing is started**: the restore holds live credentials. The new host has no receipt and no live state, so the [restore proof](../DOCKERHUB-RECOVERY.md#prove-a-restore-without-touching-live-state) changes in four places:
   - set `image` to the digest in Hostinger's `/var/lib/nixos-recovery/last-success.json`;
   - use the readback from the source link created in step 3;
   - count the restored `state/` directory with `--work` set to a private scratch directory;
   - on Hostinger, take a `count --live` report at about the same time. Run `compare --drift-percent 10 <Hostinger live report> <Hetzner restored report>`, live report first.

   Sample `df` every 10 seconds. Build the T3 image. If less than 15% of the disk stays free, stop. The options are then a temporary Hetzner Volume, which is billed outside the cap and needs its own CEO approval, or a new server decision.
5. Run the host gates in the rehearsal plan's ["Host and tooling"](../superpowers/plans/2026-12-05-hetzner-cutover-rehearsal.md#host-and-tooling) section. They cover effective users and sudo grants, root key login over the tailnet, a record of who has access, `sshd -T`, the metadata rules after a Docker restart, and `sar -u`. The `reset-password` check can only run on a bought server, so it runs in step 1.1, after `apply`, and not before.
6. Delete the rehearsal restore and scratch. Confirm that no `nixos-*` container exists and that `/srv/nix-clean` holds nothing but `installed-inputs.json`. Then take the manual Hetzner snapshot, under its own CEO approval, because it is billed outside the cap. The snapshot is a safety net only, never part of a restore proof.

**Go/no-go:** the readback passes, the T3 image builds, the host gates pass and the snapshot exists. If any of them fails, fix the cause and repeat the failed step (4 to 6). If the snapshot is not approved, stop here. Hostinger keeps serving.

## 2. Freeze (start of the cutover window)

1. The CEO approves the window ([CEO action 9](../SCALE-READINESS.md)). Request it in these words: "I approve, from the freeze until sign-off: disabling and re-enabling `ci.yml`, and retargeting the `vps` environment, as the cutover and rollback steps of this runbook require. I understand that while `ci.yml` is disabled, PR checks (including the required `verify`) and the 05:17 reconcile do not run, so open PRs stall. This approval ends at sign-off, and I can withdraw it at any time." This approval covers nothing else. These remain separate CEO decisions: the snapshot, any Volume, any Docker Hub token change, the Algua ingress and DNS change, accepting a data loss in a rollback, a rollback after sign-off, and the Hostinger renewal or cancellation. Run `gh workflow disable ci.yml` and confirm that no run is in flight.
2. Open the **Hostinger log**, the window log for this freeze. A later rollback appends to a **Hetzner log**, and a retry appends to the same log rather than opening a new one. Every undo below names its log. Record the running `nixos-*` container names and the current `VPS_HOST` and `VPS_KNOWN_HOSTS` values.
3. On Hostinger, stop every writer from the step 0 writer list while the containers stay up, and log each undo. Run `systemctl disable --now nixos-approval.timer nixos-recovery.timer`, which also survives a reboot. Save each crontab to a file, then remove only the jobs on the writer list. `health-monitor.sh` and the jobs of workloads that are not moving stay. Capture and the live count both need the containers running.
4. With T3 sessions stopped, confirm that every T3 worktree is clean, every local branch is pushed and no stash remains. T3 repositories, worktrees and stashes are not in the recovery image.
5. Run one final capture by hand: `systemctl start nixos-recovery.service`. It must exit 0, and the `started_at` in `/var/lib/nixos-recovery/last-success.json` must be later than step 3. Note that receipt's digest. If the capture fails, run `systemctl stop nixos-recovery.service`, so that its automatic retry cannot run, and resume Hostinger. In a rollback, a failed capture or gate leads to "Hetzner broken" instead.
6. Straight after it, count the live state: `python3 -I /opt/nix-clean-source/automation/recovery/readback.py count --root /srv/nix-clean --live --out <report>`. Copy the report to Hetzner. It holds counts only, no contents.
7. Stop the logged `nixos-*` containers on Hostinger. Leave them in place, because they are the rollback. Hostinger is now fenced.

The counts catch missing rows and files, not content changed in place. Stopping every writer in step 3 is what prevents a write after the capture. The Discord gateway is the exception, because it runs until step 7. Post a maintenance notice in Discord before step 3. A message answered between steps 5 and 7 adds Hermes rows, so the zero-drift compare in step 3.1 fails and the window is retried.

**Go/no-go:** every writer is stopped, logged and verified with its verify command (`venture.py status` shows every venture `paused`, `cron list` shows every job paused), the capture is fresh, the report is on Hetzner and Hostinger is fenced. Otherwise, resume Hostinger.

**Resume Hostinger** (used by every abort and rollback):

1. Fence Hetzner, if it has run anything.
2. Set `VPS_HOST` and `VPS_KNOWN_HOSTS` back to the logged Hostinger values.
3. On Hostinger, start only the containers in the Hostinger log. If one is missing, run the deploy launcher instead, as in step 3.5. Then undo every line of the Hostinger log, and run `systemctl enable --now` for both timers.
4. Run `gh workflow enable ci.yml` and `gh workflow run ci.yml`. The main deploy must succeed against Hostinger.

## 3. Move

1. On Hetzner, restore the digest from step 2.5 into a new empty directory ([restore steps](../DOCKERHUB-RECOVERY.md#restore-on-a-replacement-vps), extraction only). Count the restored `state/` where it was written: `readback.py count --root <restore>/state --work <private scratch> --out <report>`. The count reads the `compose.json` beside it. Then run `readback.py compare <Hostinger report> <Hetzner report>`, without `--drift-percent`, because writers were stopped before the capture. The comparison must pass before anything moves or starts. If it fails, nothing has started on Hetzner: resume Hostinger. To try again later, repeat from step 2.1.
2. On a second attempt after a rollback, first remove the stopped `nixos-*` containers on Hetzner (`docker rm`), so that step 3.5 creates them fresh. Move the existing `/srv/nix-clean` aside, whether it is the bootstrap root or an earlier attempt (never delete it), so that the destination does not exist, and run `mv <restore>/state /srv/nix-clean`. `APPROVAL-RESTORE-HOLD` moves with it. Copy the Todoist token from Hostinger with mode `0600`, because captures exclude it.
3. Install the units without enabling them. From [operator installation](../DOCKERHUB-RECOVERY.md#operator-installation), run only the unit and configuration install. Skip the first publication (`--create-repository`) and the `enable --now` line. From the [queue runbook](../FOUNDER-APPROVAL-QUEUE.md#first-activation-on-the-vps), run the install and `worker.py --check`, and skip `enable --now`.
4. Reconcile the hold against Todoist and the CEO ([approval queue in recovery](../DOCKERHUB-RECOVERY.md#credentials-in-the-private-image)), then remove it.
5. Start the services with the deploy launcher on the moved root: `sudo -n /usr/local/sbin/nix-os-deploy <main SHA>`. No old containers exist on Hetzner (step 3.2 removed any), so every container is created fresh. The launcher starts the CRM only when `twenty/ENABLED` exists. Never start from the restore's `compose.json`, because its bind paths point at the restore directory. Hostinger is fenced, so exactly one Discord gateway runs.
6. Set `VPS_HOST` and `VPS_KNOWN_HOSTS` to Hetzner. `VPS_SSH_KEY` stays as it is. Run `gh workflow enable ci.yml` and `gh workflow run ci.yml`, and the main deploy must succeed against Hetzner.
7. Run `systemctl enable --now` for both timers on Hetzner. Install only the host cron jobs that the writer list marks as moving.
8. Run the first Hetzner capture by hand: `systemctl start nixos-recovery.service`. Check its receipt as in step 2.5. Then run the unchanged [restore proof](../DOCKERHUB-RECOVERY.md#prove-a-restore-without-touching-live-state) on Hetzner. It reads Hetzner's own receipt and live state. This proves that Hetzner's captures keep the data. It does not yet make them a rollback point (step 5.4).
9. Re-clone the T3 repositories from GitHub, because captures leave `t3/work` empty. Undo every other pause stored in state from the Hostinger log, such as Hindsight extraction, so that the checks can run. The Discord gateway has no pause. It is live from step 3.5, and the maintenance notice from the freeze stays posted until the go/no-go passes. Venture loops, Hermes cron and Twenty sync stay paused until the go/no-go passes. Their pauses travelled with the capture.
10. Only if Algua moves: under the CEO's separate approval of the ingress and DNS change ([CEO action 9](../SCALE-READINESS.md)), carry out its move steps from step 0. Record the old DNS A records for rollback.

**Go/no-go:** all of these hold:

- containers are healthy;
- every `verify` check in `inventory.json` for a moved workload passes;
- the T3 repositories are present;
- the first Hetzner capture and its restore proof pass;
- a test approval appears exactly once. Use [Acceptance H](../FOUNDER-APPROVAL-QUEUE.md#acceptance-h-after-deploy) with a venture ID that is not in the venture registry, because `approval.py` refuses requests from a paused venture;
- Discord answers once;
- Hindsight's extraction login and API key work;
- the deploy succeeds.

**Known risk:** the Discord gateway has no pause and answers real users from step 3.5 on. The only controls are the maintenance notice and reading the Discord history before a rollback (step 4).

The checks run with automation still paused. Their test work, such as one task per harness, does not count as real writes. On any failure, roll back. When everything passes, undo every pause stored in state, from the Hostinger log: venture loops, Hermes cron and Twenty sync. Then confirm that their status matches what the writer list recorded.

## 4. Rollback

The operator decides on rollback when a go/no-go check fails, or at any time when the CEO asks. **First, always:** run `gh workflow disable ci.yml` and confirm that no run is in flight.

Then decide which case applies. Hetzner has taken **real writes** if, since its services started, any of these happened there: an approval was processed, a Discord message was answered, T3 or Hermes did work, or Twenty synced. The test work from the step 3 go/no-go does not count. A deploy does not count either, because it changes code, not state. If you are unsure, treat it as written. The gateway is live from step 3.5, so read the Discord history since then before you choose "no real writes": any reply to a non-test message is a real write.

**No real writes yet:**

1. Fence Hetzner.
2. Close the test approval in Todoist by hand, and note the test message, so that Hostinger does not act on them again. Hostinger's state is exactly as captured in step 2.5.
3. Resume Hostinger.

**Real writes, Hetzner healthy:**

1. On Hetzner, repeat steps 2.2 to 2.7, writing to the Hetzner log. If its capture or a gate fails, go to "Hetzner broken". Stop every writer, check the T3 worktrees, capture with the same freshness check, and copy a `count --live` report to Hostinger. Then stop the containers. Hetzner is now fenced.
2. On Hostinger, check that at least 15 GB is free, or the peak measured in step 1.4 if that is larger. Restore that digest into a new empty directory and count its `state/` as in step 3.1. Run `readback.py compare <Hetzner report> <Hostinger report>`.
   - If it fails, change nothing further and tell the CEO. To retry, start the logged Hetzner containers with timers and CI still off, then repeat steps 1 and 2. The Discord gateway answers again while they run, which the next compare detects as before. Otherwise, the CEO must first choose and accept the loss of every write made on Hetzner, as in "Hetzner broken" step 3. Then use "Old Hostinger state after real writes" below.
   - If it passes, move Hostinger's current `/srv/nix-clean` aside (never delete it), and move the restored `state/` into its place. Copy the Todoist token back with mode `0600`. Reconcile and remove `APPROVAL-RESTORE-HOLD` as in step 3.4.
3. On Hostinger, remove the logged stopped containers (`docker rm`), so that the deploy creates them fresh on the new state. That is the force-recreate. Then run the deploy launcher as in step 3.5.
4. On Hostinger, re-clone the T3 repositories as in step 3.9. The restored state carries the pauses from the Hetzner log: undo them. Then resume Hostinger, steps 2 to 4. Its containers already run, and step 3 undoes the Hostinger log and enables the timers.

**Real writes, Hetzner broken:** capture refuses while a required container is down.

1. Fence Hetzner. If it is unreachable, power it off in the Hetzner console. It then stays off until it has been fenced from the Hetzner rescue system: disable its timers, remove its cron jobs and set its containers to `restart: no`, because `unless-stopped` containers come back on boot.
2. First try to repair Hetzner, keeping CI and timers off. If it was powered off, fence it from the rescue system first, then boot it. Restarting `nixos-hermes` resumes the writers whose pauses were undone after the go/no-go. That is acceptable only because Hostinger stays fenced. If the repair works, use "Hetzner healthy" instead.
3. If the repair fails, the CEO chooses. **Accept** the loss of every write since step 2.5, and continue with "Old Hostinger state after real writes". Or **decline**: Hetzner stays fenced with its state untouched, and services stay down until it can be repaired. If Hetzner proves unrecoverable, the cutover state is the only fallback, as accepted in step 0.

To find the newest good Hetzner capture later, take its digest from Hetzner's `last-success.json` if the disk is readable, for example from the Hetzner rescue system. Otherwise, use a tag dated after the cutover that passes `verify`. The newest tag alone is not enough, because a failed run can push a tag, and a tag may be Hostinger's.

A nightly Hetzner capture is **not yet a usable restore point** (step 5.4). It carries no pauses, and the pause commands need running containers. Starting it would let cron, ventures, Twenty sync and the Discord gateway repeat work before anyone can pause them. The Hetzner capture stays in Docker Hub for a later, deliberate recovery.

**Old Hostinger state after real writes:** Hostinger's state is older than the outside world. Before any timer or writer resumes:

1. Create `/srv/nix-clean/APPROVAL-RESTORE-HOLD`.
2. Reconcile the outbox, queue and receipts against Todoist and the CEO, as in step 3.4, then remove the hold.
3. List the Discord messages that Hetzner already answered, so that Hostinger does not answer them again.
4. Resume Hostinger, with one exception: in its step 3, leave the venture, Hermes cron and Twenty sync lines of the Hostinger log un-done. Check Kanban and venture work against GitHub (pull requests, branches) and the CRM, and mark what Hetzner already did. Only then undo those three lines.

**In every case, if step 3.10 ran:** stop Algua on Hetzner, set the DNS A records back to the recorded Hostinger values and start Algua on Hostinger.

**Rollback is done when** Hostinger's containers are healthy, Hetzner is fenced (or powered off and not yet fenced, and kept off), every line of the Hostinger log is undone, the state-stored pauses from any Hetzner log are undone on Hostinger (the Hetzner log's host lines are never undone on Hetzner), exactly one approval worker and one Discord gateway are running, and a main deploy succeeds against Hostinger. The logins must also work: one reply from each model provider and harness, one Hindsight extraction and a read-only `gws` call. A login rotated on Hetzner can leave Hostinger's older copy invalid. Fix failures with [provider auth recovery](PROVIDER-AUTH-RECOVERY.md). Until then, keep going with the steps above. Hetzner's state stays in place until the CEO decides.

## 5. After cutover

1. Keep the step 1.6 snapshot. After sign-off the operator deletes it by hand. Nothing automated deletes it, and this deletion never applies to a host.
2. Run the token check on Hetzner. The Read & Write token must fail to change the immutable-tags setting. Test repository deletion only against a disposable private repository, with a token of the same permissions, and never against `nixos-recovery` ([status](../SCALE-READINESS.md)).
3. Leave Hostinger running and paid. It stays fenced, so a reboot cannot start a second worker.
4. **Open item, owned by the operator, due before sign-off (about 2027-01-28), with a checkpoint on 2027-01-21:** make a Hetzner capture startable without repeating work. If this is not proven by the checkpoint, ask the CEO about the shortest Hostinger renewal then, not at the deadline. Write and review a way to hold venture loops, Hermes cron, Twenty sync and the Discord gateway before the first start of a restored capture. Then prove it on Hetzner in an isolated restore, with outbound network blocked. Record the result here.

**Go/no-go:** the settings change is refused, and the deletion attempt on the disposable repository is refused. A failed check does not undo the cutover. If the settings change goes through, the CEO reduces the token on Docker Hub (a CEO action, as on 2026-12-14), and the check is repeated. If deletion goes through, stop and tell the CEO. Treat the backup history as unprotected until the CEO decides on a fix, for example a token scoped to the one repository.

## 6. Sign-off (about 14 days after cutover)

The CEO may cancel Hostinger only after all of these: the open item in step 5.4 is closed (writers can be held before a Hetzner capture first starts, and this is proven), 14 daily captures from Hetzner, one isolated restore of a Hetzner capture that passes the readback, and silent health runs. Hostinger renews on 2027-01-31 ([CEO action 4](../SCALE-READINESS.md)). If sign-off fails, keep Hetzner running and fix the cause, or roll back (step 4). If sign-off cannot finish before then, renew for the shortest term offered rather than shorten the sign-off. A renewal is a cost, so it needs the CEO's approval, and so does the cancellation.
