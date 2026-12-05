# Hetzner host

This directory provisions the next Nix OS host on Hetzner Cloud. Hostinger stays in service, and nothing here deletes or cancels either host.

The CEO deferred the purchase on 2026-12-05. The provisioning flow has passed fixture tests. The rendered configuration passed Ubuntu 24.04 cloud-init schema validation, and the creation flags were checked against hcloud 1.72.1. Host boot, restore on Hetzner and cutover still require the [rehearsal](../../docs/superpowers/plans/2026-12-05-hetzner-cutover-rehearsal.md).

| File | Role |
| --- | --- |
| `host.json` | Server, firewall, labels and the measured sizing behind the choice |
| `cloud-init.yaml` | Base host: Docker with BuildKit, sysstat, swap, key-only SSH, root-only metadata access, Tailscale from its signed apt repository, tailnet-only ufw, then the tailnet join |
| `provision.py` | `plan` (offline) and `apply` (idempotent, total-cost-capped, drift-refusing) |
| `policy.py`, `clients.py` | Pure spec, approval, cap and drift checks; thin `hcloud` and `tailscale` wrappers |
| `inventory.json` | Every Hostinger workload, credential (by reference) and external dependency, and how each moves |

## Sizing

Measured on Hostinger from nine days of 10-minute sysstat samples:

- CPU peaked at 69% of 2 vCPUs, about 1.4 vCPU (p95 23%).
- Memory peaked at 49% of 8 GB, about 4 GB.
- The disk holds 61 GB, of which 18.5 GB is reclaimable images.

`cx33` (4 vCPU, 8 GB, 80 GB) would run today's load at about half its memory, but its disk is close to today's use. `cx43` (8 vCPU, 16 GB, 160 GB) is the recommendation. That rests on a **projection**, not a measurement: Mint adds concurrent T3 build worktrees, each with a harness and a toolchain. Hetzner backups add 20% to the list price and are on. The primary IPv4 is covered by a fixed margin (`ipv4_allowance_eur`), not read live.

Growth: one approval names one server, and its cap covers **every** server labelled `managed-by=deploy-hetzner`. A second server therefore needs a new approval whose cap covers the total. Re-measure with `sar -u` and `sar -r` on the new host before asking.

## Network and access

- The Hetzner firewall admits only Tailscale (UDP 41641) and ICMP. `provision.py` refuses any other inbound rule. Public ingress, such as Algua's HTTPS, needs a reviewed change to that allow-list, to ufw and to DNS.
- The intended operator login uses the key in `host.json` as root over the tailnet. Check the image’s effective users, sudo grants and SSH key access in rehearsal. The restricted CI key and deploy launcher come from the [one-time bootstrap](../../docs/OS-DELIVERY.md#one-time-operator-setup).
- Only root may reach the metadata service, which keeps serving the user-data and its consumed auth key:
  - an `OUTPUT` rule covers host-network services such as Hermes;
  - `DOCKER-USER` covers bridged containers;
  - members of the `docker` group, including `nixos`, are root-equivalent and count as root here.
- The join script runs last. When the host is online, its own steps have succeeded: the metadata rules are active, Tailscale is installed and ufw is enabled. Package state and the effective sshd settings are checked in the rehearsal.
- The RTX 5070 Ti machine (tailnet node `pop`) is reached over the same tailnet. No public port is opened for inference.
- CI deploys still reach Hostinger over public SSH. The CI tailnet join is part of the next increment.

### Break-glass access

If the host is not online on the tailnet, `apply` says so on every run. Rerunning `apply` never buys a second server, but it cannot repair a host whose join failed, because cloud-init runs only once.

1. Revoke any unused auth key in the Tailscale admin console.
2. Run `hcloud server reset-password <name>` and log in through the Hetzner web console. This is the only route once ufw is enabled, which it is whenever the failure happened at the join step itself, such as an expired or consumed key.
3. Read `/var/log/cloud-init-output.log`. Then write a new single-use key to `/root/.tailscale-authkey` (mode 0600) and run `/usr/local/sbin/nix-join-tailnet` again.
4. Only when `ufw status` in the console shows "inactive" can a temporary public SSH rule help: `hcloud firewall add-rule nix-os-host --direction in --protocol tcp --port 22 --source-ips <your-ip>/32`. Remove it afterwards, because the next `apply` refuses the firewall until you do.

## Provision

Before issuing the node key, verify the effective inbound and outbound ACLs for `tag:nix-os` as specified in the [CEO actions](../../docs/SCALE-READINESS.md#ceo-actions). The operator checks this policy before running `apply`.

```bash
python3 -I deploy/hetzner/provision.py plan          # offline: show proposed resource changes
HCLOUD_TOKEN_FILE=~/.config/nix/hcloud-token TAILSCALE_AUTHKEY_FILE=~/.config/nix/ts-authkey \
  python3 -I deploy/hetzner/provision.py apply --approval ~/.config/nix/hetzner-approval.json
```

`apply` takes these steps:

1. Checks that the local Tailscale is running and logged in, and that no peer already uses the host name.
2. Reads live list prices for every managed server and refuses if the monthly total exceeds the approved cap.
3. Runs `hcloud` with an empty temporary config, so only the given token is used.
4. Describes every resource before creating anything. An existing key, firewall or server that differs from the spec is refused, never adopted: that covers type, location, image, labels, rules and attached firewalls. Any lookup error other than "not found" stops the run.
5. Ends every run by confirming that the server is online on the tailnet.

Every run, including a rerun that only checks the join, needs an unexpired approval, the token file and a `tskey-auth-` key file. Delete the local token and key files once the host is online and the rehearsal has passed. To add a second server, copy `host.json` with a new `name` and pass it with `--spec`. It may reuse the key and firewall only if their labels match exactly. The approval file stays outside Git. The auth key must be a node key (`tskey-auth-…`) that is single-use, pre-approved, tagged and expires within a day:

```json
{"server_name": "nix-os-1", "server_type": "cx43", "location": "fsn1", "monthly_cap_eur": 25,
 "approved_by": "founder", "approval_ref": "<Todoist task or message link>", "expires": "2026-12-31"}
```

## CEO actions

Use the [scale-readiness CEO actions](../../docs/SCALE-READINESS.md#ceo-actions) for purchase, tailnet, recovery and migration decisions.
