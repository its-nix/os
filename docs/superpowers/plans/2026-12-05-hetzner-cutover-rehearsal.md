# Hetzner cutover rehearsal (increment 2)

Increment 1 ships provisioning as code (`deploy/hetzner`). This increment adds state readback, verified restoration and the cutover and rollback procedure. It ships only after a rehearsal against a real restore. The rehearsal needs no purchase: run it first as an isolated restore on Hostinger into a fresh directory with no network ([Prove a restore without touching live state](../../DOCKERHUB-RECOVERY.md#prove-a-restore-without-touching-live-state)), then on the first Hetzner host.

The ordered steps are in the [cutover and rollback runbook](../../runbooks/HETZNER-CUTOVER.md).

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
- Boot the rendered cloud-init once in a local Ubuntu 24.04 VM and validate it with `cloud-init schema`. Check the effective sshd settings with `sshd -T`. Confirm that sysstat and unattended-upgrades are active and that `sar -u` returns samples, and reboot once after `package_upgrade`.
- Confirm both metadata rules after `systemctl stop docker && systemctl start docker`.
- The "not found" lines are recorded in [`fixtures/hcloud-1.72.1-not-found.json`](../../../deploy/hetzner/fixtures/hcloud-1.72.1-not-found.json). Before any rerun of `apply`, record the real `server describe -o json` of the new host (including `backup_window` with backups off), its firewall JSON and `tailscale status --json` with the peer's tags. Replace the assumed shapes in the test fake with them. This is a gate: no rerun of `apply` against the new host counts as evidence until the fake is rebuilt from those fixtures.
- Gate before `apply`: on a Hetzner server, confirm in the web console that `hcloud server reset-password` works on the image, because break-glass access depends on it.
- `peer_online` counts exactly one online peer whose `HostName` is the host name and which carries the tag. It assumes Tailscale suffixes only the DNS name (`nix-os-1-1`) on a collision and keeps `HostName`. In the VM, join a second node with the same name and record both `HostName` and `DNSName`. If `HostName` also changes, match the tag plus the first DNS label instead.
- Run a post-boot assertion script in the VM: `sshd -T`, `getent group docker` (with `nixos` a member), the metadata `iptables -C` rules, `ufw status`, and the consumed auth key. Record the minimum Tailscale version that supports `--auth-key=file:`, next to hcloud 1.72.1.
- Join the VM with a `tag:nix-os` key and confirm that the operator machine's `tailscale status --json` shows that tag on it. Then write the JSON boot record that `apply --boot-record` checks ([format](../../../deploy/hetzner/README.md#provision)).
- On the cx33, check free space before the restore and record the peak disk use during it (`df`, sampled every 10 seconds). If the peak leaves less than 15% of the 80 GB free, stage the restore through a temporary Hetzner Volume or reopen the server type decision. A Volume is billed outside the server cap, so it needs its own CEO approval first.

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

### Off-host copies (Hetzner backups are off)
- Restore the Hetzner host using only the Docker Hub recovery image, then rebuild the host from code. No Hetzner backup or snapshot may be used in this proof. Correction (2026-12-13): an earlier version of this plan also named Google Drive copies. No such copy exists; Docker Hub is the only off-host copy.
- Confirm that a faulty or malicious capture run cannot delete or overwrite the Docker Hub history. Partly done (still a gap): on 2026-12-13 the repository's tags were made immutable ([recovery](../../DOCKERHUB-RECOVERY.md#protection-of-the-backup-history)). On 2026-12-14 the host's token was shown unable to turn the setting off, and the oldest capture was recorded (2026-11-10). Not yet tried: whether the token can delete the whole repository. Still to do: confirm it cannot. On Hetzner, sign in with a Read & Write token only and repeat both checks.
- Second copy: the CEO decided on 2026-12-13 to keep a monthly copy on their own drive. Take the first one before cutover.
- Take a manual snapshot before cutover, under its own CEO approval, because it is billed outside the server cap. After sign-off the operator deletes that snapshot by hand. Nothing automated deletes it, and this never applies to a host.

### Rollback
- Known limit, to be accepted by the CEO before purchase ([runbook](../../runbooks/HETZNER-CUTOVER.md) step 0): when Hetzner is healthy, rollback after real writes uses a fresh Hetzner capture. When Hetzner is broken, rollback goes back only to Hostinger's cutover state, until a restored Hetzner capture can be started without repeating work (runbook step 5.4).
- Before resume: disable both Hetzner timers (approval and recovery) as well as the containers, so two approval workers never run. Account for writes on Hetzner after the services started.
- After resume: capture on Hetzner while it runs, then stop **all** `nixos-*` containers. Move Hostinger's state aside (never delete it), restore, compare and force-recreate.
- Check free disk space before restoring on the 96 GB Hostinger host.
- Sign-off before the CEO may cancel Hostinger: 14 days of daily captures from Hetzner, one isolated restore of a Hetzner capture, silent health runs.

### Network
- CI joins the tailnet before `VPS_*` is retargeted. It uses `tailscale/github-action` with an ephemeral tagged OAuth client, and an ACL limited to `tcp:22` on the host tag.
- Algua's public ingress needs `443` (and `80` for HTTP-01) in both the Hetzner firewall allow-list and ufw, as part of the CEO's Algua decision.
