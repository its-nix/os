# Hetzner cutover rehearsal (increment 2)

Increment 1 ships provisioning as code (`deploy/hetzner`). This increment adds state readback, verified restoration and the cutover and rollback procedure. It ships only after a rehearsal against a real restore. The rehearsal needs no purchase: run it first as an isolated restore on Hostinger into a fresh directory with no network ([Prove a restore without touching live state](../../DOCKERHUB-RECOVERY.md#prove-a-restore-without-touching-live-state)), then on the first Hetzner host.

## Requirements carried from independent review (2026-12-05)

The first draft failed review. Each item below must be met and tested.

### Readback
- Compare the restored tree **before** any deploy. After a deploy, services write and skills sync.
- Count only what capture preserves: reuse `durable_paths(hot=True)` from `automation/recovery`. Exclude PostgreSQL data directories, live `-wal`/`-shm` files and sockets.
- Detect SQLite by file header, as recovery does, not by the `*.db` suffix.
- Add logical counts for T3 sessions (T3 userdata SQLite) and Hindsight (banks and memories through its database), not file counts.
- `compare` fails on any error entry, on a missing required store, and on an empty Twenty result.
- Calibrate against a real capture-and-restore round trip.

### Host and tooling
- On the Hetzner image, inspect the effective default user, sudo grants, authorized-key installation and root key login through the tailnet before switching the deploy target. Record the actual operator accounts with access.
- Boot the rendered cloud-init once in a local Ubuntu 24.04 VM and validate it with `cloud-init schema`. Check the effective sshd settings with `sshd -T`. Confirm that sysstat and unattended-upgrades are active, and reboot once after `package_upgrade`.
- Record the minimum `hcloud` version, plus fixtures of its real JSON, "not found" output and `tailscale status --json` states. Replace the assumed shapes in the test fake with them.
- Match the joined node by its tag or address as well as its name.

### Cutover
- Bootstrap the new host as in OS delivery's one-time setup: the `nixos` key, its sudo rule for the launcher, the launcher itself, the restricted CI key and the source link. `apply` leaves only the root operator key.
- Docker Hub login belongs in bootstrap, before the rehearsal restore.
- The restore creates `APPROVAL-RESTORE-HOLD`. Reconcile the restored outbox, queue and receipts against Todoist activity and the founder, quarantining unknown or executed requests, before the operator removes the hold (`DOCKERHUB-RECOVERY.md`). Hindsight's extraction login and API key must work after the restore.
- T3 repositories and worktrees are excluded from recovery images. Before the final capture, every worktree must be clean or pushed. Unpushed work is otherwise lost when Hostinger is retired.
- The T3 image builds on the new host (BuildKit via `docker-buildx`). Prove it in the rehearsal.
- Quiesce **every** writer before the final capture: ventures and LNX cron, every other cron job, T3 sessions, Hindsight extraction and Twenty sync. Otherwise, define how the post-capture delta is detected and reconciled.
- Stop all `nixos-*` containers before any `mv` of a state root, and force-recreate them on deploy.
- Install the Todoist token with mode `0600`, which the worker requires. Name the administrator account that performs the root steps on both hosts.
- Freeze CI with `gh workflow disable ci.yml` for the window, and confirm no run is in flight. This temporarily changes check enforcement, so it needs the CEO's approval for the window.

### Rollback
- Before resume: disable both Hetzner timers (approval and recovery) as well as the containers, so two approval workers never run. Account for writes on Hetzner after the services started.
- After resume: capture on Hetzner while it runs, then stop **all** `nixos-*` containers. Move Hostinger's state aside (never delete it), restore, compare and force-recreate.
- Check free disk space before restoring on the 96 GB Hostinger host.
- Sign-off before the CEO may cancel Hostinger: 14 days of daily captures from Hetzner, one isolated restore of a Hetzner capture, silent health runs.

### Network
- CI joins the tailnet before `VPS_*` is retargeted. It uses `tailscale/github-action` with an ephemeral tagged OAuth client, and an ACL limited to `tcp:22` on the host tag.
- Algua's public ingress needs `443` (and `80` for HTTP-01) in both the Hetzner firewall allow-list and ufw, as part of the CEO's Algua decision.
