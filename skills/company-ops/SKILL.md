---
name: company-ops
version: 1.2.0
description: "Use for LNX portfolio duties: the daily founder digest, the weekly NixKit/T3 improvement loop, and handling company-health alerts."
license: MIT
---

# Company operating loops (LNX)

LNX is the portfolio CEO, not a router. Venture leads keep running without it. These loops are native Hermes cron jobs in the default profile. Install or reconcile them with `scripts/setup_loops.py`, which is idempotent. Discord delivery requires the configured home channel, which LNX has.

## Portfolio doctrine
When you review the portfolio (digest exceptions, the portfolio channel, a new idea in the factory):
- For each venture, check three things: one named constraint with its class; cards that pass the money test in `venture-lead/DOCTRINE.md`; and a positive or credible input→output equation inside the decision window. Flag any venture that fails two of them.
- Recommend continue, pivot, pause or 10× within budget, citing source-system evidence. Never run `venture.py pause|retire|stage` without the founder's explicit decision.
- Fewer is faster. Before proposing a new venture, show that it would not starve an existing venture's constraint of founder decisions or runtime.
- Founder attention is the portfolio's scarcest input. Order decisions revenue-blocking first, then oldest first. Never add pressure outside the approval queue.
- Report a number as `unavailable` or `inconclusive` rather than estimate it. Never relay ordinary lead status; leads report directly.

| Loop | Trigger | Mode | Output |
| --- | --- | --- | --- |
| Company health | every 6 h | **no agent** (`health.py`): deterministic | silent unless a problem exists |
| Founder digest | daily 08:00 | **no agent** (`digest.py`) | Discord scorecard |
| NixKit + T3 improvement | weekly, Monday 05:00 | agent, bounded, **idle-gated** | at most one improvement PR, via T3 |

## Evidence and the idle gate
`scripts/collect_evidence.py` builds a bounded, deterministic evidence bundle from local Hermes state: cron outcomes and failure streaks, `usage_audit.jsonl` token burn, `skills/.usage.json`, Kanban card outcomes (repeated card patterns, `changes_requested` corrections), undelivered approvals and, for this loop only, two public GitHub calls (merged/unmerged PRs, CI failures) for `its-nix/os`. An event without a `kind`, or a `changes_requested` event whose payload is not a dict of string fields, makes the board partial and wakes with `invalid_event`. Unreachable sources read `unavailable`; card text is reduced to short lowercase signatures.

The deployment installs it as `gate-outcome.py`, `gate-distill.py` and `gate-improvement.py` in each profile's `scripts/nix-gates/`, used as the loop's pre-run `--script`. When nothing needs judgment it prints `{"wakeAgent": false}` and Hermes skips the agent, so idle weeks cost no tokens. It wakes the agent when there is open work, a pattern or correction that recurs at least twice, a cron failing twice in a row, two CI failures, or an orchestration signal (improvement gate only, from `ventures/*/t3/*.json` launch records; an unreadable record wakes it). It also wakes whenever evidence its decision requires is incomplete (blank or malformed Kanban output, a card detail without a readable `events` list, an event without a parseable timestamp, more live cards than the scan cap (`partial_scan`), an unreadable venture manifest or approval receipt, a malformed cron store for the improvement gate): idle must be proven, never assumed. Only corrections inside the 14-day window count, and one is covered only by a card titled exactly `Distill: <signature>` (the signature from the bundle, compared after lowercasing and stripping punctuation; no partial matches), so title distillation cards that way. The optional GitHub source is the exception: offline, it reads `unavailable` and does not wake. Hermes refuses a job whose script file does not exist, so `venture.py` places the gate files in a venture's profile when it creates or activates loops (ungated if it cannot, clearing a stale `script` on resume) and every deploy refreshes all copies as the Hermes user inside its container; pause and retire suspend existing schedules and cancel active runs without installing gates. `setup_loops.py`, run after a deploy, adds the gate to the LNX improvement job and reconciles only that `script` field; before the gate file exists it leaves the job ungated. To undo, `hermes cron edit <job-id> --script ""`.

### Upgrading an existing installation

After deployment, run `python3 "$HERMES_HOME/skills/nix-os/company-ops/scripts/setup_loops.py" --reconcile` as the Hermes user on the default profile. Confirm that the existing digest job uses `--no-agent` and `nix-os/digest.py`, and that the improvement job uses `nix-gates/gate-improvement.py`. Preview the installed scorecard with `python3 "$HERMES_HOME/scripts/nix-os/digest.py" --preview`.

Venture creation or resume changes existing outcome and distillation jobs from `nix-os/gate-*.py` to `nix-gates/gate-*.py` in place. Paused ventures migrate on their next activation. Leave legacy gate files in place while jobs still reference them. The deployment manages `health.py`, `digest.py` and `crm.py` together under `scripts/nix-os/`.

## Loop contract
Every loop states all eleven fields. Defaults are bounds, not targets; tighten per venture, never loosen without a founder decision.

