---
name: venture-factory
description: "Use when the founder brings a new business idea, or asks to create, pause, resume, retire or inspect a venture."
license: MIT
---

# Venture Factory

Turns an idea into an approved, provisioned venture with its own accountable Hermes lead. Generic: no venture is built in, and the registry holds 0..N ventures.

## 1. Discovery (adaptive grilling)
Use the core discovery skills (`brainstorming`, grilling/spec skills when installed). Ask one question at a time, only about things the founder can decide or knows: the customer, the problem, the offer, what they will and will not do, constraints, money and time limits. Research market facts yourself rather than asking. Stop when the critical contradictions are resolved and the remaining unknowns are things only the market can answer; list those as hypotheses.

## 2. Decision package
Write two Markdown files in a scratch folder:
- **PRD.md**: ICP/customer (quantitative: budget, authority, need, timing plus yes/no binaries), problem and offer, MVP or service scope, constraints, measurable outcomes, risks, explicit unknowns, the expected constraint class (demand, supply or model), and the **first mission**: the single most important commercial or operational uncertainty (interviews, offer test, feasibility, service pilot or implementation; no universal paid-probe gate). State the money signal the mission should produce, or why there is none yet.
- **GTM.md**: acquisition hypothesis and channel, first conversion path with an education step before the ask (verifiable proof only), the input→output equation hypothesis, unit-economics hypotheses, metrics, and which external actions will need founder approval.

Decide the packs from `core, engineering, product, growth, sales, content, design, research, operations, data-ai`. Enable CRM only if the venture handles leads or customers now.

## 3. Founder strategic approval (once)
Send the founder a short decision summary: name, id, mission, packs, CRM yes/no, and links to the two files. Ask for **approve / revise / defer**. Revise loops back to discovery; defer archives the package with a note. Approval is the founder's explicit reply. Record its message link or a decision note as the approval reference. Never treat silence as approval.

## 4. Provision (idempotent)
Run inside the Hermes runtime:

```bash
python3 /opt/data/skills/nix-os/venture-factory/scripts/venture.py create --dry-run \
  --id <id> --name "<Name>" --mission "<first mission>" --approval-ref "<link or note>" \
  --prd PRD.md --gtm GTM.md --pack product --pack growth [--crm] [--repo owner/name]
```

`--prd` and `--gtm` must be non-empty files on first provisioning. A lead judges every loop against them, so a venture without them cannot measure progress. Reruns reuse the registry copies. Review the plan, then repeat without `--dry-run`. Re-running is safe. The tool:
- creates the registry entry (`$HERMES_HOME/ventures/<id>/`) with the manifest, CHARTER, PRD and GTM
- creates the lead profile `<id>` and its SOUL
- creates the named Kanban board `<id>`
- provisions `Nix/Ventures/<id>/` and its `README.md` index note via `google-drive/scripts/vault.py ensure-venture`, projecting the approved Markdown package without overwriting Drive copies and saving a redacted receipt (`knowledge-vault.json`). Each create retry checks the live path and reports `cached` during a Drive outage with verified history or `pending` if provisioning cannot be verified
- creates the daily outcome and weekly distillation loops as native cron jobs, plus the first mission card for the outcome loop to release

It refuses to adopt any pre-existing profile it did not create, so historical or legacy profiles are never reactivated. The new profile is served after the gateway reloads; the LNX/ops runbook covers this.

The OS deployment installs `venture-lead` into the new lead's `skills/nix-os/` and adds the complete NixKit core (`orchestration`, `pre-push-review` and the core Superpowers skills, read-only at `/opt/nixkit-core`) to its `skills.external_dirs`. Restart the gateway or run the next deploy so it serves the new profile. Request a CRM workspace or repository only if the manifest says it is needed.

## 5. Lifecycle
`venture.py pause|resume|retire --id <id> --reason "<why>"` and `venture.py stage --id <id> --to operating|scaling|pivoting`. Pause and retire stop the profile's Cron jobs, reclaim running Kanban workers, and move the board into a reversible hold with the original tasks and runs. New approval requests are refused while inactive. Existing approval receipts remain readable and Todoist completion only updates queue status. Resume restores the board and Cron jobs. Retirement also parks the gateway profile, including Discord ingress, and strips its T3 and Twenty credential lines. `venture.py status` lists the registry.

For an existing installation, pause each active owned venture with the updated command before reloading the dispatcher. Retry any failed pause until it succeeds. Keep already-paused and retired ventures held. Configure the shared Hermes dispatcher with `kanban.max_in_progress: 2`, `kanban.max_in_progress_per_profile: 1` and no `kanban.default_assignee`. Read back the settings and reload the gateway while the boards are held. Resume only the ventures that were active before the upgrade.

Resume and active `venture.py reconcile --id <id>` reclaim unreserved native claims and remove legacy assignments, including on the original mission and blocked cards. The cards keep their IDs, dependencies and history. Reconciliation updates the existing Cron jobs in place. Verify the assignments and limits on released cards, and add outcome metrics and the current constraint to legacy charters before the next evaluation. Keep new backlog unassigned and pass ranked IDs to `release` to reserve their work before dispatch.

## 6. Founder Discord channel
The founder creates a private channel on the existing LNX bot's server and runs `venture.py bind-discord <id> --channel <channel-id>`. Pause and retire disable that binding. Resume restores it. The operator restarts the shared gateway to apply each routing change. See `docs/runbooks/VENTURE-DISCORD.md` for the bind command and live verification.

## Known limits
Provisioning is crash-safe and serialized per venture. Two things are out of scope: an operator hand-creating the same profile or board slug *during* a provisioning retry, and archiving the mission card before an interrupted first run recorded it. In either case, check `venture.py status` and fix the state deliberately.
