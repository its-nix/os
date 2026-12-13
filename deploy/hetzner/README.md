# Hetzner host

This directory provisions the next Nix OS host on Hetzner Cloud. Hostinger stays in service, and no code here deletes, resizes or cancels either host. The resize and snapshot steps below are run by hand by an operator, each under a new CEO approval.

The CEO deferred the purchase on 2026-12-05. The provisioning flow has passed fixture tests. On 2026-12-06, with hcloud 1.72.1 and a read-only project token, `hcloud server list`, `server-type describe` and `image describe` showed an empty project, the cx33 price recorded in `host.json` and an available `ubuntu-24.04`. `describe` of absent resources gave the exact "not found" lines kept in [`fixtures/hcloud-1.72.1-not-found.json`](fixtures/hcloud-1.72.1-not-found.json). Those lines and the price are the only live evidence kept in the repository. The disk figures below are operator-reported. `provision.py plan` is offline and was only rendered. A one-off check of the rendered configuration with `cloud-init schema` on Ubuntu 24.04 is not recorded as evidence here, so it is repeated in the rehearsal. Host boot, restore on Hetzner and cutover still require the [rehearsal](../../docs/superpowers/plans/2026-12-05-hetzner-cutover-rehearsal.md).

| File | Role |
| --- | --- |
| `host.json` | Server, firewall, labels and the measured sizing behind the choice |
| `cloud-init.yaml` | Base host: Docker with BuildKit, sysstat, swap, key-only SSH, root-only metadata access, Tailscale from its signed apt repository, tailnet-only ufw, then the tailnet join |
| `provision.py` | `plan` (offline) and `apply` (idempotent, total-cost-capped, drift-refusing) |
| `policy.py`, `clients.py` | Pure spec, approval, cap and drift checks; thin `hcloud` and `tailscale` wrappers |
| `inventory.json` | Every Hostinger workload, credential (by reference) and external dependency, and how each moves |
| `fixtures/` | Real `hcloud` output recorded with a read-only token, which tests check the code against |

## Sizing

Measured on Hostinger from nine days of 10-minute sysstat samples:

- CPU peaked at 69% of 2 vCPUs, about 1.4 vCPU (p95 23%).
- Memory peaked at 49% of 8 GB, about 4 GB.
- The disk holds 61 GB. On 2026-12-06, `docker system df` showed 27 GB reclaimable: 18.5 GB of unused images, 2.6 GB of unused volumes and 6 GB of build cache.

This host is a **lean coordinator**: Hermes leads, T3 orchestration, Hindsight and timers. Builds, tests and inference go to the GPU rig and other tailnet machines. The choice is `cx33` (4 vCPU, 8 GB, 80 GB). It keeps today's memory, doubles the vCPUs, and should hold the state that remains after pruning at about 40% of its disk. That is an estimate of about 34 GB (61 GB used minus 27 GB reclaimable), to be confirmed after the rehearsal prune. Prune images and build cache before the rehearsal restore, and alert on disk use.

A restore needs more than the resting state. It holds the downloaded and extracted recovery image, new Docker layers and the 4 GB swap file at once. The rehearsal therefore checks free space before the restore and records the peak disk use during it. If the peak would leave less than 15% of the 80 GB free, the restore stages through a temporary Hetzner Volume, or the host is not cx33. The primary IPv4 is covered by a fixed margin (`ipv4_allowance_eur`), not read live.

On 2026-12-06, `hcloud server-type describe cx33` listed €9.99 gross per month in fsn1, or €10.99 with the IPv4 allowance. That fits the recommended €12 cap, and a test keeps the recorded price and the cap in step.

Hetzner backups are **off**. Recovery uses the daily state capture to the private Docker Hub repository, and the host is rebuilt from code. That repository is the only off-host copy today; nothing copies the capture to Google Drive. The rehearsal must prove a restore from that copy alone.

