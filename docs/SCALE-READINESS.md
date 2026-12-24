# Scale readiness

The CEO's 2026-12-05 mission asks the OS to be ready to run Mint, an autonomous app factory, with minimal CEO intervention. This page maps each requirement to what exists, what ships disabled, what is missing and what waits on the CEO. It is the running record for that work and the base of the final readiness report. **Mint is not provisioned until the CEO starts it through LNX.**

Each row has one status:

- **verified**: checked live, with the evidence recorded in the linked file or ledger.
- **built, off**: merged and tested, not enabled on the host.
- **gap**: still to build.
- **CEO**: blocked on a founder action listed below.

## Phase 1: infrastructure

| Requirement | Status | Where | Next step |
| --- | --- | --- | --- |
| Hostinger audit: load, workloads, credentials, external dependencies | verified | [`inventory.json`](../deploy/hetzner/inventory.json), measured 2026-12-05 | Refresh at cutover |
| Sizing: CPU and memory | verified | Nine days of sysstat (CPU peak 1.4 vCPU, memory peak 4 GB) and the CEO's lean-coordinator role (2026-12-06) give `cx33`. The resize rule is in [sizing](../deploy/hetzner/README.md#sizing) | Re-measure on the new host |
| Sizing: disk | gap | 61 GB used. On 2026-12-06, `docker system df` showed 27 GB reclaimable: 18.5 GB of unused images, 2.6 GB of unused volumes and 6 GB of build cache. A full prune leaves about 34 GB; pruning only the images leaves about 42.5 GB. Both are operator-reported. The cx33 disk is 80 GB and does not grow with a `--keep-disk` resize | Rehearsal prune, then record restore peak disk use against the 15% headroom gate |
| Automated, price-capped provisioning | CEO | [`provision.py`](../deploy/hetzner/README.md#provision): dry-run plan, drift refusal, total-cost cap, tailnet join check. Tested against a fake CLI only | Purchase approval and token |
| Capacity to add infrastructure when justified | built, off | One approval per named server; the cap covers every server labelled `managed-by=deploy-hetzner`. Snapshots and Hetzner Volumes fall outside that cap, so each needs its own CEO approval | New approval per server, snapshot or volume |
| No premature Hostinger teardown | built, off | Nothing here deletes, resizes or cancels a host; cancellation stays a CEO action after sign-off | Sign-off rules in the rehearsal increment |
| Secure networking and least privilege | built, off | Tailnet-only firewall and ufw, no Tailscale SSH, root-only metadata access. Checked statically by tests; cloud-init has not booted yet | Boot once in a local VM, then apply with the first host |
| Backups and verified restoration | gap | Hetzner backups are off by CEO decision (2026-12-06). Recovery relies on the daily capture to Docker Hub plus a rebuild from code. Docker Hub is the only off-host copy; earlier versions of this page also named Google Drive, but nothing copies the capture there. Daily hot capture and isolated restore are verified on Hostinger ([recovery](DOCKERHUB-RECOVERY.md)), not yet on Hetzner | Second copy: the CEO's [monthly copy to their own drive](DOCKERHUB-RECOVERY.md#monthly-copy-to-your-own-drive) (decided 2026-12-13). The copy and the `docker load` were tested on 2026-12-14, to a local folder. The CEO takes the first real drive copy before cutover. Then the [rehearsal increment](runbooks/HETZNER-REHEARSAL.md) restores on Hetzner from the off-host copy alone |
| Capture history resists deletion or overwrite | gap | Settings change blocked; repository deletion untested. Docker Hub tags immutable since 2026-12-13. The host's token was reduced to Read & Write, and the Hub refused it a settings change (403) on 2026-12-14; repository deletion with it was not tried. 32 captures kept, oldest 2026-11-10 ([recovery](DOCKERHUB-RECOVERY.md#protection-of-the-backup-history)) | Confirm that the token cannot delete the repository; repeat the token check on Hetzner |
| State readback for restore and cutover | verified | [`readback.py`](../automation/recovery/readback.py) counts rows and files and compares them ([usage](DOCKERHUB-RECOVERY.md#prove-a-restore-without-touching-live-state)). On 2026-12-13 it passed on Hostinger against an isolated restore of that day's capture, with CEO approval ([result](DOCKERHUB-RECOVERY.md#observed-status--2026-12-13)) | Run it again on Hetzner, and without drift at the cutover |
| Cutover and rollback without state loss | gap | Requirements recorded from review | Rehearsal increment |
| CI deploys over the tailnet | gap | `ci.yml` uses public SSH today | Rehearsal increment |
| Health and utilization visibility | gap | cloud-init installs sysstat and turns its collection on. The company health loop arrives with the restore | Rehearsal increment |
| Private link to the RTX 5070 Ti (`pop`) | CEO | Node offline since early November. Verification and a benchmark are still to build once it is online | CEO brings it online, then verify and benchmark |

## Acceptance

| Acceptance item | Status | Where | Next step |
| --- | --- | --- | --- |
| Recover the full production environment on Hetzner | gap | Phase 1 above. Readback, restoration and cutover are unbuilt, so a purchase alone does not unblock this | Build the rehearsal increment; the CEO purchase, provision, rehearsal and cutover follow |
| Autonomous work through T3 | verified | The `issue-to-outcome` workflow (removed since) took issues to merged PRs on production (2026-12-18, [go-live results](refactor/PROGRESS.md#go-live-results)). The earlier Hermes `demo` lead run (2026-11-26, [ledger](https://github.com/its-nix/os/blob/05defa9/docs/REFACTOR.md#4-evidence-ledger)) is retired | Re-run on Hetzner after cutover |
| Find recurring failures and commercial misalignment in real traces | gap | Ledger removed as unused (history at `05defa9`). Money test in the retired Hermes [doctrine](https://github.com/its-nix/os/blob/ef328192006e85ac2fb6dea02a791e55a5222c34/skills/venture-lead/DOCTRINE.md), still to rewrite for T3 | T3 adapter, CEO-intervention record |
| Implement, evaluate and deploy a generalized improvement | verified | Improvement F: health check 6/15 → 15/15, deployed (2026-11-26, [ledger](https://github.com/its-nix/os/blob/05defa9/docs/REFACTOR.md#4-evidence-ledger)) | Repeat with a trace-derived improvement |
| Reject harmful regressions and roll back | gap | Regression rejection: frozen evaluator fixtures ([#113](https://github.com/its-nix/os/pull/113)) and the risk gate (`automation/risk`). Rollback was rehearsed only as an unmerged draft revert ([#117](https://github.com/its-nix/os/pull/117)); no deployed rollback is shown | Automated post-deploy measurement and a deployed rollback |
| Discover a missing capability and request minimal authorization | gap | The approval queue carries one-shot requests | Capability registry and onboarding flow |
| Resume blocked work after verified authorization | gap | Approval receipts exist; nothing resumes a card automatically | Receipt-driven resume |
| Enforce spending and permission boundaries | gap | Founder-gated actions in [AUTHORITY](AUTHORITY.md); runtimes hold no effect credentials | Standing authorizations with budget, scope, expiry, revocation and an emergency stop, enforced host-side |
| Provision a disposable venture that inherits all of this | gap | Factory create, pause, resume and retire are verified (2026-11-26); inheritance of the new parts is not | Inheritance check in the Factory |
| Shared model pool with local-first routing | CEO | Five T3 harnesses. No routing measurements | `pop` online, then benchmark |

## CEO actions

1. **Hetzner purchase:** approve a server name, type, location and monthly cap in the [approval file format](../deploy/hetzner/README.md#provision). Recommended on 2026-12-06: `nix-os-1`, `cx33`, `fsn1`, capped at €12 per month. That is a lean coordinator without Hetzner backups, resized from measurements. `hcloud server-type describe cx33` listed €9.99 gross per month in fsn1 on 2026-12-06, or €10.99 with the €1 IPv4 allowance; `apply` reads the live price again before buying. The CEO answered "not yet" on 2026-12-05, and on 2026-12-07 decided to leave Hostinger without buying Hetzner prematurely. The purchase is therefore requested only after the no-purchase work has passed: the isolated restore rehearsal on Hostinger and the local VM boot record.
2. **Purchase preconditions:** these are operator steps, separate from the approval. Before buying, `apply` needs `--boot-record`, a JSON record of a local VM boot and tailnet join. It must match the current cloud-init, image and tag, show the tag visible from the operator machine and `nixos` in the `docker` group, and be at most 14 days old ([format](../deploy/hetzner/README.md#provision)). The CEO confirmed this requirement on 2026-12-06. The node key must carry the spec's tag, `tag:nix-os`.
3. **Costs outside the cap:** a manual snapshot before cutover and any temporary Hetzner Volume for the restore are billed outside the server cap. Approve each one separately, with its own limit.
4. **Hostinger renewal:** the term renews on 2027-01-31 (CEO, 2026-12-10). The target is a purchase request around 2027-01-05, once the no-purchase work has passed, and cutover by about 2027-01-14. The sign-off, 14 days of daily captures from Hetzner after the cutover, then ends about 2027-01-28, three days before renewal. If cutover slips past mid-January, renew Hostinger for the shortest term offered rather than shorten the sign-off.
5. The Hetzner account and project exist, and a read-only project token was supplied on 2026-12-06 for inventory and pricing. After purchase approval, supply a read-write token for that project through secret delivery, and confirm the payment method.
6. Restrict `tag:nix-os` in the tailnet policy. Permit operator SSH inbound and the approved inference port on `pop` outbound. Verify effective access in both directions, including absence of broader wildcard grants. Then issue a pre-approved, single-use node key carrying `tag:nix-os`, expiring within a day. Supply it through secret file delivery for `TAILSCALE_AUTHKEY_FILE`. When CI moves, permit its ephemeral deploy identity to reach only TCP 22 on this tag.
7. **GPU node:** bring tailnet node `pop` (RTX 5070 Ti) online. The CEO confirmed on 2026-12-05 that this will happen.
8. **Docker Hub** sign-in on the new host, and a decision on whether Algua's host services and `nixvert-validation` move.
9. At cutover, approve the CI freeze window and retarget the GitHub `vps` environment after restore and readback pass. If Algua moves, approve the ingress and DNS change in that window.
