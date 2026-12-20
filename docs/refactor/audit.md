# Nix OS audit for the T3-native refactor

Nix OS already runs most of the target pieces: a Dockerized T3 Code with five harnesses, a Hindsight server, a Todoist approval worker and direct Google Drive access. Hermes is the glue. It holds the only copy of agent work state (Kanban), the venture registry, every agent schedule (cron), the founder's chat channel (Discord) and the memory client. The refactor is mostly about moving those five things out of Hermes, not about building new systems.

- **Audit date:** 2026-12-14. Read-only. Nothing was started, stopped, written or deployed.
- **Baseline:** deployed revision `52c8f11` (#190), healthy since 2026-12-13 19:59 UTC. Live reads were limited to the deploy `status` command. All other live facts come from dated evidence in the repo.
- **Redaction:** this repo is public. No secrets, IPs, hostnames, chat IDs or personal data appear here. Security findings and infrastructure detail are in the private company brain (`company/os-refactor-risk-register.md`).
- **Revised 2026-12-15** for the founder's decisions. Decisions name the plan's milestones (M1 slice, M2 context, M3 Hermes removal) and gates (A1–A3).

## Contents

- [What runs today](#what-runs-today)
- [Hermes functions](#hermes-functions)
- [Where state, tasks and memory live](#where-state-tasks-and-memory-live)
- [Scheduled jobs](#scheduled-jobs)
- [Components: keep, replace or remove](#components-keep-replace-or-remove)
- [Venture and supporting repos](#venture-and-supporting-repos)
- [Instructions, personas and skills](#instructions-personas-and-skills)
- [Findings that change the brief](#findings-that-change-the-brief)

## What runs today

One VPS runs the Docker Compose project `nixos`.

| Service | Pin | Role | Depends on Hermes | Decision |
| --- | --- | --- | --- | --- |
| `hermes` | Hermes 0.23.0 plus `gws` 0.22.5 and Hindsight client wheels | Agent runtime: profiles, Kanban, cron, Discord gateway, Hindsight plugin, Drive access | – | **Remove** in M3 (gate A3). Every function is mapped in the plan, and most are removed, not rebuilt |
| `t3` | T3 Code v0.1.11 with Claude Code, Codex, OpenCode, Antigravity, Grok and `gh` | Coding threads. Hermes calls it over MCP | No (Hermes is only a client) | **Keep** and upgrade to v0.1.16 (gate A2). It becomes the only orchestration layer |
| `hindsight` | `hindsight-api` 1.2.0 | Long-term memory, one bank per Hermes profile. MCP is switched off | Only Hermes uses it | **Keep**, enable MCP for T3 (gate A2) |
| `twenty-*` | Twenty v2.62.0 (optional `crm` profile, enabled) | CRM with 1 workspace and test leads | Its only agent client is Hermes | **Remove** in M3 (gate A3). It adds no value in the target |

Outside Compose:

| Item | Where | What it does | Decision |
| --- | --- | --- | --- |
| Nightly recovery capture | VPS host | Hot capture of the state, then a restore check | **Keep.** Rebase it off the Hermes image before Hermes stops (H25, plan N3) |
| Approval worker, every 90 s | VPS host | Moves agent requests from a spool into the founder's private Todoist project, and publishes each request's status | **Keep.** It becomes the queue for founder-only tasks (plan C8) |
| Idle Hermes gateway (`ai.hermes.gateway` launchd job) | Founder's Mac | A model login, no platforms, no cron and no tasks | **Remove** in M3 (gate A3) |
| T3 desktop app and CLI, v0.1.9 | Founder's Mac | The founder's T3 client, older than the VPS | **Keep.** Upgrading it is the founder's choice; nothing in the plan needs it |
| Venture product jobs (Algua video sources, MeaBeclick content machine) | Founder's Mac | Venture products, not company orchestration; they do not use Hermes | **Keep** as venture product runtime (plan decision O7) |

Deploy path: a merge to `main`, or the daily CI run, deploys to the host.

Hetzner migration is in progress in parallel (`deploy/hetzner/`, `docs/SCALE-READINESS.md`).

## Hermes functions

Every function Hermes performs or carries, live or not. [plan.md](plan.md#hermes-function-map) maps each ID to its replacement. **Live** means dated live evidence exists; **deployed** means the deploy installs it but no live use was found; **off** means shipped disabled; **hist** means historical, never a deploy input.

| ID | Function | Status |
| --- | --- | --- |
| H1 | Discord gateway for the LNX bot; delivery channel for cron output | live |
| H2 | Per-venture Discord channel routing to a lead profile | deployed, no live binding found |
| H3 | Multi-profile agent runtime (LNX, pilot engineer and reviewer, personal, one per venture) on one shared model login | live |
| H4 | Personal assistant profile, no connectors wired | deployed, existence unverified |
| H5 | Bot Group consultation between profiles | unknown, likely idle |
| H6 | Native Kanban: the only work ledger, plus the dispatcher | live |
| H7 | Company loops: H7a health every 6 h, H7b digest daily, H7c improvement weekly | live |
| H8 | Venture factory: create, pause, resume, retire, release, Discord binding | live (`demo`) |
| H9 | Venture outcome (daily) and distill (weekly) loops | live (`demo`) |
| H10 | Delegation to T3 over MCP with the launch guard | live |
| H11 | Hermes-to-T3 OAuth token minting and renewal (runs in the deploy) | live |
| H12 | Hindsight memory plugin, one bank per profile | live |
| H13 | Native session memory, transcripts and learned skills | live |
| H14 | Google Drive access with `gws` and the vault helper | configured |
| H15 | Founder approval requests: receipts and spool writer | live |
| H16 | CRM lead ops against Twenty | live |
| H17 | Skill hosting: first-party skills and NixKit mounts per profile | live |
| H18 | Company KB snapshot and the KB test gate in the deploy | live |
| H19 | Reader of the host health snapshot | live |
| H20 | Zero-cost idle gates before agent runs | live |
| H21 | Founder digest data plane | live |
| H22 | API server and dashboard | live |
| H23 | Command approval policy (manual; denied in cron) | live |
| H24 | Secret redaction before memory hand-off | live |
| H25 | Base image and Python for the recovery holder; capture refuses without Hermes | live (coupling) |
| H26 | Event router from GitHub and health events to Kanban | off |
| H27 | Portfolio monitor and watchdog | hist |
| H28 | Skill scouts | hist |
| H29 | Lead continuity and GitHub webhook subscriptions | hist |
| H30 | Skill governance proposals and approvals | hist |
| H31 | Factory control plane page | off |
| H32 | Session and outcome ledger (Kanban adapter planned) | off |
| H33 | Bookings rehearsal (not Hermes, lives beside it) | off |
| H34 | Risk-tier gate and drift report (not Hermes) | live in CI |
| H35 | Feature flags stack (not Hermes) | off |
| H36 | Idle Hermes gateway on the founder's Mac | running, idle |
| H37 | Paperclip archive in the state root | retired |

## Where state, tasks and memory live

| Information | Lives today | Only copy? |
| --- | --- | --- |
| Agent work (cards, runs, budgets, idempotency keys) | Hermes Kanban SQLite per board | **Yes, Hermes only** |
| Venture registry (charter, PRD, GTM, lifecycle, approval receipts, T3 launch records) | Hermes home `ventures/<id>/` | **Yes, Hermes only** (PRD and GTM are also projected to Drive) |
| Agent identities and personas | Hermes profiles (persona, config and credentials) | Hermes only |
| Schedules | Hermes cron files, host systemd timers, GitHub Actions | Agent schedules only in Hermes |
| Experiential memory | Hindsight (2 banks live) plus Hermes native memories and sessions | Hermes session memory does not port |
| Human tasks | Todoist (approvals project). Algua, MeaBeclick and Pulse also use Todoist as an **agent** board | – |
| Code, PRs, CI | GitHub | – |
| Company knowledge | `its-nix/brain` (Git), mounted read-only | Git is canonical |
| Business documents | Google Drive, My Drive/Nix | Drive |
| CRM | Twenty | Twenty |
| Backups | Nightly recovery images | – |

## Scheduled jobs

| Job | Mechanism | Cadence | Live | Decision |
| --- | --- | --- | --- | --- |
| Company health (no agent, Discord on a problem) | Hermes cron | every 6 h | yes | **Replace** with the agent-free `health` workflow, alerting through Todoist (plan H7a, T18). The current script reads Hermes state and cannot be reused |
| Founder digest (no agent, Discord) | Hermes cron | daily 08:00 | yes | **Remove** (plan H7b) |
| Improvement loop (agent, at most one PR) | Hermes cron, idle-gated | Mon 05:00 | yes | **Deferred** to the self-improvement increment after M3 |
| Venture outcome loop (agent, releases up to 3 cards) | Hermes cron per venture | daily 07:00 | yes (`demo`) | **Deferred:** a workflow schedule for each venture that is active (plan H9) |
| Venture distill loop | Hermes cron per venture | Mon 06:00 | yes (`demo`) | **Remove** (plan H9) |
| Kanban dispatcher, cron ticker | Hermes gateway | ~60 s | yes | **Replace** with the `issue-to-outcome` workflow, triggered by webhook (M1) |
| Recovery capture | VPS systemd | nightly | yes | **Keep**, rebase off the Hermes image (H25) |
| Approval worker and health refresh | VPS systemd | every 90 s | yes | **Keep** |
| CI with deploy and token renewal | GitHub Actions | daily 05:17 UTC | yes | **Keep**; drop the Hermes token renewal in M3 |
| Old Hermes-only recovery | GitHub Actions | daily 02:17 | always skipped | **Remove** in M3 (historical) |
| MeaBeclick reliability | GitHub Actions | 4 times a day | yes (its Hermes and Todoist hooks are off) | **Keep** as venture product CI; remove the dead Hermes hook with the venture's own PR |
| Venture product timers (Algua research, MeaBeclick ops, gaitid archive) | systemd on venture hosts, launchd on the Mac | various | yes, not Hermes | **Keep** as venture product runtime (plan decision O7) |
| Ledger, control plane, bookings, monitoring watchdog, skill scouts | systemd or Hermes cron definitions | – | never installed | Per the Components tables: ledger **Keep**, control plane, monitoring and skill scouts **Remove**, bookings **Move** |

No schedule is defined in T3 today.

## Components: keep, replace or remove

A historical "Remove" item can go early, in M2, only if no deploy step, deploy input hash (`native_inputs()` in `deploy-os.py`), `deploy/versions.json` entry or CI deploy job reads it. Phase 0 checked only the pilot files listed below; every other file is checked before deletion. Items marked **(M3)** are read by the deploy, and items marked **(gated)** stop or delete something live; both wait for gate A3.

### Runtime and deploy

| Component | Decision | Reason |
| --- | --- | --- |
| `deploy/t3/` image | **Keep**, upgrade to v0.1.16 | It is the target runtime. Workflows (T17) need v0.1.12 or later |
| `deploy/hermes/`, `hermes` Compose service | **Remove (gated)** | Every function is mapped in `plan.md` |
| `deploy/t3/hermes_token.py` | **Remove** with Hermes | Exists only so Hermes can reach T3 |
| `deploy/hindsight/` server and `codex-login.sh` | **Keep** | Memory server already pinned and backed up |
| `deploy/hindsight/` plugin pins and redaction probe | **Replace** | Hermes-plugin specific. Hindsight Memory Defense (capability M10) replaces the scrub |
| Twenty CRM services, `crm-lead-ops` skill | **Remove (gated, M3)** | One workspace with test leads. No venture uses it |
| `deploy/compose.yaml` | **Change** | Drop `hermes` and Twenty, enable Hindsight MCP, give T3 a path to Hindsight, mount the workflows folder and the approval spool |
| `deploy/versions.json` | **Keep**, drop Hermes, Paperclip and Agency pins | Native-input refresh needed |
| `scripts/deploy-os.{sh,py}` | **Keep, and delete the applier's Hermes paths** | 1,270 lines (`wc -l scripts/deploy-os.py`); most are Hermes profile, plugin and token logic. Deleting those paths is smaller than a rewrite |
| `deploy/pilot.json`, `deploy/roles/*`, `deploy/profiles/personal.json`, `scripts/prepare-clean-os.py` | **Remove (M3)** | Paperclip-era pilot, but still hashed deploy inputs; deleting them earlier would change the live deploy |
| `deploy/packs/` | **Keep**, drop the Hermes target | Already mounts skills into T3 `~/.agents/skills` |
| `deploy/hetzner/` | **Keep** | Active migration work |
| `deploy/verify/`, `deploy/flags/` | **Keep dormant** | Hermes-free, opt-in |
| `deploy/events/`, `automation/events/` | **Remove (M3)** | The `issue-to-outcome` workflow replaces it; T3 dedupes deliveries natively (T20). The router targets Hermes Kanban and uses the Hermes image |

### Automation, skills and scripts

| Component | Decision | Reason |
| --- | --- | --- |
| `automation/recovery/full_*`, `readback.py` | **Keep**, rebase off the Hermes image | Verified restore path. Capture refuses to run without Hermes today |
| `automation/recovery/{create,recovery}.py`, `.github/workflows/hermes-recovery.yml`, `docs/HERMES-RECOVERY.md` | **Remove** | Historical, every run skipped |
| `automation/risk`, `automation/quality`, `quality/`, `scripts/quality_ratchet.py`, `automation/reports` | **Keep** | Hermes-free CI gates and reports |
| `automation/ledger` | **Keep** dormant; a T3 source is deferred | Fits "GitHub as source of truth". Feeds later metrics |
| `automation/control` | **Remove** | Reads Kanban and cron. GitHub views replace it |
| `automation/monitoring`, `automation/skill-scout`, `scripts/setup-skill-scouts.py` | **Remove** | Historical |
| `automation/bookings` | **Move** to the venture that needs it | Venture domain logic in the company repo |
| `scripts/approval/` worker and units | **Keep** | Queue for founder-only tasks, already proven. Re-point its input from the Hermes spool |
| `skills/venture-factory` | **Replace** | `venture.py` is pure Hermes. Keep the discovery and approval method as skills |
| `skills/venture-lead` and `DOCTRINE.md` | **Keep the doctrine, rewrite the verbs** | Business doctrine is reusable; Kanban verbs are not |
| `skills/t3-delegate` and `launch_guard.py` | **Fold into the master agent's worker skill** | Keep the invariants (verbatim brief, acceptance checks, branch per worker, cross-model review). Native `delegate_task` replaces the MCP path |
| `skills/company-ops` | **Replace** | Reads Kanban, cron and usage files; delivers to Discord |
| `skills/google-drive`, `nix-knowledge`, `nix-document-design` | **Keep**, move to `.agents/skills/` | Hermes-light. `nix-knowledge` and `nix-document-design` were retired later: the brain plugin replaces them |
| `skills/{packs.json,*.schema.json,proposals,approvals,…}`, `scripts/install-skills.py` | **Remove** | Legacy 7-profile governance, superseded by `deploy/packs` |
| `nix-os.yaml`, `profiles/*`, `config/`, `scripts/bootstrap.sh`, `scripts/reconcile-*`, `scripts/github-webhook-*`, `scripts/knowledge_execution.py`, `scripts/preview-*` | **Remove** after mining persona text | Historical |
| `scripts/verify.py` and `tests/test_repository.py`, `tests/test_skills.py` | **Rewrite** in the same PR as the removals | They require historical files to exist |
| `tests/` (851 test functions: `grep -rh "^\s*def test" tests/*.py \| wc -l`; the split below is an estimate by file, matched to the components it tests) | **Split**: ~274 historical tests go with their code. The ~306 Hermes-coupled tests go with the Hermes paths they cover, and a kept component keeps its other tests. ~271 stay. A test of kept behaviour is never deleted to make a removal pass | – |

### Docs

| Doc | Decision |
| --- | --- |
| `AUTHORITY.md`, `DOCKERHUB-RECOVERY.md`, `FOUNDER-APPROVAL-QUEUE.md`, `KNOWLEDGE-VAULT.md`, `SCALE-READINESS.md`, `SKILL-PACKS.md`, `runbooks/PROVIDER-AUTH-RECOVERY.md` | Keep, re-point away from Hermes when the matching phase lands |
| `README.md`, `CONTRIBUTING.md`, `deploy/README.md`, `OS-DELIVERY.md`, `STATE-AND-SECRETS.md`, `runbooks/EMERGENCY-DISABLE.md` | Rewrite to match what is deployed (M3) |
| `ARCHITECTURE.md`, `CLEAN-COMPANY-OS.md`, `LEGACY-OS.md`, `MONITORING.md`, `SKILL-GOVERNANCE.md`, `KNOWLEDGE-*`, `LEAD-CONTINUITY-*`, `PERSONAL-PROFILE.md`, `runbooks/VENTURE-DISCORD.md`, finished `plans/*` | Remove. Git history keeps them |
| `REFACTOR.md` | Keep as the record of the previous refactor; link from this one |
| `NIX-OS-SPEC.md` (untracked, local only) | Not committed, and not required. Its section 4 (agents) is optional background for writing the `nix-master` skill in M1 |

## Venture and supporting repos

| Repo | Stage | Hermes coupling | Other notes | Decision |
| --- | --- | --- | --- | --- |
| `meabeclick` | Live production, most active | Reliability workflow can wake a Hermes lead (off). Ops docs assume Kanban and Hermes cron | Google Workspace is part of the product | **Keep.** M2: `AGENTS.md`, `CLAUDE.md` removed, skills to `.agents/skills`. M1 labels. Moving its agent tasks off Todoist is deferred until it joins the factory |
| `algua` | Active, paper trading only | None at runtime | Todoist is its agent board. 100 stale open issues. OpenCode research loops run unattended under systemd: a second agent runner outside T3 | **Keep.** Same as meabeclick. Its OpenCode loops stay as product runtime (plan decision O7) |
| `gaitid` (private) | Research plus a live prototype | None | – | **Keep.** M2 only (nested `CLAUDE.md`) |
| `pulse` | Dormant since 2026-09 | None | Now public | **Keep** (dormant). M2 only |
| `nixvert` | Sandbox, launch blocked | Placeholder Hermes service in Compose | Newest work is uncommitted in the local clone | **Keep.** Remove the placeholder Hermes service in its own PR in M3; the uncommitted work is the founder's |
| `stt`, `dsio`, `its-nix.github.io` | Dormant, library, static | `its-nix.github.io` hosts the privacy page of the "Nix Hermes" Google OAuth app | – | **Keep.** `dsio`: M2 only. The privacy page stays while the Google grant exists (gate A3) |
| `kit` (NixKit) | Active | `--agent hermes` installer target | Installs 99 cataloged skills; already writes `.agents/skills` for Codex, OpenCode and Grok, and links its `AGENTS.md` as `~/.claude/CLAUDE.md` | **Keep.** Drop the Hermes target in M3; the `~/.claude/CLAUDE.md` link is checked before M2 removes any `CLAUDE.md` (capabilities HD1c) |
| `knowledgebase` (private) | Provisional, review date passed | Its `AGENTS.md` describes Paperclip, Bot Groups and an LNX curator | No automatic sync | **Keep.** It is the private store for sensitive content and the refactor's risk register. Refreshing its `AGENTS.md` is deferred |

Pre-existing hygiene items in public repos are listed in the private risk register, not here.

## Instructions, personas and skills

- **os has no `AGENTS.md`, no `CLAUDE.md`, no `.agents/` and no `.claude/`.** Instructions live in Hermes SOUL files, `profiles/*/ROLE.md`, `deploy/roles/*.md`, SKILL.md files and prompts inside Python scripts.
- **`CLAUDE.md` files exist in:** meabeclick (root), pulse (root and `pulse-kb/`), dsio (root), gaitid (`apps/imu-mapping/`), algua (root, imports `AGENTS.md`). The kit installer also creates `~/.claude/CLAUDE.md`.
- **Repo skills to move to `.agents/skills/`:** algua 3 (now in `.opencode/skills`, mirrored to `.claude/skills`), meabeclick 2 (`skills/`), pulse 2 (`.claude/skills`), os 8 (`skills/`).
- **Personas to turn into skills or worker briefs:** venture-lead SOUL template, 7 legacy `ROLE.md`, 4 pilot roles, inline cron prompts in `venture.py` and `setup_loops.py`, pulse's 3 ICP reviewers, algua's futures worker, meabeclick's lesson reviewer, nixvert's creative director prompt.
- **No repo duplicates content between `CLAUDE.md` and `AGENTS.md`.**

## Findings that change the brief

1. **Local `main` was 6 commits behind the deployed `main`.** Phase work starts from `origin/main`.
2. **T3 already does scheduling, webhook dedupe, delegation and restart re-prompting on the deployed v0.1.11** (capabilities T1–T5). Durable Workflows, which journal each step and replay after a restart, need v0.1.12 or later (T17), so the plan upgrades to v0.1.16. The founder's Mac runs v0.1.9.
3. **T3 receives signed GitHub webhooks natively, but needs T3 Connect for a public URL** (T2b–T2d, T20). Connect also holds deliveries while the host is offline, which matters because GitHub never redelivers on its own (G8a). No reconciler is needed.
4. **T3's only outbound channel is mobile push through T3 Connect (T11).** Removing Hermes ends the Discord founder chat, digest and alerts. The founder talks to the master agent in the T3 app. Alerts arrive as push notifications or Todoist tasks.
5. **Memory isolation between ventures is a design choice (M6), recorded as plan decision O6.**
6. **Hindsight's own Memory Defense replaces Hermes's secret scrub (M10).** No custom redaction code is needed.
7. **The current `gh` token cannot use GitHub Projects (G2a), but a fine-grained token with the organization Projects permission can (G11).** Labels carry the status, and an org Project is the view.
8. **Todoist is used as an agent board in three venture repos.** Moving that work to GitHub is deferred until each venture joins the factory.
9. **Algua's OpenCode loops and MeaBeclick's content machine run agents outside T3.** They are venture product pipelines, not company orchestration. The plan leaves them unless you say otherwise.
10. **Hermes holds the only copy of agent work and the venture registry.** Export before removal.
