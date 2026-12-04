# Factory control plane

One read-only page showing what needs the founder, what is blocked, which PRs are in which review state, what is running, recent incidents and the schedule. It implements item 9 of [factory infrastructure](../../docs/FACTORY-INFRA.md#9-factory-control-plane).

**Status: shipped disabled.** Nothing runs on the VPS until an operator installs the timer (see [Enable](#enable)). No server is included.

## How it works

```text
sources.py (thin adapters, read-only)  →  normalize.py (pure)  →  snapshot.json  →  render.py  →  index.html
```

Each source is optional. A missing or broken source becomes an `unavailable` section with a short reason code, and the page says so ("kanban unavailable: wal_active") instead of showing an empty list.

| Section | Adapter reads | Never copied |
| --- | --- | --- |
| `approvals` | `<hermes_home>/ventures/*/actions/*.json` (crm-lead-ops receipts) | `preview`, `effect`, `target`, `cost` |
| `github` | `gh pr list` and `gh api --method GET …/check-runs?filter=latest` per configured repo | check summaries |
| `kanban` | `<hermes_home>/kanban/boards/*/board.json` and `kanban.db`, opened `mode=ro&immutable=1` and only while its WAL is empty | card bodies |
| `cron` | `<hermes_home>/cron/jobs.json` and `profiles/*/cron/jobs.json` | `last_error` |
| `monitoring` | `<hermes_home>/nix/health.json` (written by `deploy-os.py --refresh-health`) | — |
| `events` | event-router queue: a JSON file, or `python3 -m automation.events queue --json` once that module exists | — |
| `ledger` | session ledger: a JSON file, or `python3 -m automation.ledger report --json` once that module exists | — |

Read-only by construction: the Hermes CLI is never invoked, because its Kanban listing refreshes ready-state and can initialize databases. Files are opened without following symlinks and with a size cap. Text is reduced to one printable line of at most 120 characters, with control and bidi characters removed. A board whose WAL holds uncheckpointed data is reported unavailable rather than read stale.

Hermes v0.23 cron stores are confirmed to carry `id`, `name`, `enabled`, `state`, `paused_at`, `failure_streak` and `schedule.expr`. `last_run_at`, `last_status` and `next_run_at` are shown when present and as "unknown" otherwise.

### Sibling contracts

The event router and the ledger were still being built when this landed. [`contracts.py`](contracts.py) defines the JSON each must produce (`schema_version: 1`), and `tests/fixtures/control/raw/{events,ledger}.json` are reference examples. A payload that does not match makes that section `unavailable: contract mismatch: …`. When those modules merge, they need no change here as long as they emit the contract. Otherwise, update the contract and its fixture in the same PR.

## Snapshot schema (`schema_version: 1`)

```text
{
  "schema_version": 1,
  "generated_at": ISO 8601,
  "sections": {                          # always all seven keys
    <name>: {"status": "available" | "partial" | "unavailable", "reason": str | null, ...data}
  },
  "views": {
    "needs_founder":    [approval | pr_founder_approval],   # revenue-blocking first, then oldest
    "blocked_cards":    [{board, id, bucket, title, assignee, updated_at}],
    "ready_cards":      [same],
    "prs_by_state":     {founder_approval|changes_requested|failing|waiting|green_awaiting_merge|draft: [pr]},
    "running_sessions": [{source: ledger|kanban, id, state, title, builder, started_at, ...}],
    "incoming_events":  [pending event-router items],
    "incidents":        [{severity: high|warning, source, summary}],  # high first
    "schedule":         [cron job]                                    # enabled first, by next run
  }
}
```

Section data:
- `approvals.items[]`: `action_id, venture, status, queue_status, revenue_blocking, requested_at, age_hours, expires, delivered`
- `github.repos[]`: `repo, status, reason`
- `github.prs[]`: `repo, number, title, url, author, draft, head_sha, updated_at, review_state, checks[{name, status, conclusion, title}]`
- `kanban.boards[]`: `board, name, status, reason, counts{status: n}`
- `kanban.cards[]`: the card rows used by the views
- `cron.jobs[]`: `profile, id, name, schedule, enabled, last_run_at, last_status, next_run_at, failure_streak`
- `monitoring`: `health` (`ok`, `degraded` or `critical`), `observed_at`, `deployed_revision`, `incidents[]`
- `events`: `counts{status: n}` and `items[]` (non-routed rows)
- `ledger`: `sessions[]` with `pr_url`

The PR `review_state` comes from the latest check runs, matched to the titles in `deploy/reviewer/reviewer.mjs`:
- `Founder approval required` gives `founder_approval`, and the PR also appears under needs-founder.
- `REQUEST_CHANGES by …`, or a GitHub `CHANGES_REQUESTED` decision, gives `changes_requested`.
- Any other completed failure gives `failing`. The transient titles (`No reviewer available`, `Base moved`, `Head moved`, `Re-review requested`) are excluded, because they re-run on their own.
- A passing `verify` check (and a passing historical review check when present) gives `green_awaiting_merge`.
- Anything else gives `waiting`.

## Run locally

```bash
python3 -m automation.control --fixtures tests/fixtures/control/raw --now 2026-11-30T10:00:00+00:00 --out /tmp/cp
python3 -m automation.control --config automation/control/control.example.json --print   # live, read-only
```

## Enable

These are operator steps on the VPS. They are separate from deployment, and `deploy-os.py` neither installs nor enables the unit.

1. `install -d -o root -g root -m 0700 /srv/nix-clean/control`
2. Copy `control.example.json` to `/etc/nixos/control-plane.json`, keeping root ownership and mode 0600. Remove the `github` block if root has no read-only `gh` login. That section then shows as unavailable.
3. Copy `systemd/nixos-control-plane.{service,timer}` to `/etc/systemd/system/`, run `systemctl daemon-reload`, then run `systemctl enable --now nixos-control-plane.timer`.

The timer regenerates `snapshot.json` and `index.html` (mode 0600) every 5 minutes, with sandboxing copied from the approval worker unit. It writes only `/srv/nix-clean/control`, which is outside every container mount. To change N, edit `OnUnitInactiveSec`. To disable, run `systemctl disable --now nixos-control-plane.timer`, or delete the config file, which makes each run a no-op.

## Viewing it privately (not part of this PR)

Serving the page is a later, separately approved step. Options, in order of preference:

1. **Copy or tunnel over SSH.** `scp` the file, or use an SSH `-L` forward to a loopback-only static server started by hand for the session. This matches the existing T3 and Hermes UI tunnels in the root README.
2. **`tailscale serve` (tailnet only)** from a loopback static server. Never use Funnel, which is public. Do not reuse port 8443 or the reviewer webhook's Funnel route.
3. **Publish to a private Drive or Doc.** This needs founder approval, because it moves company state off the host.

Whatever the choice, the page must not be exposed on a public interface. It names ventures, PR titles and approval ids.
