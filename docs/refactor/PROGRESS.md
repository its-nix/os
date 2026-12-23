# Refactor progress

A fresh session can resume from this file alone. Read it first, then [plan.md](plan.md).

## Current state

- **Phase 0 revised on 2026-12-15** for the founder's decisions (listed at the top of [plan.md](plan.md#founder-decisions-this-plan-follows)). **Gate A1 approved on 2026-12-15.** O1, O2, O4, O5 and O7 were accepted as recommended. O6 was changed: venture knowledge bases. O3 was approved later that day, with the `kb/` template and the decision to stay on GitHub. **Open:** O8, on what guards merges in a private venture. It blocks only M4 step 3.
- **Tracking issue:** [its-nix/os#191](https://github.com/its-nix/os/issues/191).
- **Phase 0 is merged** (#193, `7288207`, 2026-12-15). **M1 is live in production since 2026-12-17.** The workflows, `nix-master` and `AGENTS.md` are merged (#197, `7c93e00`). Gate A2 was approved, and the go-live PR is merged (#205, `b69a9f7`, deployed 20:00 UTC). See [Go-live results](#go-live-results).
- **Self-improvement design:** [self-improvement.md](self-improvement.md), merged in #203. Never push the old local branch `refactor/self-improvement-spec`: it sits on an unsanitized draft (`e7c4797`), and its spec is superseded.
- **Private detail:** the security findings and infrastructure detail are in `its-nix/brain` at `company/os-refactor-risk-register.md`, through their own PR. Public docs here hold no security findings.
- **Live changes, all approved at gate A2 or by the founder in the thread:** production T3 v0.1.16 with workflows on (and `company-memory`, removed on 2026-12-23 by the operator with the founder's approval), T3 Connect signed in with push notifications on (T3 sends none for workflow questions, so a Discord message does that), one issue webhook on `its-nix/os`, the five workflow labels, and the `founder-approval` environment. The founder added Issues write to the production `gh` token and approved deleting the unused Paperclip image. On 2026-12-19 the founder stopped Hermes and the Twenty CRM by hand, with their restart policy set to `no`. T3 and Hindsight keep running. See [M3 progress](#m3-progress). The same day the founder ordered Hermes removed completely: its container and images are deleted, and its code is removed by the change in [M3 progress](#m3-progress).

## Done

### Phase 0

- [x] Inventory of this repo, the 10 other `its-nix` repos, the deployment, Hermes (37 items, H1–H37), scheduled jobs, integrations and where state lives: [audit.md](https://github.com/its-nix/os/blob/05defa9/docs/refactor/audit.md).
- [x] Capability checks against upstream source, docs and local tests: [capabilities.md](capabilities.md). Re-checked on 2026-12-15 for T3 webhooks, Workflows and Connect at v0.1.16 (T2c, T2d, T11, T13, T17–T20), GitHub tokens, environments and the ruleset (G11, G13–G16), the worker's status values (TD9) and the CI risk tiers (R6).
- [x] Revised plan: architecture, governance, source of truth, the vertical slice with acceptance tests, every change sorted into five classes, the Hermes map, effort, four gates and open decisions: [plan.md](plan.md).
- [x] Verify, checked by hand:
  - Every item H1–H37 in the audit has an outcome in the plan's function map.
  - Every capability the plan calls native has a **verified** row in the register. Rows the slice needs that are unclear or untested (W1–W3, T15, T21, T2d, R3, HD1c, M10a, R5) are in the plan's table "Test before relying on it", each with a fallback.

## Repository cleanup (2026-12-23)

The founder asked for the smallest repository that does the job. Removed because nothing deployed used them: ledger, reports, bookings, drift report, coding evals, feature flags, preview and UI verification, the pilot input files and finished plans. All of it is in Git at `05defa9`; the rehearsal plan moved to `docs/runbooks/HETZNER-REHEARSAL.md`. Entries below that mention these files are history. The deploy now compares dependency pins only, so `installed-inputs.json` on the host is no longer read.

## Open questions

Only O8 is open among the plan's decisions: see [plan.md](plan.md#open-decisions). O1–O8 each record the recommendation, its reason and its consequence.

- **CRM (founder, open since 2026-12-19):** if and where a CRM belongs in the new Nix OS. Until then Twenty stays stopped, its state stays under `twenty/` on the host and in every backup, and nothing starts it.

## Next steps

1. Venture handoffs (M2): the founder approved its-nix/algua#904 and its-nix/meabeclick#322, and both are merged. The old knowledge base paths are retired (the brain moved its `_meta` to `_archive/`), so no link fix is needed. Pulse, dsio and gaitid follow when each is next active.
2. M1 acceptance on production, in [Go-live results](#go-live-results). Left to do:
   - Lines 1, 3, 4, 6, 8 and 9 have production runs, and the Discord notice reached the founder's phone. Line 7 is skipped by the founder's choice: it passed on the scratch T3, and a real outsider needs a second GitHub account. Left: line 2 (the org Project) and line 5 inside a run (memory was checked from two threads at go-live).
   - The org Project with auto-add. It needs the `project` scope on the operator's `gh` login, which the founder grants with `gh auth refresh -h github.com -s project`.
   - The founder rejects PR #21 in the test repository on GitHub, to test a rejection.
   - Cleanup: delete the test repository, the scratch and trial containers with their volumes and images. The founder revokes the test token.
   - The follow-ups listed under Go-live results.
3. M2 in this repo, alongside M1: `AGENTS.md`, skills moved and the verify rule.
4. Phase 8a in parallel, run by a companion thread: the weekly correction count in private state on the founder's Mac. Judge the first fix, the plain-writing rule, from 2026-12-30. The coding evals are parked. Phase 8b starts after M1.
5. M3, started early by the founder on 2026-12-19: see [M3 progress](#m3-progress) for what remains.
6. M4 steps 2 and 3 after the Hetzner host exists and O8 is decided: gate A4.

## M3 progress

The founder stopped Hermes on 2026-12-19, ahead of the 7 clean days in gate A3, and stopped Twenty the same day. Later that day the founder ordered everything related to Hermes removed now.

Merged in #215 (`ef32819`): the deploy no longer starts, configures, checks or writes to Hermes or Twenty. It still stops a running Twenty or Paperclip container, never removes one, and leaves `twenty/` on disk. The nightly backup needs only T3 and Hindsight, and its holder image is the official Python image, pinned by digest.

Done in the branch `refactor/m3-remove-hermes-code` (not merged yet):

- Hermes code, config, tests and docs are removed: `deploy/hermes/`, the Hermes pin, `deploy/events/`, `profiles/`, `config/`, `nix-os.yaml`, `bootstrap.sh`, the scout, monitoring, control-plane and Hermes recovery code, the Hermes-only skills and their tests, the Hermes CI steps and the Hermes-only docs. Old docs and skills stay readable in Git at `ef32819`.
- The nightly backup no longer captures `hermes/` and no longer requires `hermes/config.yaml`. It requires T3's home instead. The readback no longer counts Hermes rows.
- Older backup images still restore: each runs its own embedded restore code. The restore steps in [DOCKERHUB-RECOVERY](../DOCKERHUB-RECOVERY.md) now remove an old image's Hermes service before `compose up`.
- `deploy/pilot.json`, `scripts/prepare-clean-os.py` and `deploy/roles/{lead,engineer,reviewer}.md` stay unchanged, although nothing reads them except the input hash. `native_inputs()` in `scripts/deploy-os.py` hashes them, and the host's `installed-inputs.json` holds the old hash, so any change makes every deploy refuse. `hermes` also stays in `RUNTIMES`, because the host's `versions.json` keeps its `hermes` key until the first healthy deploy rewrites it.

Done by hand on 2026-12-19:

- **E4 export:** count check on 2026-12-19: 0 open Kanban cards — only 4 done cards on the demo and test boards; the venture registry held only the test ventures demo and acmetest20261126, so nothing was exported.
- **Mac gateway (H36):** removed.
- **Credentials:** the Hermes T3 sessions are revoked.
- **Container and images:** deleted.
- **Hermes state:** deleted from the host at about 21:30 UTC, after #216 deployed healthy at `e297430`. That covered the `hermes/` state folder (927 MB), the old `hermes-versions` file and the legacy Docker volume (209 MB). Its final copies are in the backups of 2026-12-17 and 2026-12-19.
- **Hindsight banks:** the Hermes banks `lnx` and `venture-demo` are deleted on the founder's word ("they learned nothing"). Only `company` remains.
- **Disk:** the old T3 v0.1.11 image and two local backup images are deleted with the founder's approval. The disk went from 81% to 75%, then 74% after the Hermes deletion.
- **Backup:** after #215, the 2026-12-19 backup published `liornis/nixos-recovery:20261219T160907046297Z` with 68,856 entries.

Left in M3:

- **After merge:** the first deploy succeeded. Still to check: the next nightly backup publishes without `hermes/`, and one restore of that image is verified (plan N3).
- **Founder, by hand:** reset the Hermes Discord bot token, delete the Google "Nix Hermes" app grant, and possibly a Copilot authorization that Hermes used.
- **Deploy SSH timeouts:** GitHub runners sometimes time out when connecting to the server's SSH port. This happened three times on 2026-12-19, and a re-run worked each time. Find the cause, or add a retry.
- **Venture doctrine:** the audit keeps the business doctrine of `skills/venture-lead/DOCTRINE.md`, but its verbs are Hermes Kanban. It is removed with Hermes and can be rewritten for T3 from Git at `ef32819`.
- **Twenty:** waits for the founder's CRM decision (see [Open questions](#open-questions)).

## M1 slice results

Scratch T3 v0.1.16 with locally signed deliveries, 2026-12-15. The numbers are the acceptance criteria in [plan.md](plan.md#acceptance-the-slice-is-done-when-each-line-has-a-recorded-run).

| # | Result |
| --- | --- |
| 1 | Passed: issue to merged PR in about 2 minutes with no founder action |
| 2 | Passed for labels, comments and the closed issue. The org Project is configured at A2 |
| 3 | Passed for the question, and for one worker-valid founder task whose "done" status (simulated) resumed the run to a merged PR. A question sends no push (T21b); a Discord message does that since 2026-12-19 |
| 4 | Passed: the PR was held, auto-merge waited, the agent token got 403 on an approval, and the PR merged within a minute of the founder's approval. The founder approved in chat, and the thread submitted it on GitHub. A rejection on GitHub is not tested yet: PR #21 in the test repository is held for it |
| 5 | Hindsight redaction and key check passed on their own (M10a). Recall and retain from a run are checked at A2 |
| 6 | Passed: a duplicate delivery started one run. A bad signature gives a skipped run that starts no agent and changes nothing on GitHub. A second run for an issue does no work: it waits for the first, or ends at once when the first is paused |
| 7 | Passed: an outsider's issue got `triage` and never ran. The outsider was simulated in the payload |
| 8 | Passed: after two failed fixes the issue was blocked with its reason and one retry-or-drop question. "Drop" closed the PR and "retry" delivered a new one |
| 9 | Passed: T3 restarted during two agent steps, and no step ran twice. Later the host went down for about 5 hours with three runs waiting, and all three continued |

Found and fixed on the way: a run that waits for a person must not hold one of the two agent places, and an approval counts for one CI run, so the branch is updated before and while the founder is asked. GPT-6.3 Astra reviewed the change in two rounds plus a check of the last fixes. All high findings are fixed.

## Go-live trial

On 2026-12-17, with the production image, the real `compose.yaml` and the deploy script's own setup functions, on the founder's Mac:

- T3 went from v0.1.11 to v0.1.16 and back on the same data. The project and the Hermes credential worked each time.
- The one-time command in [deploy/t3/README.md](../../deploy/t3/README.md) turned workflows on and off without a restart. A second `compose up` did not recreate T3.
- T3 could read the webhook key, write to the founder-task outbox without listing it, and reach Hindsight only with the key. A delivery with a bad signature and one from an unlisted repository were skipped.
- A read-only look at production found the repository at `/work/its-nix-os`, not `/work/os` as configured. Fixed. Claude, Codex and `gh` are signed in there.

## Go-live steps

Done on 2026-12-17, except the org Project in step 6 and the acceptance list in step 7. Kept as the procedure for a rebuild. Stop at the first failure and use the rollback in [plan.md](plan.md). Never remove the reviewer while the CI file still names the environment.

1. Create the `founder-approval` environment in `its-nix/os` with the founder as required reviewer, and read it back. **Do this before the go-live PR gets its `Independent-review` line.** Until then its `risk` job fails and `high-stakes` does not run. If the job ran first, GitHub would create the environment without a reviewer and the job would pass.
2. Add the review line. Check that `high-stakes` on the current head is waiting. From production T3, send a **rejection** of that job with the agent token. It must get 403. A rejection needs the same permission as an approval, but if it went through it would only block the PR. In that case stop and narrow the token.
3. The founder approves the waiting job on GitHub. Merge. The deployment restarts T3 and Hindsight.
4. Read back: both containers healthy, and Hermes still reaches T3 (`hermes mcp test t3`).
5. Run the one-time setup in [deploy/t3/README.md](../../deploy/t3/README.md): workflows. Check recall and retain from one Claude and one Codex thread once a venture has a `venture-memory`.
6. The founder signs in to T3 Connect. Add the webhook on `its-nix/os` with the key from the host. Create the labels and the org Project with auto-add.
7. Run the acceptance list in [plan.md](plan.md#acceptance-the-slice-is-done-when-each-line-has-a-recorded-run) on real issues, with a Discord notice among them.

## Go-live results

Production, 2026-12-17. The numbers are the [acceptance](plan.md#acceptance-the-slice-is-done-when-each-line-has-a-recorded-run) lines.

| Step | Result |
| --- | --- |
| Before merging | The agent token cannot decide the waiting `high-stakes` job. The founder then approved it on GitHub |
| Backup first | The day's automatic backup had failed: first on its time limit, then on its disk limit. With the founder's approval the unused Paperclip image was removed, which freed enough space. A backup started by hand was published at 19:36 UTC |
| Deploy | T3 v0.1.16 and Hindsight healthy, Hermes reaches T3 with 67 tools. The `deploy` job hit its 15-minute limit while `compose up` ran, so GitHub shows it cancelled. The host finished on its own and recorded the new revision as healthy |
| Memory (line 5, in part, for the `company` bank, since retired) | A Claude thread retained a note, and a Codex thread recalled it. Hindsight's real extraction ran. The `${VAR}` header works for Codex too |
| T3 Connect | Signed in from the device link. In a container the service setup step fails by design. A T3 restart then provisioned the link and the tunnel. Push notifications are on |
| Webhook | GitHub's ping reached the workflow through the relay and was skipped as "not an issue event" |
| Line 1 | **Passed on 2026-12-18.** #206 started from the `agent` label. The first step failed because the token had no Issues write. After the founder added it, the run resumed, and the agent made the change. It returned `blocked` because its checks were still running, then went on in the same thread and opened PR #207 on its own. After "retry" the new attempt continued #207, and the workflow merged it on green CI (`638a81c`, 11:55 UTC). #206 closed |
| Founder's app | The app did not show the server's workflows, because it was connected only to the founder's Mac. The founder linked the server on 2026-12-18 with approval-required access. The Workflows menu entry still did not appear, but a link to `/workflows?env=<id>&run=<id>` opened the run |
| Line 2, in part | Labels and comments worked on #206 and #209: `status:in-progress`, `needs:human` and one comment per step. The org Project is still to do |
| Line 3 | **Question passed:** on #209 the agent asked which deploy time limit to use, and the founder answered "30 minutes" in the app through T3 Connect. **Founder task passed, for real:** GitHub refused the agent's push, because the token cannot change files under `.github/workflows/`. The agent filed a Todoist task instead of working around it, and the run resumed when the founder ticked it done. **Push notification failed:** nothing reached the founder's phone, and the server logged no send |
| Line 4, in part | **Passed for the gate:** PR #210 changes a CI file, so `high-stakes` waited for the founder, who approved it on GitHub. The workflow merged it (`bc414b9`, 23:07 UTC) and #209 closed. **Failed for the question:** the workflow's approval question never appeared. GitHub still listed the failed `verify` from a run that a later run had replaced, so the workflow read the PR as failing and sent the agent again. The agent then filed a second Todoist task asking for the approval. That task was ticked done after the merge, and the run completed |
| Line 6 | **Passed on 2026-12-19, on #214.** GitHub redelivered the `agent` label event: T3 keys runs by the delivery ID, so no second run started. A delivery with a bad signature became a skipped run, "bad signature", that started nothing |
| Line 8 | **Passed on 2026-12-19, on #214**, a deliberate test issue. The agent returned `blocked`, the issue got `status:blocked` and a comment, the founder got a Discord notice on the phone and one retry-or-drop question. "Retry" started attempt 2, which blocked again, and "drop" stopped the run without a pull request. The block came from the agent, not from two failed fixes, which passed on the scratch T3 |
| Line 9 | **Passed on 2026-12-19, on #214.** T3 was restarted once while the run waited at its question and once 1.5 minutes into an agent step. The run continued both times, and no step ran twice |
| Fix path | The first description of PR #210 lacked two required sections, so `risk` failed. The workflow sent the agent back, and the agent fixed the description without a new commit |

Follow-ups:

- An agent must wait for every check and review it started before it returns. Fixed in the `nix-master` skill (#208).
- The `deploy` job's 15-minute limit was too short on this host when the T3 image is rebuilt. Raised to 30 minutes, the founder's choice (#210).
- The workflow must read only the newest run of each check, so that a replaced failure does not count. Fixed by the PR that changes this line: for each CI workflow it keeps only the checks of the newest run.
- No push notification reached the founder's phone, because T3 v0.1.16 sends none for a workflow question (capabilities T21b). A GitHub mention would not notify either, since the server posts as the founder's own account. Todoist reminders need a paid plan. Fixed by the PR that changes this line: a fixed Discord message before each question, the founder's choice.
- Write down how to see the server's workflows in the app: link the server, then open `/workflows` with its environment id.
- The cutover runbook predates T3 Connect and the webhook. Add a step for each: sign in again on the new host, then check the hook address.
- The host was short of CPU for much of the day, because the provider limited it while other work ran. That slows every agent check and the deploy.

## Decisions

Engineering calls made without escalation.

| Date | Decision | Reason |
| --- | --- | --- |
| 2026-12-19 | **Founder:** remove everything related to Hermes now | Supersedes the A3 wait below. The code, config, tests and docs go in one change. The state is deleted after that change deploys; its final copies are in the backups of 2026-12-17 and 2026-12-19, which restore with their own embedded code |
| 2026-12-19 | **Founder:** stop Hermes now, ahead of the 7 clean days in A3 | The founder chose to remove Hermes now. The container was stopped by hand with restart policy `no`. Its state stays on disk and in backups until a verified restore of its final backup (A3) |
| 2026-12-19 | **Founder:** stop Twenty too, and the deploy no longer starts it. Its state stays on disk | Whether and where a CRM belongs in the new Nix OS is decided later. Keeping the files keeps that choice open |
| 2026-12-19 | Hermes and Twenty state is captured as plain files, without their containers | Both are stopped, so a file copy is consistent. The final Hermes state stays in every backup until A3, and the capture refuses while Twenty runs |
| 2026-12-19 | The recovery holder is the official Python image pinned by digest | The restore code needs only the Python standard library. Images made before keep their Hermes base and still restore |
| 2026-12-19 | **Founder:** workflow questions reach the phone through a Discord webhook in the company channel | T3 sends no push for a workflow question, a mention from the founder's own account notifies nobody, and Todoist reminders need a paid plan. A webhook is one secret address and no bot. The message text is fixed, so no agent text reaches Discord |
| 2026-12-18 | **Founder:** the production `gh` token keeps no Workflows permission. A change under `.github/workflows/` is pushed from the founder's machine, as the agent's exact commit, and still needs the founder's approval on GitHub | Agents cannot change CI on their own. Such changes are rare, and each one reaches the founder anyway. The pushed PR still needs every required section and its `Independent-review` line |
| 2026-12-18 | **Founder:** link the production T3 to the founder's app with approval-required access | The founder answers workflow questions in the app (O3). The app shows only machines it is linked to |
| 2026-12-17 | **Founder:** remove the unused Paperclip image from the host | It blocked the backup on the disk limit. The backup opens it only when the archived Paperclip state changes, and then pulls the pinned digest |
| 2026-12-17 | **Founder:** leave the Algua job alone and hold go-live until the host is free | Venture work belongs to the venture. A backup ran as soon as the job had ended |
| 2026-12-17 | **Founder:** add Issues write to the production `gh` token | The workflow comments on issues and sets their labels. Nothing else changed |
| 2026-12-17 | **Founder:** T3 agents get Hindsight at go-live, although its one key opens every bank | Hermes agents already have that access. T3's settings point agents only at the new `company` bank, so no policy change on the existing banks is needed yet |
| 2026-12-17 | Keep the `gh` token that production T3 has | It is already fine-grained, and read-only calls showed no access to secrets, webhooks or administration. One credential less to create |
| 2026-12-15 | **Founder:** gate A1 approved. O1 T3 Connect, O2 Auto mode, O4 remove Hermes before the Hetzner cutover, O5 change the NixKit gate, O7 leave venture product runtimes | "Agree with everything else" on the tracking thread |
| 2026-12-15 | **Founder (O6):** venture isolation through a knowledge base in each venture's own repository | GitHub repository access is the boundary. Agent threads stay shared until each venture gets its own T3 environment |
| 2026-12-15 | **Founder (O3):** answer decisions in the T3 app, approve high-risk merges on GitHub, keep Todoist for founder-only tasks | Native `ask` replaces the request file and polling loop for decisions |
| 2026-12-15 | **Founder:** stay on GitHub. A self-hosted runner on Hetzner, then private ventures one at a time (M4) | Another forge loses T3 auto-merge and adds a production service. Going private would cost about $130 a month at the use measured then, and about $80 after Algua's CI shrank |
| 2026-12-15 | **Founder:** one `kb/` template for all ventures. While a venture is public, its sensitive notes go in the private knowledgebase under `ventures/<name>/` | This replaces the private companion repository proposed under O6. See [venture-kb.md](venture-kb.md) |
| 2026-12-15 | The template uses the knowledgebase's real front matter (`type`, `validity`, `owner`, `created`, `updated`, `sources`) | The proposal named other fields by mistake. With the real ones, the existing validator passes the template unchanged |
| 2026-12-15 | No venture goes private before O8 | On the Free plan private repositories lose the ruleset, auto-merge and environment reviewers (G13, G18). This was found after the founder approved the order |
| 2026-12-15 | **Founder:** work inside a venture repository goes to that venture's own subagent. This thread works on this repo and the knowledgebase only | The refactor thread had opened CI PRs in Algua (#902) and MeaBeclick (#321). Both were closed unmerged |
| 2026-12-15 | The fixture builder moved from a `.sh` file into the evidence page | It is a local test helper, not runtime code. As a `.sh` file it made this docs-only PR medium-risk, which needs an attestation the NixKit gate could not produce |
| 2026-12-14 | **Founder (A13):** evals are seeded from real Algua and MeaBeclick work. Loop PRs auto-merge on green required CI plus a non-regressing eval, with no founder approval | Every loop change is revertible. Recorded in [self-improvement.md](self-improvement.md) |
| 2026-12-15 | **Founder:** split Phase 8 into 8a (eval runner, seed corpus from merged venture PRs, baseline and threshold), which runs now in parallel, and 8b (the loop), which waits for the slice | Measuring needs neither Hermes nor the slice. Venture PRs rarely link issues (algua 5 of 200, meabeclick 0), so eval tasks are written from the PRs |
| 2026-12-15 | **Founder:** H28 drops the Hermes scout code, but scouting stays as its own weekly T3 scheduled task, separate from the AI Engineer strategy review | Scout = tactical, AI Engineer MCP = strategic. The founder first set this split on 2026-12-14, in the thread "Explore Repository Contents" |
| 2026-12-15 | **Founder:** the self-improvement metric is how often the founder corrects agents, read from past sessions, and whether it falls over time. Loop PRs merge on green required CI alone and are undone if the correction returns | Coding evals cannot see what the founder corrects. This replaces the eval condition in A13 and parks the eval container and baseline. See [self-improvement.md](self-improvement.md) |
| 2026-12-15 | **Founder:** approved the self-improvement design without a separate registry of guards | On 2026-12-14 the founder called the proposed "shim registry" bloat |
| 2026-12-14 | Phase work branches from `origin/main`, not local `main` | Local `main` was behind the deployed revision |
| 2026-12-14 | Claude Code gets per-skill symlinks under `.claude/skills/`, not a whole-directory link | Only per-skill links are documented (HD3, HD3a). A link points to the one canonical copy, so nothing is duplicated |
| 2026-12-14 | Keep the host Todoist worker as the only Todoist writer | It already dedupes and keeps the token away from agents (TD7) |
| 2026-12-14 | Drive stays direct API with no sync engine | Decision D17 already avoids delete propagation (D1) |
| 2026-12-15 | Workflows replace the reconciler, the actor filter, the host health script and the schedule applier | T17–T20 cover all four natively, so no custom code is needed |
| 2026-12-15 | Upgrade T3 to v0.1.16 | Workflows need v0.1.12 or later |
| 2026-12-15 | High-risk merges are gated by a GitHub environment on the existing `high-stakes` job | Native enforcement that the agent token cannot approve (G13, G14). No new code |
| 2026-12-15 | The workflow continues from the worker's existing status file | TD9 already records the founder's decision, so the worker needs no change |
| 2026-12-15 | One PR per repo inside a milestone, all linked to #191 | A milestone that touches several repos cannot be one PR |
| 2026-12-15 | The `CLAUDE*.md` check is one rule in `scripts/verify.py`, not a new test file | It is the smallest form that keeps `AGENTS.md` canonical |
| 2026-12-15 | The risk register goes to the knowledgebase even though its contract keeps detailed technical truth in project repos | The founder decided this content must be private. The note says so |
| 2026-12-15 | This branch was pushed after a bounded two-round review by Claude Sonnet 5.5, with `--no-verify` | Founder decision 8. Round 1: 7 blocking findings, all fixed. Round 2: 1 new High (the scratch repo must be public for environment reviewers), fixed. The NixKit gate could not replay this session's whole-file rewrites and accepts only a "Yes" verdict (plan O5) |

## Evidence

| Item | Where |
| --- | --- |
| Deployed revision `b69a9f7`, healthy 2026-12-17 20:00 UTC | The host's health record, read back after the deploy |
| Harness discovery tests (Claude Code 2.1.339, Codex 0.174.0, OpenCode, agy, Grok) | [evidence/harness-discovery.md](https://github.com/its-nix/os/blob/05defa9/docs/refactor/evidence/harness-discovery.md) |
| The deployed T3 is stock upstream | `deploy/t3/Dockerfile` downloads the release tarball at the pinned `T3_VERSION`; no fork or patch |
| T3 webhooks and Workflows at v0.1.16 | Upstream files cited in capabilities T2c, T2d, T17–T20, read with `gh api repos/pingdotgg/t3code/contents/<path>?ref=v0.1.16` on 2026-12-15 |
| GitHub token, environment and ruleset facts | Capabilities G11, G13–G16; the ruleset read was read-only |
| `scripts/verify.py` passes on this branch | Local run, 2026-12-15 |
| `tests.test_repository` is not made worse | Local run, 2026-12-14: 19 failures and 3 errors on clean `origin/main` and the same with this branch's files. Every failure runs historical bash scripts under macOS bash 3.2. CI's Linux `verify` is the authority |
| Pre-push review | The PR description |
