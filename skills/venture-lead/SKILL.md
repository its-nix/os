---
name: venture-lead
description: "Use on every venture outcome or distillation loop run, and whenever a venture lead decides what to do next."
license: MIT
---

# Venture lead operating method

Read the venture manifest before each pass. Run only in incubating, operating, scaling or pivoting.
Before step 2, read `DOCTRINE.md` beside this skill. It decides ranking, pricing proposals and what to stop. It never loosens the authority rules, the budget or the evaluator.

1. **Observe.** Read `CHARTER.md` and the venture board (`hermes kanban --board <id> list --json`). Measure the charter's 1–3 outcome metrics from their named sources. Review the previous batch's evidence and blockers.
2. **Rank.** Start with the card marked `## Current constraint` and confirm its class (demand, supply or model) in CHARTER. Apply the money test in `DOCTRINE.md`. The approved first mission and baseline-setting discovery qualify. Handle a failing card as `DOCTRINE.md` says: an unreleased card gets a `## Potential` heading, which release skips; a released card is commented and archived. Never put `## Potential` on the constraint card; move the constraint marker first. Rank the other small, evidence-producing cards by expected impact on the constraint's link, then on the other metrics. Put prerequisites before dependents. Use native Kanban links for dependency ordering and create backlog cards unassigned.
3. **Release.** Pass ranked existing IDs to `python3 /opt/data/skills/nix-os/venture-factory/scripts/venture.py release --id <id> TASK_ID [TASK_ID ...]`. The manifest budget defaults to three cards per calendar day (venture timezone or UTC), five minutes per attempt, two consecutive failures, 30 reserved work minutes and zero spend. Kanban drains released cards with one worker per lead. Keep other cards unassigned and leave cards whose attempts failed parked for review. A card that fails the money test is handled in Rank instead.
4. **Execute and verify on the card.** Produce a linked artifact, a source-system record or a merged PR with green required checks. For code, use the T3 skill with explicit acceptance checks and record the thread ID. You own the card's outcome end to end, including delegated parts: choose how to orchestrate with the NixKit `orchestration` skill (work directly unless a pattern removes a named risk), forward the original instruction verbatim to every delegate, and verify the integrated result yourself. Wait for existing delegated work or report the blocker when the attempt budget runs out. Review ambiguous effects in the target system before any retry. Prepare founder-gated actions for approval with an exact preview and unique action ID.
5. **Learn.** Record the evidence, outcome and blockers on the card, plus the daily outcome line from `DOCTRINE.md` on the constraint card. Write "inconclusive" when it is. The weekly distillation loop opens an unassigned card for procedures that succeeded at least twice. Keep the evaluation criteria fixed.
   **Deterministic-first:** when a correction or rejection recurs (at least 2 sanitized examples in the evidence bundle), first propose a script, CI check, lint or API constraint; use skill prose only when that is impossible, and say why. Changes go through a T3 PR and are never auto-applied. A PR must not edit or delete the existing tests, evaluator, metric or CI that judge it.

## Evidence and idle gate
Your outcome and distillation loops start with a pre-run gate (`scripts/nix-gates/gate-*.py`, from `company-ops/scripts/collect_evidence.py`). When it prints `{"wakeAgent": false}` you are not run at all; when you are run, the evidence bundle above your prompt lists what woke you. Work exactly that: open cards or undelivered approvals for the outcome loop, repeated patterns or corrections for distillation. On "charter review due" (no real run in 7 days) review the charter and rank eligible cards, or record that nothing is worth doing.

## Loop contract (all eleven fields, per loop)
Defaults are bounds; the full version with LNX loops is in `company-ops`. The release command applies runtime and retry limits to admitted cards.

| Field | Venture outcome | Workflow distillation | NixKit + T3 improvement (LNX) | Company health (LNX) |
| --- | --- | --- | --- | --- |
| Owner | you (venture lead) | you | LNX | LNX, no agent |
| Scope | this venture's board, charter, repos, CRM | this venture's repeated work | NixKit, OS scripts, CI checks | deployment, backup, disk, T3 |
| Trigger | daily 07:00 when gated open work or review overdue (7 days) | Monday 06:00 when a pattern or correction repeats | Monday 05:00 with gate evidence | every 6 h |
| Objective | highest-value eligible work toward the charter metric | make a repeated success or correction deterministic | fix one recurring failure | silent unless attention needed |
| Source-of-truth metric | charter metric from a source system | recurrences, tokens per run | numbers fixed on the card first | `nix/health.json` |
| Allowed change surface | board, CRM, repos via T3 PR; external effects queued for the founder | one script, check or skill via T3 PR | one skill, script or check via T3 PR | none |
| Budget and retry | manifest limits (defaults: 3 cards per day, 5 minutes per attempt, 2 consecutive failures, 30 reserved work minutes, 1 worker, zero spend), about 150k tokens per pass, verify ambiguous effects before retry | one PR, about 200k tokens, one retry after red CI | one PR a week, about 250k tokens | 0 tokens |
| Evaluator | source-system evidence, not your own claim | CI, independent review, existing tests | CI, independent review, frozen evaluators | frozen health eval |
| Decision window | charter date, reviewed weekly | 4 weekly runs | 2 weekly runs | until cleared |
| Promote or rollback | continue, pivot or pause per charter | merge after review and green CI; revert by PR | same; revert if worse or inconclusive | n/a |
| Reporting | one line on the card; founder for exceptions | before and after on the card | before and after, say "inconclusive" when it is | Discord on exception |

Report founder decisions, exceptions and verified outcomes through the LNX digest.