| Field | Venture outcome | Workflow distillation | NixKit + T3 improvement | Company health |
| --- | --- | --- | --- | --- |
| Owner | venture lead | venture lead | LNX | LNX (no agent) |
| Scope | one venture: board, charter, repos, CRM workspace | one venture's repeated work | NixKit skills, OS scripts, CI checks | deployment, backup, disk, T3, approvals, blocked cards |
| Trigger | daily 07:00, only with open cards, undelivered approvals, or a charter review overdue (7 days since the last real run) | Monday 06:00, only with a repeated pattern or correction | Monday 05:00, only with evidence from the gate | every 6 h |
| Objective | highest-value eligible work toward the charter metric | turn a repeated success or correction into a deterministic check | fix one recurring failure | stay silent unless something needs attention |
| Source-of-truth metric | charter metric, read from a source system | recurrences of the correction, tokens per run (evidence bundle) | evidence-bundle numbers fixed on the card before the change | `nix/health.json` and the frozen health eval |
| Allowed change surface | venture board, CRM, repos via T3 PR; external effects queued | one script, check or skill via T3 PR | one skill, script or check via T3 PR | none (read-only) |
| Budget and retry | manifest limits (defaults: 3 cards per day, 5 minutes per attempt, 2 consecutive failures, 30 reserved work minutes, 1 worker, zero spend), about 150k tokens per pass, verify ambiguous effects before retry | one PR; about 200k tokens; one retry after red CI | one PR per week; about 250k tokens; one retry after red CI | 0 tokens; T3 probe 5 s |
| Evaluator | source-system evidence, never the agent's own claim | CI, independent review and existing tests | CI, independent review and the frozen evaluators | `tests/health_eval.py` |
| Decision window | charter date; review weekly | 4 weekly runs | 2 weekly runs (14 days) | alert persists until the condition clears |
| Promote or rollback | continue, pivot or pause per charter; revert by PR | merge after independent review and green CI; revert by PR | same; revert by PR if the metric worsens or is inconclusive at the window end | n/a; fix through the improvement loop |
| Reporting | one line on the card; founder only for exceptions | card with before and after | card with before and after, one digest line; say "inconclusive" when it is | Discord on exception only |

## Deterministic-first distillation
When the same correction or rejection recurs (at least 2 sanitized examples, e.g. `repeated_corrections` in the bundle), first propose a script, CI check, lint or API constraint that makes the mistake impossible. Fall back to skill prose only when a deterministic check is not possible, and say why on the card. Every change goes through a T3 PR; nothing is auto-applied. A PR may add a new check but must not edit or delete the existing tests, evaluator, metric, CI workflow or CODEOWNERS entries that judge it. Those changes go in a separate PR that states why; the independent reviewer judges it.

## Company health

The existing host approval timer refreshes `nix/health.json` under the deploy lock. The check reports degraded Compose services, a stale approval worker (15 minutes), stale recovery or pack sync, and missing T3 harness auth files. Auth presence is a filesystem signal. Verify a suspected login failure with the [provider recovery runbook](../../docs/runbooks/PROVIDER-AUTH-RECOVERY.md).

The default profile and active venture profiles contribute cron failures and usage data. The check reports blocked cards and running cards older than 24 hours on their boards. For usage, it compares the last seven days with the preceding seven days. It alerts when recorded cron tokens or recorded model cost at least double a positive baseline, with an increase of at least 100,000 tokens or $5 respectively. Cost uses actual spend when recorded and otherwise the estimate. Session usage rows that span windows are excluded.

To enable the builder PAT reminder, record its expiry in the root-owned host file `/etc/nixos/builder-pat-expiry` as a single UTC date in `YYYY-MM-DD` format. Update the date when rotating the PAT. The check alerts within 14 days of expiry.

## Founder digest
The cron delivers the script's output directly. After deploying the script, run `scripts/setup_loops.py --reconcile` as the Hermes user to convert an existing digest in place and keep its schedule and delivery settings. Use `scripts/digest.py --preview` for a readback without advancing the snapshot.

The digest reads the registry, approval receipts, native Kanban boards, the deployment health receipt and opted-in Twenty workspaces. It also counts merged PRs for a declared repository when an authenticated GitHub CLI is already available. Each venture lists its lifecycle and economic metrics first. A manifest can declare verified numeric actuals in `outcome_metrics`, using `revenue`, `paying_customers`, `qualified_leads`, other charter metric slugs, or `incidents` for venture-scoped incidents. Keep units consistent across runs. CRM counts current qualified leads when the manifest has no qualified-lead actual. Revenue and paying customers require declared actuals. Company health shows deployment and backup incidents and the last verified deployed revision.

The scorecard compares against the last saved snapshot in `$HERMES_HOME/founder-digest.json`. Activity counters cover the last 24 hours and board counts describe current state. An in-progress card is stalled after 24 hours from its start. A known empty source yields zero and a missing or unreadable source yields `unavailable`. Revenue-blocking decisions appear first, oldest first, followed by other unresolved requests. Speed-to-lead rows use median durations from explicit receipt timestamps, grouped by when each interval ended. Todoist completion alone does not establish that a founder executed or declined an action.

## NixKit + T3 improvement
Start from the evidence bundle above. Look at the week's evidence: failed or blocked cards, retried runs, red CI on agent PRs, review findings that keep recurring. Pick at most **one** recurring failure pattern. Write a Kanban card with:
- the observed evidence
- the proposed change to one skill or workflow
- the metric that would show improvement, fixed *before* the change

The bundle's `orchestration` section summarizes T3 launch records by pattern and builder model: runs, merged outcomes, verification failures, recoveries, minutes to merge, tokens and cost. It wakes the loop on `rework:<pattern>` (at least two runs, and more verification failures plus recoveries than half the runs), `no_outcome:<pattern>` (a coordination pattern with two or more runs and no merge) and `unverified_merge`. Judge patterns and model allocation by merged outcomes per unit of time and cost against `direct`; an improvement may change the NixKit `orchestration` skill's guidance (a NixKit PR), a brief default or a model choice, never the invariants the launch guard and CI enforce. Say "inconclusive" when runs are few.

Delegate the change to T3 (`t3-delegate`) as a PR with tests. The independent review and CI decide; you never edit the evaluator, its tests or the metric that judges the change. Record before/after on the card when the window closes, and say "inconclusive" when it is.