Snapshots are taken by hand before cutover, an OS upgrade or a resize. They fall outside the approval cap and are billed per GB per month until deleted, so:

- Label each one: `hcloud server create-image --type snapshot --label managed-by=deploy-hetzner --description "<reason>" <server>`.
- The operator who takes a snapshot deletes it once the change is signed off.
- The rehearsal sign-off checks that `hcloud image list --type snapshot --selector managed-by=deploy-hetzner` is empty.

Growth:

- Resize in place to `cx43` when CPU busy or memory stays above 70% for a week, measured with `sar -u` and `sar -r` on this host.
- Upgrade CPU and RAM only with `--keep-disk`, so a downgrade stays possible. The disk then stays at 80 GB.
- For disk above 70% for a week (`df`), add a Hetzner Volume. A resize without `--keep-disk` also grows the disk, but rules out a later downgrade. Restore peaks are handled by the rehearsal check above, not by this rule.
- Buy a separate machine only for a measured bottleneck that other tailnet machines cannot absorb.
- One approval names one server, and its cap covers **every** server labelled `managed-by=deploy-hetzner`. A resize or a second server therefore needs a new approval whose cap covers the new total.

## Network and access

- Docker publishes container ports through its own iptables rules, which bypass ufw. For published ports, the Hetzner firewall is the only public guard.
- ufw allows every port on `tailscale0`. Inside the tailnet, the ACL for `tag:nix-os` is the real gate.
- The Hetzner firewall admits only Tailscale (UDP 41641) and ICMP. `provision.py` refuses any other inbound rule. Public ingress, such as Algua's HTTPS, needs a reviewed change to that allow-list, to ufw and to DNS.
- The intended operator login uses the key in `host.json` as root over the tailnet. Check the image’s effective users, sudo grants and SSH key access in rehearsal. The restricted CI key and deploy launcher come from the [one-time bootstrap](../../docs/OS-DELIVERY.md#one-time-operator-setup).
- Only root may reach the metadata service, which keeps serving the user-data and its consumed auth key:
  - an `OUTPUT` rule covers host-network services such as Hermes;
  - `DOCKER-USER` covers bridged containers;
  - members of the `docker` group, including `nixos`, are root-equivalent and count as root here;
  - the rule unit follows Docker through restarts and fresh starts. The rehearsal confirms both rules after `systemctl stop docker && systemctl start docker`.
- sysstat collection is turned on after the package installs, because its install defaults to off. The rehearsal confirms `sar -u` returns samples, since the cx43 resize rule depends on them.
- The join script shreds `/root/.tailscale-authkey`, which is best-effort on a journaling filesystem. Copies of the consumed key remain in cloud-init's root-only stores, such as `/var/lib/cloud/instance/user-data.txt`, and in the metadata service. The key is single-use and expires within a day, so the residue cannot join another node. The rehearsal confirms the key is consumed.
- The join script runs last. When the host is online, its own steps have succeeded: the metadata rules are active, Tailscale is installed and ufw is enabled. Package state and the effective sshd settings are checked in the rehearsal.
- The RTX 5070 Ti machine (tailnet node `pop`) is reached over the same tailnet. No public port is opened for inference.
- CI deploys still reach Hostinger over public SSH. The CI tailnet join is part of the next increment.

### Break-glass access

If the host is not online on the tailnet, `apply` says so on every run. Rerunning `apply` never buys a second server, but it cannot repair a host whose join failed, because cloud-init runs only once.

The first purchase is also the first time `apply` sees real server and tailnet JSON. Only the "not found" lines are recorded fixtures. Before treating a "not online" or drift refusal after the first purchase as a failed host, check by hand:

- `tailscale status --json` on the operator machine: is the host online, and does it carry `tag:nix-os`?
- `hcloud server describe <name> -o json`: compare `backup_window` and `public_net.firewalls` with what `apply` expects.

If the host is healthy and only the shape differs, record that output as a fixture and fix the code through a reviewed PR before rerunning.

The join script enables ufw before `tailscale up`. This is an accepted trade-off. The Hetzner firewall already blocks public SSH. ufw is a second guard in case that firewall is detached or edited, and it closes the host before any service starts. The cost is that a failed join leaves only the web console, as described below.

1. Revoke any unused auth key in the Tailscale admin console.
2. Run `hcloud server reset-password <name>` and log in through the Hetzner web console. This is the only route once ufw is enabled, which it is whenever the failure happened at the join step itself, such as an expired or consumed key.
3. Read `/var/log/cloud-init-output.log`. Then write a new single-use key to `/root/.tailscale-authkey` (mode 0600) and run `/usr/local/sbin/nix-join-tailnet` again.
4. Only when `ufw status` in the console shows "inactive" can a temporary public SSH rule help: `hcloud firewall add-rule nix-os-host --direction in --protocol tcp --port 22 --source-ips <your-ip>/32`. Remove it afterwards, because the next `apply` refuses the firewall until you do.

## Provision

**Before the first `apply`, boot the rendered cloud-init in a local Ubuntu 24.04 VM and complete a successful tailnet join.** The join script has not booted yet, and a failed join leaves a billed host reachable only through the web console. This is the rehearsal's first check. `apply` guards it against a stale or failed rehearsal. When `apply` would buy a server, it refuses without a matching `--boot-record <file>`, a JSON object the operator writes after the VM boot:

```json
{"cloud_init_sha256": "<printed by provision.py plan>", "image": "ubuntu-24.04", "tailnet_joined": true,
 "tag_seen_from_operator": "tag:nix-os", "nixos_in_docker_group": true, "booted_on": "2026-12-20"}
```

`apply` refuses a record made from an older `cloud-init.yaml`, another image or tag, a failed join, a tag that the operator machine could not see, or a boot more than 14 days old. The post-purchase join check reads tags from the operator's own `tailscale status`, so it fails if the ACL hides the tag. `apply` prints the record's SHA-256. The record is still the operator's own statement, so it catches a stale or failed rehearsal but cannot prove the boot happened. It is operator discipline, not a control, and it is in addition to the CEO's token, approval and cap. The CEO decided on 2026-12-06 to keep it as a required purchase precondition. Reruns against an existing server skip it. The approval file is unsigned, so the CEO supplies it or confirms its `approval_ref`.

Before issuing the node key, verify the effective inbound and outbound ACLs for `tag:nix-os` as specified in the [CEO actions](../../docs/SCALE-READINESS.md#ceo-actions). The operator checks this policy before running `apply`.

Operator checklist, in order:

1. Verify the `tag:nix-os` ACLs.
2. Render the VM user-data with a test key carrying `tag:nix-os`, under its own hostname, for example `TAILSCALE_AUTHKEY_FILE=<test key file> python3 -I deploy/hetzner/provision.py render-vm --hostname nix-os-vm --out <new file>`. This uses the same template, so the boot record's hash matches. The hostname cannot be the real host's, so the test node never blocks the purchase.
3. Boot that user-data in a local Ubuntu 24.04 VM. Confirm the tag is visible in the operator's `tailscale status --json`, confirm that `id -nG nixos` in the VM lists `docker` (the record's `nixos_in_docker_group`), and write the boot record. Save that `tailscale status --json` output as a fixture: it shows the `HostName`, `Online` and `Tags` shapes that the post-purchase join check relies on.
4. Delete the VM, its user-data file and its tailnet node.
5. Issue the single-use node key for the real host. Do not change the tailnet ACL between step 3 and `apply`. The join check reads tags from the operator's own `tailscale status`.
6. Run `apply`.
7. Whatever `apply` reports, confirm the host by hand: it is online and tagged in `tailscale status --json`, `ssh root@nix-os-1` works over the tailnet, and `hcloud server describe nix-os-1 -o json` shows the approved type, location and firewall. Save that JSON as a fixture.

```bash
python3 -I deploy/hetzner/provision.py plan          # offline: print the ordered checks and hcloud commands
HCLOUD_TOKEN_FILE=~/.config/nix/hcloud-token TAILSCALE_AUTHKEY_FILE=~/.config/nix/ts-authkey \
  python3 -I deploy/hetzner/provision.py apply --approval ~/.config/nix/hetzner-approval.json \
  --boot-record ~/.config/nix/hetzner-vm-boot.json
```

`apply` takes these steps:

1. Checks that the local Tailscale is running and logged in, and that no peer already uses the host name.
2. Reads live list prices for every managed server and refuses if the monthly total exceeds the approved cap. The total covers servers, their backups and IPv4 only, not volumes, snapshots or traffic beyond the included allowance. It also lists any leftover labelled snapshots, which are billed outside the cap.
   Before buying a new server, it checks the boot record.
3. Runs `hcloud` with an empty temporary config, so only the given token is used.
4. Describes every resource before creating anything. An existing key, firewall or server that differs from the spec is refused, never adopted: that covers type, location, image, labels, rules and attached firewalls. The one exception is backups: if the spec has them on and the server has them off, `apply` turns them on, so a rerun can finish an interrupted run. The cap already counts them. The shipped spec has backups off, and a server with unapproved backups on is refused. A resource counts as absent only on hcloud's exact not-found line, recorded from hcloud 1.72.1, such as `hcloud: Server not found: nix-os-1`. Any other error or wording stops the run, so a changed CLI cannot make `apply` buy a duplicate.
5. Ends every run by confirming that the server is online on the tailnet.

The rerun and drift checks match the server, firewall and `tailscale status` JSON shapes assumed by the test fake. They are unproven until the rehearsal records real fixtures.

Every run, including a rerun that only checks the join, needs an unexpired approval, the token file and a `tskey-auth-` key file. For an existing server the key is validated but never sent, because user-data only goes into `server create`. Keep the key file until `apply` reports the host online, then delete it. A later rerun may use a fresh, unused key file or an expired placeholder in the same format. Delete the local token file once the rehearsal has passed.

To resize:

1. Get a new approval for `cx43` whose cap covers the new total.
2. Announce the downtime. Hermes, T3 orchestration, the timers and the approval worker are offline until power-on, typically a few minutes.
3. Run `hcloud server shutdown <server>` and wait until `hcloud server describe <server>` shows `off`. Use `poweroff` only if the shutdown hangs.
4. Take a labelled snapshot.
5. Run `hcloud server change-type --keep-disk <server> cx43`. This changes CPU and RAM only, so a downgrade stays possible.
6. Run `hcloud server poweron <server>`.
7. Update `server_type` in `host.json` through a reviewed PR. The PR also updates the tests that pin the shipped `cx33` spec and its cap.
8. Rerun `apply` with the new approval. It must report no drift and the host online on the tailnet.

Until `host.json` matches the server, `apply` refuses the server as drift. To add a second server, copy `host.json` with a new `name` and pass it with `--spec`. It may reuse the key and firewall only if their labels match exactly. The approval file stays outside Git. The auth key must be a node key (`tskey-auth-…`) that is single-use, pre-approved, carries the spec's `tailscale_tag` (`tag:nix-os`) and expires within a day. With any other tag the join check refuses after the server is already billed, so the operator checks the key's tag when issuing it. The approval holds only the CEO's decision. Its `monthly_cap_eur` covers servers, their backups and IPv4. It excludes snapshots and volumes, which `apply` lists but does not cap:

```json
{"server_name": "nix-os-1", "server_type": "cx33", "location": "fsn1", "monthly_cap_eur": 12,
 "approved_by": "founder", "approval_ref": "<Todoist task or message link>", "expires": "2026-12-31"}
```

## CEO actions

Use the [scale-readiness CEO actions](../../docs/SCALE-READINESS.md#ceo-actions) for purchase, tailnet, recovery and migration decisions.
