# Factory infrastructure

Infrastructure that turns Dex Horthy's talk [12 Rules for a Software Factory That Doesn't Ship Slop](https://youtu.be/-NFMsM2y0Vk) into running code. Each section is one builder's item. Anything that runs on the VPS ships disabled until an operator enables it.

## 9. Factory control plane

Talk [13:33–13:52]: one place to see incoming events, running sessions, plans, PRs in review, blocked work and the schedule.

- **Built:** a read-only aggregator plus a static page renderer in [`automation/control/`](../automation/control/README.md). It reads founder approval receipts, GitHub open PRs with their latest check runs, Kanban cards by status, Hermes cron jobs and the host health snapshot. It produces one normalized `snapshot.json` (documented schema) and a self-contained `index.html`: needs-founder (revenue-blocking first), blocked cards, PRs by review state, running sessions, incoming events, recent incidents and the schedule.
- **Placeholders:** the event-router queue and session-ledger report are consumed through JSON contracts in `automation/control/contracts.py`, with fixtures. Until those modules land, their sections show as unavailable.
- **Safety:** every source is optional and fails to `unavailable`. There are no Hermes CLI calls, Kanban SQLite is opened immutable, and private fields (approval previews and effects, card bodies, cron errors) are never copied. All HTML is escaped, with no scripts and a CSP that forbids external loads.
- **Enable:** a host systemd timer (`automation/control/systemd/`), not installed by deploy and a no-op without `/etc/nixos/control-plane.json`. It writes `/srv/nix-clean/control`. No server is included. The README lists the private viewing options for a later approved step.
- **Tests:** `tests/test_control_plane.py`.
